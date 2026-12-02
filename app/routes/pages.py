"""HTML page routes (server-rendered templates)."""
from __future__ import annotations

import csv
import io
import uuid
from datetime import date
from itertools import islice
from typing import Any

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session
from starlette import status
from starlette.concurrency import run_in_threadpool

from .. import config, patient_context, patients, security, storage
from ..db import Chunk, Patient, PatientContext, Record, get_db

router = APIRouter()

# Same list the review form offers (app/templates/review.html).
RECORD_TYPES = ("lab", "imaging", "prescription", "visit", "vaccine", "invoice", "other")
MAX_QUERY_LEN = 100
MAX_LAB_ROW_MATCHES = 6  # matching CSV rows shown on a timeline entry
SNIPPET_CHARS = 70       # context on each side of a match in document text


def _csrf(request: Request) -> str:
    return security.make_csrf_token(request.cookies.get(config.COOKIE_NAME) or "")


def _tpl(request: Request, name: str, **ctx):
    ctx.setdefault("csrf_token", _csrf(request))
    return request.app.state.templates.TemplateResponse(request, name, ctx)


def _patient_context(request: Request, db: Session, uid: str) -> dict:
    choices = patients.collections(db, uid)
    labels = patients.labels(db, uid, choices)
    active = patients.selected(request, choices) or ""
    return {"patient_choices": choices, "patient_labels": labels, "active_patient": active,
            "active_member_name": labels.get(active, "Me")}


@router.post("/patient")
async def switch_patient(request: Request, patient_id: str = Form(""), csrf_token: str = Form(""),
                         page: str = Form("dashboard"), db: Session = Depends(get_db)):
    uid = security.require_user(request)
    if not security.verify_csrf(request, csrf_token):
        raise HTTPException(403, "CSRF check failed")
    if patient_id not in patients.collections(db, uid):
        raise HTTPException(404, "Patient collection not found")
    destination = page if page in {"dashboard", "timeline", "explain", "about-you", "family"} else "dashboard"
    response = RedirectResponse(f"/{destination}", status_code=303)
    response.set_cookie(patients.COOKIE, patient_id, httponly=True, samesite="lax",
                        secure=config.SECURE_COOKIES)
    return response


@router.get("/family", response_class=HTMLResponse)
async def family_page(request: Request, db: Session = Depends(get_db)):
    uid = security.require_user(request)
    return _tpl(request, "family.html", current="family", **_patient_context(request, db, uid))


@router.post("/family")
async def save_family_member(request: Request, action: str = Form(...), name: str = Form(..., max_length=80),
                             member_id: str = Form(""), csrf_token: str = Form(""),
                             db: Session = Depends(get_db)):
    uid = security.require_user(request)
    if not security.verify_csrf(request, csrf_token):
        raise HTTPException(403, "CSRF check failed")
    name = name.strip()
    if not name:
        raise HTTPException(400, "Enter a name for the family member.")
    members = db.query(Patient).filter_by(user_id=uid).all()
    if action == "add":
        if not members:
            db.add(Patient(user_id=uid, id="", position=0, display_name="Me"))
        key = f"family-{uuid.uuid4()}"
        position = max((member.position for member in members), default=0) + 1
        db.add(Patient(user_id=uid, id=key, position=position, display_name=name))
    elif action == "rename":
        member = db.get(Patient, (uid, member_id))
        if member is None:
            if member_id:
                raise HTTPException(404, "Family member not found")
            member = Patient(user_id=uid, id="", position=0)
            db.add(member)
        member.display_name = name
    else:
        raise HTTPException(400, "Unknown family action")
    db.commit()
    security.audit(db, uid, "save_family_member", None)
    return RedirectResponse("/family", status_code=303)


@router.get("/about-you", response_class=HTMLResponse)
async def about_you(request: Request, saved: bool = False, db: Session = Depends(get_db)):
    uid = security.require_user(request)
    selection = _patient_context(request, db, uid)
    entry = db.get(PatientContext, (uid, selection["active_patient"]))
    questions = patient_context.questions_for(selection["active_patient"]).items()
    return _tpl(request, "about_you.html", current="about-you", questions=questions,
                answers=entry.answers if entry else {}, dates=(entry.answer_dates or {}) if entry else {},
                max_length=patient_context.MAX_ANSWER_LENGTH, saved=saved, **selection)


@router.get("/tech-explanation", response_class=HTMLResponse)
async def tech_explanation(request: Request):
    security.require_user(request)
    return _tpl(request, "tech_explanation.html", current="tech-explanation")


