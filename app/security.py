"""Authentication, sessions, CSRF, and rate limiting.

Design (documented in SECURITY.md):
- Passwords hashed with Argon2id.
- Session = signed cookie (itsdangerous) carrying only a user id + expiry. HttpOnly,
  SameSite=Lax; `Secure` flag is controlled by VR_SECURE_COOKIES (enable behind HTTPS).
- CSRF: per-session stateless token = HMAC(secret, session-bytes); submitted as a form
  hidden field or X-CSRF-Token header and verified on every state-changing POST.
- Login/signup are rate limited per IP (slowapi). IPs are used for throttling only and
  never persisted.
"""
from __future__ import annotations

import hmac
import re
import time

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import Depends, HTTPException, Request, status
from itsdangerous import BadSignature, URLSafeTimedSerializer

from . import config

ph = PasswordHasher()
serializer = URLSafeTimedSerializer(config.SECRET_KEY, salt="vr-session")

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# --- password hashing ---


def hash_password(password: str) -> str:
    return ph.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return ph.verify(password_hash, password)
    except (VerifyMismatchError, ValueError):
        return False


def validate_password(pw: str) -> tuple[bool, str]:
    if len(pw) < config.MIN_PASSWORD_LEN:
        return False, f"Password must be at least {config.MIN_PASSWORD_LEN} characters."
    if not any(c.isdigit() or not c.isalnum() for c in pw):
        return False, "Password must include at least one digit or symbol."
    return True, ""


def normalize_email(email: str) -> str:
    return email.strip().lower()


# --- sessions ---


def make_session(uid: str) -> str:
    return serializer.dumps({"uid": uid})


def read_session(token: str) -> str | None:
    try:
        data = serializer.loads(token, max_age=config.SESSION_MAX_AGE)
    except BadSignature:
        return None
    return data.get("uid")


def set_session_cookie(response, uid: str) -> None:
    response.set_cookie(
        config.COOKIE_NAME,
        make_session(uid),
        max_age=config.SESSION_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=config.SECURE_COOKIES,
        path="/",
    )


def clear_session_cookie(response) -> None:
    response.delete_cookie(config.COOKIE_NAME, path="/")


def require_user(request: Request) -> str:
    token = request.cookies.get(config.COOKIE_NAME)
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not signed in")
    uid = read_session(token)
    if not uid:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session expired")
    return uid


def current_user_or_none(request: Request) -> str | None:
    token = request.cookies.get(config.COOKIE_NAME)
    if not token:
        return None
    try:
        return read_session(token)
    except Exception:
        return None


# --- CSRF (stateless, bound to the session cookie value) ---


def make_csrf_token(session_token: str) -> str:
    # token is valid for the life of this exact session cookie value
    b = session_token.encode()
    mac = hmac.new(config.SECRET_KEY.encode(), b, "sha256").hexdigest()
    return f"{int(time.time())}.{mac[:32]}"


def verify_csrf(request: Request, posted_token: str | None) -> bool:
    # Session may be absent on the public signup/login pages — the token is then
    # derived from an empty session value, which is still unforgeable (HMAC secret).
    token = request.cookies.get(config.COOKIE_NAME) or ""
    if not posted_token:
        return False
    try:
        ts_s, mac = posted_token.split(".", 1)
        fresh = int(time.time()) - int(ts_s) < 60 * 60  # tokens rotate within the hour
        return fresh and hmac.compare_digest(mac, make_csrf_token(token).split(".", 1)[1])
    except Exception:
        return False


from fastapi import Request as _R  # noqa: E402  (rate limit keys below)

RATE_LIMITS = {
    "auth": "10/minute",   # login + signup
    "chat": "20/minute",   # LLM calls are expensive
    "upload": "10/minute",
}


def client_ip(request: Request) -> str:
    # Trust header only when the app runs behind our own proxy; otherwise remote addr.
    fwd = request.headers.get("x-forwarded-for")
    if fwd and config.SECURE_COOKIES:  # only trust XFF when deployed behind TLS proxy
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def make_emergency_token(uid: str, ttl_hours: int | None = None) -> str:
    """Signed, expiring emergency-card link token. Carries NO card data — only uid + expiry."""
    import time as _t

    ttl = ttl_hours or config.EMERGENCY_LINK_TTL_HOURS
    expiry = int(_t.time()) + ttl * 3600
    payload = f"{uid}.{expiry}"
    sig = hmac.new(config.SECRET_KEY.encode(), payload.encode(), "sha256").hexdigest()[:32]
    return f"{payload}.{sig}"


def read_emergency_token(token: str) -> str | None:
    """Return uid if the token signature is valid and not expired, else None."""
    import time as _t

    try:
        uid, expiry_s, sig = token.split(".")
        if int(expiry_s) < _t.time():
            return None
        payload = f"{uid}.{expiry_s}"
        expect = hmac.new(config.SECRET_KEY.encode(), payload.encode(), "sha256").hexdigest()[:32]
        if not hmac.compare_digest(sig, expect):
            return None
        return uid
    except Exception:
        return None


from slowapi import Limiter  # noqa: E402

limiter = Limiter(key_func=lambda request: client_ip(request))


def audit(db, uid: str, action: str, entity: str | None = None) -> None:
    from .db import AuditLog

    db.add(AuditLog(user_id=uid, action=action, entity=entity))
    db.commit()
