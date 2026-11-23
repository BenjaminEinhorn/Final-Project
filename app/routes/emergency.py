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
from urllib.parse import quote, urlsplit

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session
from starlette import status

from .. import config, patients, security
from ..db import Record, User, get_db

router = APIRouter()


def _card_data(db: Session, user: User) -> dict:
    """Assemble the emergency card contents from profile + confirmed records."""
    members = patients.collections(db, user.id)
    owner_collection = (members[0] or None) if members else None
    records = (db.query(Record).filter(Record.user_id == user.id, Record.status == "confirmed",
                                       Record.patient_id == owner_collection)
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


def _wallpaper_png(user: User, data: dict, size: str = "iphone") -> bytes:
    """Render a real phone wallpaper with the emergency card, clock zone kept clear.

    iPhone: 1290x2796 (3x) · Android: 1080x2400. The top band is left dark and
    sparse so the OS clock/status stay legible.
    """
    from PIL import Image, ImageDraw, ImageFont

    W, H = (1290, 2796) if size == "iphone" else (1080, 2400)
    font_paths = [
        ("/System/Library/Fonts/Supplemental/Arial Bold.ttf", "/System/Library/Fonts/Supplemental/Arial.ttf"),
        ("/System/Library/Fonts/Supplemental/Helvetica.ttc", None),
    ]

    def font(bold: bool, px: int) -> ImageFont.FreeTypeFont:
        for bold_p, reg_p in font_paths:
            try:
                return ImageFont.truetype(bold_p if bold else (reg_p or bold_p), px)
            except Exception:
                continue
        return ImageFont.load_default()

    # vertical gradient: slate-950 -> teal-950-ish
    top = (2, 6, 23)
    bot = (3, 32, 32)
    img = Image.new("RGB", (W, H))
    px_map = img.load()
    for y in range(H):
        t = y / (H - 1)
        r = int(top[0] + (bot[0] - top[0]) * t)
        g = int(top[1] + (bot[1] - top[1]) * t)
        b = int(top[2] + (bot[2] - top[2]) * t)
        for x in range(0, W, 4):
            px_map[x, y] = (r, g, b)
            if x + 1 < W:
                px_map[x + 1, y] = (r, g, b)
    img = img.resize((W, H))
    d = ImageDraw.Draw(img)

    accent = (96, 165, 250)
    white = (248, 250, 252)
    muted = (148, 163, 184)
    rose = (251, 113, 133)

    # header — kept BELOW the clock/Dynamic-Island zone (~top 13% stays clear)
    d.text((W // 2, int(H * 0.14)), "EMERGENCY HEALTH CARD", font=font(True, 54), fill=accent, anchor="ma")
    d.text((W // 2, int(H * 0.14) + 78), "scan the QR for the full card", font=font(False, 34), fill=muted, anchor="ma")

    # QR from the current link (same HMAC token as the page)
    token = security.make_emergency_token(user.id)
    url = _wallpaper_base_default(user, token)
    qr_img = _qr_image(url, box=18)
    qr_w, qr_h = qr_img.size
    qr_scale = int(W * 0.46) / qr_w
    nw, nh = int(qr_w * qr_scale), int(qr_h * qr_scale)
    qr_img = qr_img.resize((nw, nh), Image.LANCZOS)
    qx, qy = (W - nw) // 2, int(H * 0.205)
    pad = 36
    d.rounded_rectangle([qx - pad, qy - pad, qx + nw + pad, qy + nh + pad], radius=44, fill=(255, 255, 255))
    img.paste(qr_img, (qx, qy))

    # identity
    name = (user.display_name or user.email.split("@")[0]).strip()
    d.text((W // 2, qy + nh + pad + 46), name, font=font(True, 92), fill=white, anchor="ma")
    sub = "Blood type " + (user.blood_type or "—") + ("  ·  " + user.preferred_hospital if user.preferred_hospital else "")
    d.text((W // 2, qy + nh + pad + 180), sub, font=font(False, 40), fill=muted, anchor="ma")

    # allergies chip
    next_y = qy + nh + pad + 280
    if user.allergies:
        d.rounded_rectangle([W // 2 - 320, next_y, W // 2 + 320, next_y + 96], radius=48,
                            fill=(76, 5, 25), outline=(190, 18, 60), width=4)
        d.text((W // 2, next_y + 48), "⚠  " + user.allergies, font=font(True, 40), fill=rose, anchor="lm")
        next_y += 140

    # meds + conditions chips row
    chip_y = next_y + 20
    meds = " · ".join(list(data["medications"])[:2])
    dxs = " · ".join(list(data["conditions"])[:2])
    chips = ([f"Medications: {meds}"] if meds else []) + ([f"Conditions: {dxs}"] if dxs else [])
    for i, chip in enumerate(chips):
        y = chip_y + i * 66
        d.text((W // 2, y), chip, font=font(False, 36), fill=white, anchor="ma")

    # emergency contact footer — lifted above the home-indicator zone
    contact = " ".join(filter(None, [user.emergency_contact_name, user.emergency_contact_phone]))
    d.text((W // 2, H - 330), "Emergency contact: " + (contact or "—"), font=font(False, 34), fill=muted, anchor="ma")
    d.text((W // 2, H - 245), "Visit Ready · synthetic demo · QR expires in 24 h", font=font(False, 28), fill=muted, anchor="ma")

    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


_config_wall_base: str = ""


def _qr_image(url: str, box: int = 18):
    import qrcode

    qr = qrcode.QRCode(border=2, box_size=box)
    qr.add_data(url)
    qr.make(fit=True)
    return qr.make_image(fill_color="black", back_color="white").convert("RGB")


def _wallpaper_base_default(user: User, token: str) -> str:
    base = getattr(config, "PUBLIC_BASE_URL", "") or ""
    if base:
        return base.rstrip("/") + f"/e/{token}"
    return f"http://127.0.0.1:8000/e/{token}"


@router.get("/emergency/wallpaper.png")
async def emergency_wallpaper(request: Request, size: str = "iphone", db: Session = Depends(get_db)):
    """Generated lock-screen wallpaper at phone resolution (clock zone kept clear)."""
    uid = security.require_user(request)
    user = db.get(User, uid)
    if not user:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    if size not in ("iphone", "android"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "size must be iphone or android")
    data = _card_data(db, user)
    png = _wallpaper_png(user, data, size)
    return Response(content=png, media_type="image/png",
                    headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


def _public_url(request: Request, token: str) -> str:
    base = config.PUBLIC_BASE_URL or str(request.base_url)
    return base.rstrip("/") + f"/e/{token}"


def _tpl(request: Request, name: str, **ctx):
    ctx.setdefault("csrf_token", security.make_csrf_token(request.cookies.get(config.COOKIE_NAME) or ""))
    return request.app.state.templates.TemplateResponse(request, name, ctx)


@router.get("/emergency", response_class=HTMLResponse)
async def emergency_page(request: Request, db: Session = Depends(get_db), edit: bool = False):
    uid = security.require_user(request)
    user = db.get(User, uid)
    if not user:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    token = security.make_emergency_token(uid)
    data = _card_data(db, user)
    link_url = _public_url(request, token)
    subject = quote("Emergency card")
    body = quote(f"Open this read-only emergency card within 24 hours.\n\n{link_url}", safe="")
    return _tpl(request, "emergency.html", user=user, data=data, edit=edit,
                link_url=link_url, email_url=f"mailto:?subject={subject}&body={body}",
                local_link=urlsplit(link_url).hostname in {"localhost", "127.0.0.1", "::1"},
                current="emergency")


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


def _qr_only_png(user: User, size: str = "square") -> bytes:
    """Just the QR (+ tiny label) on white — for showing/printing without touching the wallpaper.

    square: 1200x1200 · tall: 1080x1920 (phone-screen ratio, lock-screen-adjacent without replacing it).
    """
    from PIL import Image, ImageDraw, ImageFont

    W, H = (1200, 1200) if size == "square" else (1080, 1920)
    token = security.make_emergency_token(user.id)
    url = _wallpaper_base_default(user, token)

    # ~82% of the width as QR
    qr_w = int(W * 0.82)
    qr = __import__("qrcode").QRCode(border=2, box_size=10)
    qr.add_data(url)
    qr.make(fit=True)
    qr_img = qr.make_image(fill_color="black", back_color="white").convert("RGB")
    scale = qr_w / qr_img.size[0]
    qr_img = qr_img.resize((qr_w, int(qr_img.size[1] * scale)), Image.LANCZOS)

    img = Image.new("RGB", (W, H), (255, 255, 255))
    d = ImageDraw.Draw(img)
    qx, qy = (W - qr_w) // 2, int(H * 0.10)
    img.paste(qr_img, (qx, qy))

    try:
        f = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial Bold.ttf", int(W * 0.045))
        f2 = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial.ttf", int(W * 0.028))
    except Exception:
        f = f2 = ImageFont.load_default()
    d.text((W // 2, qy + qr_img.size[1] + int(H * 0.045)), "EMERGENCY CARD — SCAN ME",
           font=f, fill=(15, 23, 42), anchor="ma")
    name = user.display_name or user.email.split("@")[0]
    d.text((W // 2, qy + qr_img.size[1] + int(H * 0.11)),
           f"{name} · Blood {user.blood_type or '—'}" + (f" · {user.allergies or ''}" if user.allergies else ""),
           font=f2, fill=(100, 116, 139), anchor="ma")
    d.text((W // 2, H - int(H * 0.06)),
           "Visit Ready · synthetic demo · expires 24 h", font=f2, fill=(148, 163, 184), anchor="ma")

    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


@router.get("/emergency/qr-only.png")
async def emergency_qr_only(request: Request, size: str = "square", db: Session = Depends(get_db)):
    """QR-only image (square or phone-tall) — show, print, or save without replacing wallpaper."""
    uid = security.require_user(request)
    user = db.get(User, uid)
    if not user:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    if size not in ("square", "tall"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "size must be square or tall")
    png = _qr_only_png(user, size)
    return Response(content=png, media_type="image/png",
                    headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.get("/emergency/qr", response_class=HTMLResponse)
async def emergency_qr_view(request: Request, db: Session = Depends(get_db)):
    """QR-only fullscreen view — the whole screen is just the code."""
    uid = security.require_user(request)
    user = db.get(User, uid)
    if not user:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return _tpl(request, "emergency_qr.html")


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