@router.post("/about-you")
async def save_about_you(request: Request, db: Session = Depends(get_db)):
    uid = security.require_user(request)
    form = await request.form()
    if not security.verify_csrf(request, form.get("csrf_token")):
        raise HTTPException(403, "CSRF check failed")
    active_patient = patients.selected(request, patients.collections(db, uid)) or ""
    if form.get("patient_id") != active_patient:
        raise HTTPException(409, "The selected patient changed. Reopen About you before saving.")

    answers = {}
    for key in patient_context.questions_for(active_patient):
        response = form.get(key, "")
        if not isinstance(response, str) or len(response) > patient_context.MAX_ANSWER_LENGTH:
            raise HTTPException(400, "Keep each answer to 600 characters or fewer.")
        if response.strip():
            answers[key] = response.strip()
    await patient_context.save_answers(db, uid, active_patient, answers)
    security.audit(db, uid, "save_patient_context", None)
    return RedirectResponse("/about-you?saved=1", status_code=303)


@router.get("/", include_in_schema=False)
async def home(request: Request):
    if security.current_user_or_none(request):
        return RedirectResponse("/dashboard", status_code=status.HTTP_307_TEMPORARY_REDIRECT)
    return RedirectResponse("/login", status_code=status.HTTP_307_TEMPORARY_REDIRECT)


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, error: str = ""):
    return _tpl(request, "login.html", error=error)


@router.get("/signup", response_class=HTMLResponse)
async def signup_page(request: Request, error: str = ""):
    return _tpl(request, "signup.html", error=error)


@router.get("/dashboard", response_class=HTMLResponse)
async def dashboard(request: Request, db: Session = Depends(get_db), uploaded: bool = False):
    uid = security.require_user(request)
    records = patients.records_for(request, db, uid).order_by(Record.updated_at.desc()).all()
    confirmed = [r for r in records if r.status == "confirmed"]
    pending = sorted((r for r in records if r.status in {"pending_review", "flagged"}), key=lambda r: r.created_at)
    rejected = [r for r in records if r.status == "rejected"]
    stats = {
        "records": len(confirmed),
        "pending": len(pending),
        "storage_kb": round(sum(r.size_bytes for r in records) / 1024, 1),
    }
    return _tpl(request, "dashboard.html", records=records, confirmed=confirmed,
                pending=pending, rejected=rejected, stats=stats, uploaded=uploaded, current="dashboard",
                **_patient_context(request, db, uid))


def _parse_day(value: str) -> date | None:
    """YYYY-MM-DD -> date; anything else -> None (bad input is ignored, never a 500)."""
    try:
        return date.fromisoformat((value or "").strip())
    except ValueError:
        return None


def _record_day(rec: Record) -> date:
    """The date a record belongs to on the timeline: its document date, else its upload date."""
    return _parse_day(rec.doc_date or "") or rec.created_at.date()


def _key_values(rec: Record) -> list[dict[str, Any]]:
    """Extracted {name, value, unit} entries, skipping anything malformed from the model."""
    out = []
    for kv in (rec.extracted_json or {}).get("key_values") or []:
        if isinstance(kv, dict) and kv.get("name"):
            out.append({"name": kv.get("name"), "value": kv.get("value"), "unit": kv.get("unit")})
    return out


def _lab_rows(rec: Record) -> list[dict[str, Any]]:
    """Lab rows of a CSV upload as {name, value, unit, date}, newest first; malformed rows skipped."""
    rows = [row for row in (rec.extracted_json or {}).get("lab_rows") or []
            if isinstance(row, dict) and row.get("DESCRIPTION")]
    rows.sort(key=lambda row: str(row.get("DATE", "")), reverse=True)
    return [{"name": row["DESCRIPTION"], "value": row.get("VALUE"), "unit": row.get("UNITS"),
             "date": str(row.get("DATE", ""))[:10]} for row in rows]


def _value_text(entry: dict[str, Any]) -> str:
    return " ".join(str(entry.get(k) or "") for k in ("name", "value", "unit")).casefold()


def _document_chunks(db: Session, records: list[Record]) -> dict[str, list[str]]:
    """PDF page text already indexed for search (Chunk rows, which overlap a little), per record
    id, in order. Never reads files."""
    ids = [r.id for r in records if r.content_type == "application/pdf"]
    if not ids:
        return {}
    texts: dict[str, list[str]] = {}
    for chunk in (db.query(Chunk).filter(Chunk.record_id.in_(ids), Chunk.source.like("PDF page%"))
                  .order_by(Chunk.record_id, Chunk.chunk_index)):
        texts.setdefault(chunk.record_id, []).append(chunk.content)
    return texts


