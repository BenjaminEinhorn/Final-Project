"""Record routes: upload, AI extraction, review/confirm, file serving, delete."""
from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from starlette import status

from .. import config, llm, patients, retrieval, security, storage
from ..db import Chunk, Patient, Record, get_db

router = APIRouter()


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
        if rows := extracted.get("lab_rows"):
            bits.append(f"Patient ID: {rows[0]['PATIENT']}")
            bits.extend(
                f"{row['DATE']} | {row['DESCRIPTION']} | {row['VALUE']} {row['UNITS']} | "
                f"Test code: {row['CODE']} | Encounter ID: {row['ENCOUNTER']}"
                for row in rows
            )
    if raw_text:
        bits.append(raw_text)
    return "\n".join(bits)


def _render_page_png(raw: bytes, content_type: str, max_dimension: int | None = None) -> bytes | None:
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
        if max_dimension is not None:
            scale = min(150 / 72, max_dimension / max(page.rect.width, page.rect.height))
            return page.get_pixmap(matrix=fitz.Matrix(scale, scale)).tobytes("png")
        pix = page.get_pixmap(dpi=150)
        return pix.tobytes("png")


@router.post("/upload")
@security.limiter.limit("10/minute")
async def upload_record(
    request: Request,
    file: UploadFile,
    selected_member: str | None = Form(None),
    db: Session = Depends(get_db),
):
    uid = security.require_user(request)
    patient_id = patients.selected(request, patients.collections(db, uid))
    if selected_member is not None and selected_member != f"member:{patient_id or ''}":
        raise HTTPException(409, "The selected family member changed. Reload the Dashboard before uploading.")
    stored, ext, ctype, size, rows = storage.store_upload(uid, file)
    if rows and (patient_id or db.get(Patient, (uid, "")) is not None):
        try:
            _check_csv_member(db, uid, patient_id or "", rows[0]["PATIENT"])
        except (HTTPException, IntegrityError) as exc:
            db.rollback()
            storage.delete_file(uid, stored)
            if isinstance(exc, HTTPException):
                raise
            raise HTTPException(400, "This CSV ID is already linked to another family member.") from exc
    rec = Record(user_id=uid, patient_id=patient_id, original_name=file.filename or "untitled", stored_name=stored,
                 content_type=ctype, size_bytes=size)
    if rows is not None:
        rec.record_type = "lab"
        rec.extracted_json = {"record_type": "lab", "lab_rows": rows}
        rec.extracted_text = _text_for_rag(rec.extracted_json, None)
    db.add(rec)
    db.commit()
    security.audit(db, uid, "upload", rec.id)
    queue = RedirectResponse("/dashboard?uploaded=1#review-queue", status_code=status.HTTP_303_SEE_OTHER)
    if rows is not None:
        return queue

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
    return queue


def _check_csv_member(db: Session, uid: str, member_id: str, source_id: str) -> None:
    if member_id and not member_id.startswith("family-"):
        if source_id != member_id:
            raise HTTPException(400, "The CSV belongs to a different family member.")
        return
    if len(source_id) > 120:
        raise HTTPException(400, "The CSV patient ID exceeds 120 characters.")
    other = db.query(Patient.id).filter(
        Patient.user_id == uid, Patient.id != member_id,
        or_(Patient.id == source_id, Patient.source_patient_id == source_id),
    ).first()
    if other:
        raise HTTPException(400, "This CSV ID is already linked to another family member.")
    updated = db.query(Patient).filter(
        Patient.user_id == uid, Patient.id == member_id,
        or_(Patient.source_patient_id.is_(None), Patient.source_patient_id == source_id),
    ).update({"source_patient_id": source_id})
    if not updated:
        raise HTTPException(400, "The CSV belongs to a different family member.")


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
    if rec.status == "rejected":
        raise HTTPException(409, "Restore this upload to the queue before confirming it.")
    updated = db.query(Record).filter_by(id=record_id, status=rec.status).update({"status": "confirmed"})
    if not updated:
        raise HTTPException(409, "The review status changed. Reopen the record and try again.")
    # copy, don't mutate: SQLAlchemy's JSON column only saves when it gets a NEW object
    extracted = dict(rec.extracted_json or {})
    if rec.content_type == "text/csv":
        record_type = "lab"
        doc_date = ""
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
    db.commit()
    security.audit(db, uid, "confirm", rec.id)
    await retrieval.index_record(rec, db)
    return RedirectResponse("/dashboard", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/records/{record_id}/review-status")
async def update_review_status(request: Request, record_id: str, decision: str = Form(...),
                               csrf_token: str = Form(""), db: Session = Depends(get_db)):
    uid = security.require_user(request)
    if not security.verify_csrf(request, csrf_token):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "CSRF check failed")
    rec = _owned_record(db, uid, record_id)
    transitions = {
        "flag": ({"pending_review"}, "flagged"),
        "reject": ({"pending_review", "flagged"}, "rejected"),
        "restore": ({"flagged", "rejected"}, "pending_review"),
    }
    if decision not in transitions:
        raise HTTPException(400, "Unknown review action")
    allowed, target = transitions[decision]
    updated = db.query(Record).filter(Record.id == rec.id, Record.status.in_(allowed)).update({"status": target})
    if not updated:
        raise HTTPException(409, "The review status changed. Reopen the record and try again.")
    db.commit()
    security.audit(db, uid, decision, record_id)
    return RedirectResponse("/dashboard#rejected-uploads" if target == "rejected" else "/dashboard#review-queue",
                            status_code=status.HTTP_303_SEE_OTHER)


