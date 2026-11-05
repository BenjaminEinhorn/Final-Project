"""Auth routes: signup, login, logout. HTML forms + cookie sessions."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session
from slowapi import Limiter
from starlette import status

from .. import security
from ..db import User, get_db

router = APIRouter()


def get_ip_key(request: Request) -> str:
    return security.client_ip(request)


@router.post("/signup")
@security.limiter.limit("10/minute")
async def signup(
    request: Request,
    response: Response,
    email: str = Form(...),
    password: str = Form(...),
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
):
    if not security.verify_csrf(request, csrf_token):
        return RedirectResponse("/signup?error=csrf", status_code=status.HTTP_303_SEE_OTHER)
    email = security.normalize_email(email)
    if not security.EMAIL_RE.match(email):
        return RedirectResponse("/signup?error=email", status_code=status.HTTP_303_SEE_OTHER)
    ok, msg = security.validate_password(password)
    if not ok:
        return RedirectResponse(f"/signup?error={msg}", status_code=status.HTTP_303_SEE_OTHER)
    if db.query(User).filter(User.email == email).first():
        return RedirectResponse("/signup?error=taken", status_code=status.HTTP_303_SEE_OTHER)
    user = User(email=email, password_hash=security.hash_password(password))
    db.add(user)
    db.commit()
    security.audit(db, user.id, "signup")
    resp = RedirectResponse("/dashboard", status_code=status.HTTP_303_SEE_OTHER)
    security.set_session_cookie(resp, user.id)
    return resp


@router.post("/login")
@security.limiter.limit("10/minute")
async def login(
    request: Request,
    response: Response,
    email: str = Form(...),
    password: str = Form(...),
    csrf_token: str = Form(""),
    db: Session = Depends(get_db),
):
    if not security.verify_csrf(request, csrf_token):
        return RedirectResponse("/login?error=csrf", status_code=status.HTTP_303_SEE_OTHER)
    user = db.query(User).filter(User.email == security.normalize_email(email)).first()
    if not user or not security.verify_password(password, user.password_hash):
        return RedirectResponse("/login?error=bad", status_code=status.HTTP_303_SEE_OTHER)
    security.audit(db, user.id, "login")
    resp = RedirectResponse("/dashboard", status_code=status.HTTP_303_SEE_OTHER)
    security.set_session_cookie(resp, user.id)
    return resp


@router.post("/logout")
async def logout(request: Request, csrf_token: str = Form("")):
    if not security.verify_csrf(request, csrf_token):
        return RedirectResponse("/dashboard", status_code=status.HTTP_303_SEE_OTHER)
    resp = RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
    security.clear_session_cookie(resp)
    return resp
