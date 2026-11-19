"""Record routes: upload, AI extraction, review/confirm, file serving, delete."""
from __future__ import annotations

import json
from urllib.parse import quote

import numpy as np
from fastapi import APIRouter, Depends, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session
from starlette import status

from .. import config, llm, security, storage
from ..db import Chunk, Record, get_db

router = APIRouter()


def _chunk_text(text: str, size: int = 900, overlap: int = 80) -> list[str]:
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return []
    parts = []
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        parts.append(text[start:end])
        if end == len(text):
            break
        start = end - overlap
    return parts


def _text_for_rag(extracted: dict | None, raw_text: str | None) -> str:
    bits = []
    if extracted:
        if extracted.get("title"):
            bits.append(f"Title: {extracted['title']}")
        if extracted.get("record_type"):
            bits.append(f"Type: {extracted['record_type']}")
        if extracted.get("doc_date"):
            bits.append(f"Date: {extracted['doc_date']}")
        if extracted.get("provider"):
            bits.append(f"Provider: {extracted['provider']}")
        for kv in extracted.get("key_values") or []:
            unit = kv.get("unit") or ""
            bits.append(f"{kv.get('name')}: {kv.get('value')} {unit}".strip())
        if extracted.get("medications"):
            bits.append("Medications: " + "; ".join(extracted["medications"]))
        if extracted.get("diagnoses"):
            bits.append("Diagnoses: " + "; ".join(extracted["diagnoses"]))
        if extracted.get("notes"):
            bits.append(f"Notes: {extracted['notes']}")
    if raw_text:
        bits.append(raw_text)
    return "\n".join(bits)


def _render_page_png(raw: bytes, content_type: str) -> bytes | None:
    """First page of a PDF -> PNG bytes for the vision model; images pass through.

    Works on decrypted bytes in memory, so plaintext never touches the disk.
    """
    try:
        import fitz  # pymupdf
    except ImportError:
        return None
    if content_type != "application/pdf":
        return raw
    with fitz.open(stream=raw, filetype="pdf") as doc:
        page = doc[0]
        pix = page.get_pixmap(dpi=150)
        return pix.tobytes("png")


