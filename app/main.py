"""Visit Ready — FastAPI application entrypoint.

Privacy & security posture (details in SECURITY.md):
- synthetic data only; explicit not-medical-advice messaging
- per-user isolated storage with server-generated filenames
- Argon2id passwords, signed HttpOnly sessions, CSRF tokens, rate-limited auth
- security headers (CSP, nosniff, DENY framing, no-referrer)
- request logs contain user/record UUIDs only — never emails, filenames, or content
"""
from __future__ import annotations

import hashlib
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from slowapi.errors import RateLimitExceeded

from . import config, security
from .db import SessionLocal, init_db
from .routes import auth as auth_routes
from .routes import chat as chat_routes
from .routes import emergency as emergency_routes
from .routes import pages as page_routes
from .routes import records as record_routes
from .routes import visit_prep as visit_prep_routes

LOG = logging.getLogger("visitready")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title="Visit Ready", lifespan=lifespan, docs_url="/docs-json", redoc_url=None)

limiter = security.limiter
app.state.limiter = limiter


def _rate_limit_handler(request: Request, exc: Exception):  # noqa: ARG001
    return JSONResponse({"detail": "Too many requests. Slow down."}, status_code=429)


app.add_exception_handler(RateLimitExceeded, _rate_limit_handler)

templates = Jinja2Templates(directory=str(config.BASE_DIR / "app" / "templates"))
templates.env.globals["app_js_version"] = hashlib.sha256(
    (config.BASE_DIR / "app" / "static" / "app.js").read_bytes()
).hexdigest()[:12]
app.state.templates = templates
app.mount("/static", StaticFiles(directory=str(config.BASE_DIR / "app" / "static")), name="static")

app.include_router(page_routes.router)
app.include_router(auth_routes.router)
app.include_router(record_routes.router)
app.include_router(chat_routes.router)
app.include_router(emergency_routes.router)
app.include_router(visit_prep_routes.router)


# ---------------------------------------------------------------- middleware ---


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "script-src 'self' https://cdn.tailwindcss.com; "
        "style-src 'self' 'unsafe-inline' https://cdn.tailwindcss.com; "
        "img-src 'self' data: blob:; "
        "font-src 'self' data:; "
        "base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
    )
    return response


@app.middleware("http")
async def request_log(request: Request, call_next):
    # Log only opaque identifiers — never emails, filenames, or bodies.
    uid = security.current_user_or_none(request) or "-"
    LOG.info("req path=%s uid=%s", request.url.path, uid[:8])
    return await call_next(request)


# ---------------------------------------------------------------- handlers -----


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    if exc.status_code == 401 and "text/html" in request.headers.get("accept", ""):
        return RedirectResponse("/login", status_code=302)
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
