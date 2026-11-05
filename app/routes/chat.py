"""RAG chat: embed query -> cosine search over the user's own chunks -> grounded answer."""
from __future__ import annotations

import numpy as np
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from .. import config, llm, security
from ..db import Chunk, Record, get_db

router = APIRouter(prefix="/api")


class ChatIn(BaseModel):
    message: str


class ChatOut(BaseModel):
    answer: str
    citations: list[dict]
    offline: bool = False


@router.post("/chat")
@security.limiter.limit("20/minute")
async def chat_endpoint(request: Request, payload: ChatIn, db: Session = Depends(get_db)):
    uid = security.require_user(request)
    if not payload.message.strip():
        raise HTTPException(400, "Empty message")

    # 1. collect this user's chunks (confirmed records only)
    rows = (
        db.query(Chunk, Record)
        .join(Record, Chunk.record_id == Record.id)
        .filter(Record.user_id == uid, Record.status == "confirmed")
        .all()
    )
    if not rows:
        return ChatOut(answer="You don't have any confirmed records to ask about yet. "
                                "Upload one and confirm its extracted details first.",
                       citations=[], offline=False)

    # 2. embed the query
    offline = False
    q = await llm.embed([payload.message], input_type="query")
    if q is None:
        raise HTTPException(503, "Embedding endpoint unavailable")
    query_vec = q[0]

    docs = []
    for chunk, rec in rows:
        if chunk.embedding is None:
            continue
        vec = np.frombuffer(chunk.embedding, dtype=np.float32)
        docs.append((chunk, rec, vec))
    if not docs:
        raise HTTPException(409, "Records exist but have no embeddings yet; re-run extraction.")

    mat = np.stack([d[2] for d in docs])
    sims = llm.cosine_similarity(query_vec, mat)[0]
    order = np.argsort(-sims)[:5]

    # 3. rerank (optional)
    selected = [docs[i] for i in order]
    final = selected
    if config.RERANK_ENABLED:
        try:
            scores = await llm.rerank(payload.message, [c.content[:400] for c, _, _ in selected])
            final = [x for _, x in sorted(zip(scores, selected), key=lambda p: -p[0])][:5]
        except Exception:
            pass

    # 4. build context with citation markers
    context = []
    cites = []
    for i, (chunk, rec, _vec) in enumerate(final, 1):
        context.append(f"[{i}] (record: {rec.original_name}, {rec.record_type or 'record'}, "
                       f"{rec.doc_date or 'unknown date'})\n{chunk.content[:900]}")
        cites.append({"id": rec.id, "title": rec.original_name})
    user_msg = (
        "Question: {q}\n\nExcerpts from the user's own records:\n{ctx}\n\n"
        "Answer using only these excerpts; mark citations with [n]. "
        "Reminder: never medical advice.".format(q=payload.message, ctx="\n\n".join(context))
    )
    answer = await llm.chat([{"role": "system", "content": llm.SYSTEM_CHAT},
                             {"role": "user", "content": user_msg}])
    offline = answer.startswith("[offline mode]")
    security.audit(db, uid, "chat", None)
    return ChatOut(answer=answer, citations=cites, offline=offline)