@router.post("/upload")
@security.limiter.limit("10/minute")
async def upload_record(
    request: Request,
    file: UploadFile,
    db: Session = Depends(get_db),
):
    uid = security.require_user(request)
    stored, ext, ctype, size = storage.store_upload(uid, file)
    rec = Record(user_id=uid, original_name=file.filename or "untitled", stored_name=stored,
                 content_type=ctype, size_bytes=size)
    db.add(rec)
    db.commit()
    security.audit(db, uid, "upload", rec.id)

    # Rendering + vision extraction (pages visible to the model only)
    raw = storage.read_file(uid, stored)
    png = await run_in_threadpool(_render_page_png, raw, ctype)
    if png:
        try:
            extracted = await llm.vision_extract(png, ctype, rec.original_name)
            rec.extracted_json = extracted
            rec.extracted_text = _text_for_rag(extracted, None)
            rec.record_type = extracted.get("record_type")
            rec.doc_date = extracted.get("doc_date") or None
            rec.provider = extracted.get("provider") or None
            db.commit()
        except Exception:
            # Keep the upload; extraction can be retried from the review page.
            pass
    return RedirectResponse(f"/records/{rec.id}/review", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/records/{record_id}/confirm")
async def confirm_record(
    request: Request,
    record_id: str,
    db: Session = Depends(get_db),
    title: str = Form(""),
    doc_date: str = Form(""),
    provider: str = Form(""),
    record_type: str = Form("other"),
    notes: str = Form(""),
    medications: str = Form(""),
    diagnoses: str = Form(""),
    csrf_token: str = Form(""),
):
    uid = security.require_user(request)
    rec = _owned_record(db, uid, record_id)
    if not security.verify_csrf(request, csrf_token):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "CSRF check failed")
    extracted = rec.extracted_json or {}
    extracted.update({
        "title": title.strip() or extracted.get("title"),
        "doc_date": doc_date or extracted.get("doc_date"),
        "provider": provider.strip() or extracted.get("provider"),
        "record_type": record_type,
        "notes": notes.strip() or extracted.get("notes"),
        "medications": [m.strip() for m in medications.split(",") if m.strip()] or extracted.get("medications", []),
        "diagnoses": [d.strip() for d in diagnoses.split(",") if d.strip()] or extracted.get("diagnoses", []),
    })
    rec.extracted_json = extracted
    rec.extracted_text = _text_for_rag(extracted, None)
    rec.record_type = record_type
    rec.doc_date = extracted.get("doc_date") or None
    rec.provider = extracted.get("provider") or None
    rec.status = "confirmed"
    db.commit()
    security.audit(db, uid, "confirm", rec.id)
    await _reindex_chunks(rec, db)
    return RedirectResponse("/dashboard", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/records/{record_id}/re-extract")
async def re_extract(request: Request, record_id: str, db: Session = Depends(get_db)):
    uid = security.require_user(request)
    rec = _owned_record(db, uid, record_id)
    raw = storage.read_file(uid, rec.stored_name)
    png = await run_in_threadpool(_render_page_png, raw, rec.content_type)
    if png:
        try:
            extracted = await llm.vision_extract(png, rec.content_type, rec.original_name)
            rec.extracted_json = extracted
            rec.extracted_text = _text_for_rag(extracted, None)
            rec.record_type = extracted.get("record_type")
            rec.doc_date = extracted.get("doc_date") or None
            rec.provider = extracted.get("provider") or None
            db.commit()
            security.audit(db, uid, "re-extract", rec.id)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(502, f"Extraction failed: {e}")
    return RedirectResponse(f"/records/{record_id}/review", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/records/{record_id}/file")
async def get_file(request: Request, record_id: str, db: Session = Depends(get_db)):
    uid = security.require_user(request)
    rec = _owned_record(db, uid, record_id)
    raw = storage.read_file(uid, rec.stored_name)
    # Same Content-Disposition FileResponse produced before files were encrypted.
    name = rec.original_name
    quoted = quote(name)
    disposition = (f'attachment; filename*=utf-8\'\'{quoted}' if quoted != name
                   else f'attachment; filename="{name}"')
    return Response(content=raw, media_type=rec.content_type,
                    headers={"X-Content-Type-Options": "nosniff",
                             "Content-Disposition": disposition})


@router.post("/records/{record_id}/delete")
async def delete_record(request: Request, record_id: str, db: Session = Depends(get_db)):
    uid = security.require_user(request)
    rec = _owned_record(db, uid, record_id)
    db.query(Chunk).filter(Chunk.record_id == record_id).delete()
    storage.delete_file(uid, rec.stored_name)
    db.delete(rec)
    db.commit()
    security.audit(db, uid, "delete", record_id)
    return RedirectResponse("/dashboard", status_code=status.HTTP_303_SEE_OTHER)


async def _reindex_chunks(rec: Record, db: Session) -> None:
    db.query(Chunk).filter(Chunk.record_id == rec.id).delete()
    text = rec.extracted_text or ""
    parts = _chunk_text(text)
    if not parts:
        db.commit()
        return
    vectors = await llm.embed(parts, input_type="document")
    if vectors is None:
        db.commit()
        return
    for i, (part, vec) in enumerate(zip(parts, vectors)):
        db.add(Chunk(record_id=rec.id, chunk_index=i, content=part,
                     embedding=vec.astype(np.float32).tobytes(), dim=int(vec.shape[0])))
    db.commit()


def _owned_record(db: Session, uid: str, record_id: str) -> Record:
    rec = db.query(Record).filter(Record.id == record_id, Record.user_id == uid).first()
    if not rec:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Record not found")
    return rec


import re  # noqa: E402
