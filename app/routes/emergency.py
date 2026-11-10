"""Emergency card: user-editable ER essentials + a signed, expiring QR link.

Privacy design (see SECURITY.md):
- The QR code encodes a READ-ONLY link (HMAC-signed, 24 h TTL), NOT the card data.
  Scanning the QR without the link being valid gets nothing.
- The public card view is served without login, but every view is audit-logged,
  the link expires, and the owner can rotate it instantly.
- All content is synthetic for this prototype.
"""
from __future__ import annotations

import io
from collections import OrderedDict

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session
from starlette import status

from .. import config, security
from ..db import Record, User, get_db

router = APIRouter()


def _card_data(db: Session, user: User) -> dict:
    """Assemble the emergency card contents from profile + confirmed records."""
    records = (db.query(Record).filter(Record.user_id == user.id, Record.status == "confirmed")
               .order_by(Record.created_at.desc()).all())
    meds = OrderedDict()
    dx = OrderedDict()
    recent_key_values: list[dict] = []
    for r in records:
        ext = r.extracted_json or {}
        for m in ext.get("medications") or []:
            meds.setdefault(m, r.doc_date or "")
        for d in ext.get("diagnoses") or []:
            dx.setdefault(d, r.doc_date or "")
        if not recent_key_values:
            recent_key_values = [{"name": kv.get("name", ""), "value": kv.get("value", ""),
                                  "unit": kv.get("unit") or ""} for kv in (ext.get("key_values") or [])][:5]
    return {
        "records": records,
        "medications": meds,
        "conditions": dx,
        "recent_key_values": recent_key_values,
    }


def _qr_png(url: str) -> bytes:
    import qrcode

    qr = qrcode.QRCode(border=2, box_size=10)
    qr.add_data(url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _public_url(request: Request, token: str) -> str:
    return str(request.base_url).rstrip("/") + f"/e/{token}"


def _tpl(request: Request, name: str, **ctx):
    ctx.setdefault("csrf_token", security.make_csrf_token(request.cookies.get(config.COOKIE_NAME) or ""))
    return request.app.state.templates.TemplateResponse(request, name, ctx)


@router.get("/emergency", response_class=HTMLResponse)
async def emergency_page(request: Request, db: Session = Depends(get_db)):
    uid = security.require_user(request)
    user = db.get(User, uid)
    if not user:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    token = security.make_emergency_token(uid)
    data = _card_data(db, user)
    return _tpl(request, "emergency.html", user=user, data=data,
                link_url=_public_url(request, token), current="emergency")


@router.post("/emergency")
async def emergency_save(
    request: Request,
    db: Session = Depends(get_db),
    display_name: str = Form(""),
    blood_type: str = Form(""),
    allergies: str = Form(""),
    emergency_contact_name: str = Form(""),
    emergency_contact_phone: str = Form(""),
    preferred_hospital: str = Form(""),
    csrf_token: str = Form(""),
):
    uid = security.require_user(request)
    if not security.verify_csrf(request, csrf_token):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "CSRF check failed")
    user = db.get(User, uid)
    if not user:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    user.display_name = display_name.strip() or None
    user.blood_type = blood_type.strip().upper() or None
    user.allergies = allergies.strip() or None
    user.emergency_contact_name = emergency_contact_name.strip() or None
    user.emergency_contact_phone = emergency_contact_phone.strip() or None
    user.preferred_hospital = preferred_hospital.strip() or None
    db.commit()
    security.audit(db, uid, "emergency_save", None)
    return RedirectResponse("/emergency", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/emergency/qr.png")
async def emergency_qr(request: Request):
    """QR image for the owner's current emergency link (re-fetched so it stays fresh)."""
    uid = security.require_user(request)
    token = security.make_emergency_token(uid)
    url = _public_url(request, token)
    png = _qr_png(url)
    return Response(content=png, media_type="image/png",
                    headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.get("/emergency/lockscreen", response_class=HTMLResponse)
async def emergency_lockscreen(request: Request, db: Session = Depends(get_db)):
    """Lock-screen-optimized view: tall dark card, big QR, essentials.

    Owner screenshots it and sets it as phone wallpaper — ER staff scan the QR
    straight from the lock screen. The underlying link still expires (24 h).
    """
    uid = security.require_user(request)
    user = db.get(User, uid)
    if not user:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    token = security.make_emergency_token(uid)
    data = _card_data(db, user)
    card_name = user.display_name or user.email.split("@")[0]
    return _tpl(request, "emergency_lockscreen.html", user=user, card_name=card_name,
                full_link=_public_url(request, token), data=data)


@router.get("/e/{token}", response_class=HTMLResponse)
async def emergency_view(token: str, request: Request, db: Session = Depends(get_db)):
    """Public read-only card for ER staff — no login, expires, audit-logged."""
    uid = security.read_emergency_token(token)
    if not uid:
        return _tpl(request, "emergency_invalid.html")
    user = db.get(User, uid)
    if not user:
        return _tpl(request, "emergency_invalid.html")
    security.audit(db, uid, "emergency_view", None)
    data = _card_data(db, user)
    card_name = user.display_name or user.email.split("@")[0]
    return _tpl(request, "emergency_card.html", user=user, card_name=card_name, data=data)
