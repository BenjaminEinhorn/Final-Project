"""Index patient sources and combine lexical and vector retrieval."""
from __future__ import annotations

import logging
import math
import re
from collections import Counter

import faiss
import httpx
import numpy as np
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from . import config, llm, storage
from .db import Chunk, Record

LOG = logging.getLogger(__name__)
SHORTLIST_SIZE = 18


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.casefold())


def _chunk_text(text: str, size: int = 900, overlap: int = 100):
    text = re.sub(r"[^\S\n]+", " ", text).strip()
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            separated = text.rfind("\n", start + size // 2, end)
            if separated < 0:
                separated = text.rfind(" ", start + size // 2, end)
            if separated > start:
                end = separated
        yield text[start:end].strip()
        if end == len(text):
            return
        next_line = text.find("\n", end - overlap, end)
        start = next_line + 1 if next_line >= 0 else end - overlap


def _passages(record: Record) -> list[tuple[str, str]]:
    rows = (record.extracted_json or {}).get("lab_rows", [])
    if rows:
        result = []
        for start in range(0, len(rows), 5):
            batch = rows[start:start + 5]
            lines = [
                f"{row['DATE']} | {row['DESCRIPTION']} | {row['VALUE']} {row['UNITS']} | "
                f"Test code {row['CODE']} | Encounter {row['ENCOUNTER']}"
                for row in batch
            ]
            result.append((f"CSV results {start + 1}–{start + len(batch)}",
                           f"Patient ID: {rows[0]['PATIENT']}\n" + "\n".join(lines)))
        return result

    if record.content_type == "application/pdf":
        passages = [
            (f"PDF page {number}", snippet)
            for number, text in storage.pdf_pages(record.user_id, record.stored_name)
            for snippet in _chunk_text(text)
        ]
        if passages:
            return passages

    details = "\n".join(line for line in (record.extracted_text or "").splitlines() if "[offline mode]" not in line)
    return [("Reviewed extraction", snippet) for snippet in _chunk_text(details)]


def embedding_model() -> str:
    return config.LLM_EMBED_MODEL if config.LLM_EMBED_API_KEY else "local-word-hash-v1"


def _labeled(record: Record, content: str) -> str:
    return f"{record.original_name} | {record.record_type or 'record'} | {record.doc_date or 'see source for dates'}\n{content}"


async def index_record(record: Record, db: Session) -> None:
    passages = await run_in_threadpool(_passages, record)
    model = embedding_model()
    chunks = []
    for start in range(0, len(passages), 32):
        batch = passages[start:start + 32]
        try:
            texts = [_labeled(record, content) for _, content in batch]
            vectors = await llm.embed(texts, input_type="document")
        except (httpx.HTTPError, ValueError):
            LOG.warning("Embedding unavailable for record %s", record.id)
            vectors = None
        for offset, (source, content) in enumerate(batch):
            vec = np.asarray(vectors[offset], dtype=np.float32) if vectors is not None else np.empty(0, dtype=np.float32)
            chunks.append(Chunk(record_id=record.id, chunk_index=start + offset, content=content,
                                embedding=vec.tobytes(), dim=vec.size, source=source, embedding_model=model))
    db.query(Chunk).filter_by(record_id=record.id).delete()
    db.add_all(chunks)
    db.commit()


def _lexical_scores(query: str, passages: list[str]) -> list[float]:
    terms = set(_words(query))
    tokens = [Counter(_words(passage)) for passage in passages]
    lengths = [sum(counts.values()) for counts in tokens]
    average = sum(lengths) / max(len(lengths), 1) or 1
    weights = {}
    for term in terms:
        matches = sum(term in counts for counts in tokens)
        weights[term] = math.log1p((len(tokens) - matches + 0.5) / (matches + 0.5))
    scores = []
    for counts, length in zip(tokens, lengths):
        scale = 1.2 * (0.25 + 0.75 * length / average)
        scores.append(sum(weights[term] * counts[term] * 2.2 / (counts[term] + scale)
                          for term in terms if counts[term]))
    return scores


def rank_vectors(query: np.ndarray, vectors: np.ndarray) -> list[int]:
    matrix = np.array(vectors, dtype=np.float32, order="C", copy=True)
    needle = np.array(query, dtype=np.float32, order="C", copy=True).reshape(1, -1)
    faiss.normalize_L2(matrix)
    faiss.normalize_L2(needle)
    index = faiss.IndexFlatIP(needle.shape[1])
    index.add(matrix)
    scores, positions = index.search(needle, min(SHORTLIST_SIZE, index.ntotal))
    matches = sorted(zip(scores[0], positions[0]), key=lambda hit: (-hit[0], hit[1]))
    return [int(position) for score, position in matches if position >= 0 and score > 0]


async def search(query: str, records: list[Record], db: Session) -> list[tuple[Chunk, Record]]:
    by_id = {record.id: record for record in records}
    chunks = db.query(Chunk).filter(Chunk.record_id.in_(by_id)).order_by(Chunk.id).all()
    model = embedding_model()
    current = {chunk.record_id for chunk in chunks if chunk.source and chunk.embedding_model == model}
    missing = [record for record in records if record.id not in current]
    for record in missing:
        await index_record(record, db)
    if missing:
        chunks = db.query(Chunk).filter(Chunk.record_id.in_(by_id)).order_by(Chunk.id).all()
    if not chunks:
        return []

    hits = [(chunk, by_id[chunk.record_id]) for chunk in chunks]
    passages = [_labeled(record, chunk.content) for chunk, record in hits]
    lexical = _lexical_scores(query, passages)
    lexical_order = sorted((i for i, score in enumerate(lexical) if score > 0), key=lambda i: -lexical[i])
    vector_order = []
    if any(chunk.dim for chunk in chunks):
        try:
            query_vectors = await llm.embed([query], input_type="query")
            if query_vectors is not None:
                vector = query_vectors[0]
                compatible = [(i, np.frombuffer(chunk.embedding, dtype=np.float32))
                              for i, chunk in enumerate(chunks)
                              if chunk.embedding_model == model and chunk.embedding
                              and chunk.dim == vector.size and len(chunk.embedding) == vector.size * 4]
                if compatible:
                    indices, vectors = zip(*compatible)
                    order = await run_in_threadpool(rank_vectors, vector, np.stack(vectors))
                    vector_order = [indices[i] for i in order]
        except (httpx.HTTPError, ValueError):
            LOG.warning("Query embedding unavailable; using lexical search")

    fused: Counter[int] = Counter()
    for ranking in (lexical_order, vector_order):
        for rank, index in enumerate(ranking[:SHORTLIST_SIZE], 1):
            fused[index] += 1 / (60 + rank)
    candidates = sorted(fused, key=lambda i: (-fused[i], -lexical[i], i))[:SHORTLIST_SIZE]
    if not candidates:
        return []

    if config.RERANK_ENABLED and config.LLM_RERANK_API_KEY:
        try:
            scores = await llm.rerank(query, [passages[i] for i in candidates])
            if len(scores) == len(candidates):
                candidates = [index for _, index in sorted(zip(scores, candidates), key=lambda item: -item[0])]
        except (httpx.HTTPError, ValueError):
            LOG.warning("Reranking unavailable; using hybrid ranking")

    return [hits[i] for i in candidates[:10]]
