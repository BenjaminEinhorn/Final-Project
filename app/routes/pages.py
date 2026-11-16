"""HTML page routes (server-rendered templates)."""
from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session
from starlette import status

from .. import config, security
from ..db import Chunk, Record, get_db

router = APIRouter()

# Same list the review form offers (app/templates/review.html).
RECORD_TYPES = ("lab", "imaging", "prescription", "visit", "vaccine", "invoice", "other")
MAX_QUERY_LEN = 100


def _csrf(request: Request) -> str:
    return security.make_csrf_token(request.cookies.get(config.COOKIE_NAME) or "")


def _tpl(request: Request, name: str, **ctx):
    ctx.setdefault("csrf_token", _csrf(request))
    return request.app.state.templates.TemplateResponse(request, name, ctx)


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
async def dashboard(request: Request, db: Session = Depends(get_db)):
    uid = security.require_user(request)
    records = db.query(Record).filter(Record.user_id == uid).order_by(Record.updated_at.desc()).all()
    confirmed = [r for r in records if r.status == "confirmed"]
    pending = [r for r in records if r.status != "confirmed"]
    stats = {
        "records": len(confirmed),
        "pending": len(pending),
        "storage_kb": round(sum(r.size_bytes for r in records) / 1024, 1),
    }
    return _tpl(request, "dashboard.html", records=records, confirmed=confirmed,
                pending=pending, stats=stats, current="dashboard")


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


def _search_text(rec: Record) -> str:
    """Everything a user might search for on one record, case-folded."""
    ex = rec.extracted_json or {}
    parts: list[Any] = [rec.original_name, rec.provider, rec.record_type, ex.get("title"), ex.get("notes")]
    parts += list(ex.get("medications") or []) + list(ex.get("diagnoses") or [])
    for kv in _key_values(rec):
        parts += [kv["name"], kv["value"], kv["unit"]]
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
    all_records = (db.query(Record).filter(Record.user_id == uid, Record.status == "confirmed")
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

    records = []
    for rec in all_records:
        day = _record_day(rec)
        if rtype and (rec.record_type or "other") != rtype:
            continue
        if (start and day < start) or (end and day > end):
            continue
        if needle and needle not in _search_text(rec):
            continue
        records.append(rec)

    key_values = {}
    for rec in records:
        kvs = _key_values(rec)
        for kv in kvs:
            text = " ".join(str(kv[k] or "") for k in ("name", "value", "unit")).casefold()
            kv["match"] = bool(needle) and needle in text
        key_values[rec.id] = kvs

    filters = {"q": query, "type": rtype,
               "from": start.isoformat() if start else "", "to": end.isoformat() if end else ""}
    return _tpl(request, "timeline.html", records=records, key_values=key_values, filters=filters,
                filters_active=any(filters.values()), ignored_dates=ignored_dates,
                total=len(all_records), record_types=RECORD_TYPES, current="timeline")


@router.get("/records/{record_id}/review", response_class=HTMLResponse)
async def review_page(request: Request, record_id: str, db: Session = Depends(get_db)):
    uid = security.require_user(request)
    rec = db.query(Record).filter(Record.id == record_id, Record.user_id == uid).first()
    if not rec:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Record not found")
    return _tpl(request, "review.html", rec=rec, extracted=rec.extracted_json or {}, current="records")


@router.get("/explain", response_class=HTMLResponse)
async def explain_page(request: Request, db: Session = Depends(get_db)):
    uid = security.require_user(request)
    records = (db.query(Record).filter(Record.user_id == uid, Record.status == "confirmed")
               .order_by(Record.created_at.desc()).all())
    return _tpl(request, "explain.html", records=records, current="explain")


@router.get("/chat", response_class=HTMLResponse)
async def chat_page(request: Request):
    security.require_user(request)
    return _tpl(request, "chat.html", current="chat")


@router.post("/records/{record_id}/explain", response_class=HTMLResponse)
async def explain_record_json(request: Request, record_id: str, db: Session = Depends(get_db)):
    from fastapi.responses import JSONResponse

    from .. import llm

    uid = security.require_user(request)
    rec = db.query(Record).filter(Record.id == record_id, Record.user_id == uid, Record.status == "confirmed").first()
    if not rec:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Record not found")
    if not security.verify_csrf(request, request.headers.get("x-csrf-token", "")):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "CSRF check failed")
    text = (rec.extracted_text or "")[:4000] or "No extractable text for this record."
    explanation = await llm.explain_record(text, rec.record_type)
    security.audit(db, uid, "explain", rec.id)
    return JSONResponse({"title": rec.original_name, "explanation": explanation})
