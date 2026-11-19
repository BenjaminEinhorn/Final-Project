"""Per-user file storage with strict validation.

Security properties (see SECURITY.md):
- Files live under data/users/<user_uuid>/; paths are derived from validated UUIDs only —
  traversal is impossible because ids are server-generated tokens, never user input.
- Stored filenames are server-generated "<uuid>.<ext>". The original name is kept only in
  the database (rendered with Jinja autoescaping) and never used on disk.
- Upload validation: 10 MB cap, extension allowlist, magic-byte sniffing (PDF/JPEG/PNG),
  and the file bytes are re-read with a cap so declared-vs-actual mismatches can't exhaust
  disk (read up to cap+1 and reject larger).
- Files are served only through the authenticated owner route, with nosniff headers.
- Files are encrypted at rest with a per-user key wrapped by a master key
  (app/encryption.py). Validation runs on the plaintext *before* encryption; callers read
  plaintext back only through read_file().
"""
from __future__ import annotations

import re
import uuid
from pathlib import Path

from cryptography.fernet import InvalidToken
from fastapi import HTTPException, UploadFile, status

from . import config, encryption

ALLOWED_EXT = {"pdf": "application/pdf", "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png"}
MAGIC: dict[str, tuple[str, bytes]] = {
    "pdf": ("application/pdf", b"%PDF"),
    "jpg": ("image/jpeg", b"\xff\xd8\xff"),
    "jpeg": ("image/jpeg", b"\xff\xd8\xff"),
    "png": ("image/png", b"\x89PNG\r\n\x1a\n"),
}

SAFE_NAME_RE = re.compile(r"^[a-z0-9_.-]+$", re.IGNORECASE)


def _ext_of(original_name: str) -> str:
    ext = original_name.rsplit(".", 1)[-1].lower() if "." in original_name else ""
    if ext not in ALLOWED_EXT:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file type. Allowed: {', '.join(sorted(ALLOWED_EXT))}.",
        )
    return ext


def sniff(raw: bytes, ext: str) -> None:
    magic = MAGIC.get(ext)
    if magic and not raw.startswith(magic[1]):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="File content does not match its extension."
        )


def user_dir(uid: str) -> Path:
    # uid must be a server-generated UUID; anything else fails closed.
    try:
        uuid.UUID(uid)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid user")
    path = (config.DATA_DIR / "users" / uid).resolve()
    base = (config.DATA_DIR / "users").resolve()
    if base not in path.parents:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid user path")
    path.mkdir(parents=True, exist_ok=True)
    return path


def store_upload(uid: str, upload: UploadFile) -> tuple[str, str, str, int]:
    """Persist an uploaded file. Returns (stored_name, ext, content_type, size_bytes)."""
    original = upload.filename or ""
    ext = _ext_of(original)
    cap = config.MAX_UPLOAD_MB * 1024 * 1024
    raw = upload.file.read(cap + 1)
    if len(raw) > cap:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                            detail=f"File exceeds {config.MAX_UPLOAD_MB} MB limit.")
    sniff(raw, ext)
    stored = f"{uuid.uuid4().hex}.{ext}"
    dst = user_dir(uid) / stored
    # Verify the final path stays inside the user dir (defense in depth).
    dst = dst.resolve()
    if user_dir(uid) != dst.parent:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid path")
    dst.write_bytes(encryption.encrypt(dst.parent, raw))
    return stored, ext, ALLOWED_EXT[ext], len(raw)


def write_file(uid: str, stored_name: str, raw: bytes) -> None:
    """Encrypt and persist server-generated content (used by the seed script)."""
    if not SAFE_NAME_RE.match(stored_name) or stored_name == encryption.KEY_FILE:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid path")
    u = user_dir(uid)
    (u / stored_name).write_bytes(encryption.encrypt(u, raw))


def read_file(uid: str, record_stored_name: str) -> bytes:
    """Decrypted bytes of a stored file (legacy plaintext files pass through)."""
    p = resolve_file(uid, record_stored_name)
    try:
        return encryption.decrypt(p.parent, p.read_bytes())
    except (InvalidToken, encryption.KeyUnavailable):
        # Tampered ciphertext or a master key that doesn't match: fail closed, never
        # hand back partial or garbled bytes.
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="Stored file failed its integrity check.")


def resolve_file(uid: str, record_stored_name: str) -> Path:
    u = user_dir(uid)
    p = (u / record_stored_name).resolve()
    if (p.parent != u or not p.is_file() or not SAFE_NAME_RE.match(p.name)
            or p.name == encryption.KEY_FILE):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    return p


def delete_file(uid: str, record_stored_name: str) -> None:
    p = resolve_file(uid, record_stored_name)
    p.unlink(missing_ok=True)