def _snippet(chunks: list[str], needle: str) -> str:
    """A short, single-line excerpt around the first match of needle (case-insensitive).
    Taken from one chunk, so the overlap between chunks is never shown twice."""
    for text in chunks:
        at = text.casefold().find(needle)
        if at >= 0:
            start, end = max(at - SNIPPET_CHARS, 0), min(at + len(needle) + SNIPPET_CHARS, len(text))
            excerpt = " ".join(text[start:end].split())
            return ("…" if start else "") + excerpt + ("…" if end < len(text) else "")
    return ""


def _search_text(rec: Record, document_text: str = "") -> str:
    """Everything a user might search for on one record, case-folded: extracted fields,
    CSV lab rows, and the PDF text already indexed for search."""
    ex = rec.extracted_json or {}
    parts: list[Any] = [rec.original_name, rec.provider, rec.record_type, ex.get("title"), ex.get("notes")]
    parts += list(ex.get("medications") or []) + list(ex.get("diagnoses") or [])
    for kv in _key_values(rec) + _lab_rows(rec):
        parts += [kv["name"], kv["value"], kv["unit"]]
    parts.append(document_text)
    return " ".join(str(p) for p in parts if p).casefold()


@router.get("/timeline", response_class=HTMLResponse)
async def timeline(
    request: Request,
    db: Session = Depends(get_db),
    q: str = "",
    record_type: str = Query("", alias="type"),
    date_from: str = Query("", alias="from"),
    date_to: str = Query("", alias="to"),
):
    """Health timeline with URL-shareable filters, e.g. /timeline?type=lab&from=2026-09-01&q=a1c."""
    uid = security.require_user(request)
    # Scoped to the selected family member (main), then filtered (Task 3).
    all_records = (patients.records_for(request, db, uid).filter(Record.status == "confirmed")
                   .order_by(Record.created_at.desc()).all())

    query = q.strip()[:MAX_QUERY_LEN]
    needle = query.casefold()
    rtype = record_type.strip().lower()
    if rtype not in RECORD_TYPES:
        rtype = ""
    start, end = _parse_day(date_from), _parse_day(date_to)
    ignored_dates = bool((date_from.strip() and not start) or (date_to.strip() and not end))
    if start and end and start > end:
        start, end = end, start

    # Seeded/CSV records carry no extracted key_values, so search also covers CSV lab rows and
    # the PDF text already indexed for search (loaded only when there is a query).
    documents = _document_chunks(db, all_records) if needle else {}
    records = []
    for rec in all_records:
        day = _record_day(rec)
        if rtype and (rec.record_type or "other") != rtype:
            continue
        if (start and day < start) or (end and day > end):
            continue
        if needle and needle not in _search_text(rec, "\n".join(documents.get(rec.id, []))):
            continue
        records.append(rec)

    key_values, lab_matches, snippets = {}, {}, {}
    for rec in records:
        kvs = _key_values(rec)
        for kv in kvs:
            kv["match"] = bool(needle) and needle in _value_text(kv)
        key_values[rec.id] = kvs
        if needle:
            rows = [row for row in _lab_rows(rec) if needle in _value_text(row)]
            if rows:
                lab_matches[rec.id] = {"rows": rows[:MAX_LAB_ROW_MATCHES],
                                       "more": max(len(rows) - MAX_LAB_ROW_MATCHES, 0)}
            elif not any(kv["match"] for kv in kvs) and rec.id in documents:
                snippets[rec.id] = _snippet(documents[rec.id], needle)

    filters = {"q": query, "type": rtype,
               "from": start.isoformat() if start else "", "to": end.isoformat() if end else ""}
    return _tpl(request, "timeline.html", records=records, key_values=key_values, filters=filters,
                lab_matches=lab_matches, snippets=snippets,
                filters_active=any(filters.values()), ignored_dates=ignored_dates,
                total=len(all_records), record_types=RECORD_TYPES, current="timeline",
                **_patient_context(request, db, uid))


@router.get("/records/{record_id}/review", response_class=HTMLResponse)
async def review_page(request: Request, record_id: str, db: Session = Depends(get_db)):
    uid = security.require_user(request)
    rec = db.query(Record).filter(Record.id == record_id, Record.user_id == uid).first()
    if not rec:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Record not found")
    labels = patients.labels(db, uid, patients.collections(db, uid))
    return _tpl(request, "review.html", rec=rec, extracted=rec.extracted_json or {}, current="records",
                record_member_name=labels.get(rec.patient_id or "", "Me"))