@router.post("/records/{record_id}/re-extract")
async def re_extract(request: Request, record_id: str, db: Session = Depends(get_db)):
    uid = security.require_user(request)
    rec = _owned_record(db, uid, record_id)
    if rec.content_type == "text/csv":
        return RedirectResponse(f"/records/{record_id}/review", status_code=status.HTTP_303_SEE_OTHER)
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
            if rec.status == "confirmed":
                await retrieval.index_record(rec, db)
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


@router.get("/records/{record_id}/preview/image")
async def preview_image(request: Request, record_id: str, db: Session = Depends(get_db)):
    uid = security.require_user(request)
    rec = patients.records_for(request, db, uid).filter(Record.id == record_id).first()
    if not rec:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Record not found")
    raw = storage.read_file(uid, rec.stored_name)  # decrypted in memory, never a file path
    headers = {"Cache-Control": "no-store"}
    if rec.content_type in {"image/jpeg", "image/png"}:
        return Response(raw, media_type=rec.content_type, headers=headers)
    if rec.content_type == "application/pdf":
        try:
            image = await run_in_threadpool(_render_page_png, raw, rec.content_type, 1600)
        except (IndexError, OSError, RuntimeError, ValueError):
            image = None
        if image:
            return Response(image, media_type="image/png", headers=headers)
    raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Image preview is unavailable")


@router.post("/records/{record_id}/delete")
async def delete_record(request: Request, record_id: str, db: Session = Depends(get_db)):
    uid = security.require_user(request)
    rec = _owned_record(db, uid, record_id)
    _remove_record(db, rec)
    security.audit(db, uid, "delete", record_id)
    return RedirectResponse("/dashboard", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/records/{record_id}/purge")
async def purge_rejected_upload(request: Request, record_id: str, csrf_token: str = Form(""),
                                db: Session = Depends(get_db)):
    uid = security.require_user(request)
    if not security.verify_csrf(request, csrf_token):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "CSRF check failed")
    rec = _owned_record(db, uid, record_id)
    claimed = db.query(Record).filter_by(id=record_id, user_id=uid, status="rejected").update({"status": "purging"})
    if not claimed:
        raise HTTPException(status.HTTP_409_CONFLICT, "Only rejected uploads can be purged.")
    _remove_record(db, rec)
    security.audit(db, uid, "purge", record_id)
    return RedirectResponse("/dashboard", status_code=status.HTTP_303_SEE_OTHER)


def _remove_record(db: Session, rec: Record) -> None:
    db.query(Chunk).filter(Chunk.record_id == rec.id).delete()
    storage.delete_file(rec.user_id, rec.stored_name)
    db.delete(rec)
    db.commit()


def _owned_record(db: Session, uid: str, record_id: str) -> Record:
    rec = db.query(Record).filter(Record.id == record_id, Record.user_id == uid).first()
    if not rec:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Record not found")
    return rec
