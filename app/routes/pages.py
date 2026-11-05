"""HTML page routes (server-rendered templates)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session
from starlette import status

from .. import config, security
from ..db import Chunk, Record, get_db

router = APIRouter()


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


@router.get("/timeline", response_class=HTMLResponse)
async def timeline(request: Request, db: Session = Depends(get_db)):
    uid = security.require_user(request)
    records = (db.query(Record).filter(Record.user_id == uid, Record.status == "confirmed")
               .order_by(Record.created_at.desc()).all())
    return _tpl(request, "timeline.html", records=records, current="timeline")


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