def _csv_head(raw: bytes) -> tuple[list[str], list[list[str]], bool]:
    """First rows of a stored lab CSV, from decrypted bytes (see storage.read_file)."""
    reader = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""))
    header = next(reader, [])
    rows = list(islice(reader, 6))
    return header, rows[:5], len(rows) > 5


@router.get("/records/{record_id}/preview", response_class=HTMLResponse)
async def preview_page(request: Request, record_id: str, db: Session = Depends(get_db)):
    uid = security.require_user(request)
    rec = patients.records_for(request, db, uid).filter(Record.id == record_id).first()
    if not rec:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Record not found")
    storage.resolve_file(uid, rec.stored_name)  # 404 if the file is missing
    csv_head = None
    if rec.content_type == "text/csv":
        csv_head = await run_in_threadpool(_csv_head, storage.read_file(uid, rec.stored_name))
    response = _tpl(request, "record_preview.html", rec=rec, csv_head=csv_head, current="dashboard")
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/explain", response_class=HTMLResponse)
async def explain_page(request: Request, follow_up: bool = False, db: Session = Depends(get_db)):
    uid = security.require_user(request)
    question = patient_context.FOLLOW_UP_QUESTION if follow_up else ""
    return render_explain(request, db, uid, across_question=question)


def render_explain(request: Request, db: Session, uid: str, **context):
    records = (patients.records_for(request, db, uid).filter(Record.status == "confirmed")
               .order_by(Record.created_at.desc()).all())
    return _tpl(request, "explain.html", records=records, current="explain",
                **_patient_context(request, db, uid), **context)


@router.get("/chat", include_in_schema=False)
async def chat_page(request: Request):
    security.require_user(request)
    return RedirectResponse("/explain#ask-your-records", status_code=303)


@router.post("/records/{record_id}/explain")
async def explain_record_json(request: Request, record_id: str, db: Session = Depends(get_db)):
    from fastapi.responses import JSONResponse

    from .. import llm

    uid = security.require_user(request)
    rec = patients.records_for(request, db, uid).filter(Record.id == record_id, Record.status == "confirmed").first()
    if not rec:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Record not found")
    if not security.verify_csrf(request, request.headers.get("x-csrf-token", "")):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "CSRF check failed")
    text, coverage = await run_in_threadpool(_summary_source, rec)
    context = patient_context.prompt_context(db, uid, rec.patient_id or "")
    explanation = await llm.explain_record(text, rec.record_type, patient_context=context)
    security.audit(db, uid, "explain", rec.id)
    return JSONResponse({"title": rec.original_name, "explanation": explanation, "coverage": coverage})


def _summary_source(record: Record) -> tuple[str, str]:
    remaining = 24_000
    excerpts = []
    rows = (record.extracted_json or {}).get("lab_rows", [])
    if rows:
        for number, row in enumerate(rows, 1):
            line = f"[Row {number}] {row['DATE']} | {row['DESCRIPTION']} | {row['VALUE']} {row['UNITS']}"
            if len(line) > remaining:
                break
            excerpts.append(line)
            remaining -= len(line) + 1
        return "\n".join(excerpts), f"CSV rows included: {len(excerpts)} of {len(rows)}."

    if record.content_type == "application/pdf":
        pages_seen = 0
        unreadable = []
        for number, text in storage.pdf_pages(record.user_id, record.stored_name, include_empty=True):
            pages_seen = number
            if not text:
                unreadable.append(number)
                continue
            excerpt = f"[Page {number}]\n{text}"
            if len(excerpt) > remaining:
                if remaining > 100:
                    excerpts.append(excerpt[:remaining])
                return "\n\n".join(excerpts), f"Read through part of page {number}. The remaining text was omitted."
            excerpts.append(excerpt)
            remaining -= len(excerpt) + 2
        if excerpts:
            coverage = f"Readable PDF text from {len(excerpts)} of {pages_seen} pages."
            if unreadable:
                skipped = ", ".join(map(str, unreadable[:10]))
                more = f" and {len(unreadable) - 10} more" if len(unreadable) > 10 else ""
                coverage += f" Skipped pages without selectable text: {skipped}{more}."
            return "\n\n".join(excerpts), coverage

    details = record.extracted_text or ""
    if "[offline mode]" in details or not details.strip():
        return "", "No readable source text was available."
    coverage = "Based on reviewed extraction. Check the original file for details."
    if len(details) > remaining:
        coverage += " Some extracted text was omitted."
    return "[Reviewed extraction]\n" + details[:remaining], coverage
