"""Per-user file storage with strict validation.

Security properties (see SECURITY.md):
- Files live under data/users/<user_uuid>/; paths are derived from validated UUIDs only —
  traversal is impossible because ids are server-generated tokens, never user input.
- Stored filenames are server-generated "<uuid>.<ext>". The original name is kept only in
  the database (rendered with Jinja autoescaping) and never used on disk.
- Upload validation: size cap, extension allowlist, file signatures, and a lab CSV schema,
  and the file bytes are re-read with a cap so declared-vs-actual mismatches can't exhaust
  disk (read up to cap+1 and reject larger).
- Files are served only through the authenticated owner route, with nosniff headers.
- Files are encrypted at rest with a per-user key wrapped by a master key
  (app/encryption.py). Validation runs on the plaintext *before* encryption; callers read
  plaintext back only through read_file().
"""
from __future__ import annotations

import csv
import io
import logging
import re
import uuid
from datetime import date, datetime
from pathlib import Path

from cryptography.fernet import InvalidToken
from fastapi import HTTPException, UploadFile, status

from . import config, encryption

LOG = logging.getLogger("visitready.storage")

ALLOWED_EXT = {"pdf": "application/pdf", "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
               "csv": "text/csv"}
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


def parse_lab_csv(raw: bytes) -> list[dict[str, str]]:
    required = ("DATE", "PATIENT", "DESCRIPTION", "VALUE", "UNITS")
    fields = (*required, "CODE", "ENCOUNTER")
    try:
        content = raw.decode("utf-8-sig")
        if "\x00" in content:
            raise ValueError
        reader = csv.DictReader(io.StringIO(content, newline=""), strict=True)
        reader.fieldnames = [field.strip().upper() for field in reader.fieldnames or []]
        if not set(required).issubset(reader.fieldnames) or len(set(reader.fieldnames)) != len(reader.fieldnames):
            raise ValueError
        rows = []
        for source in reader:
            if None in source or any(value is None for value in source.values()):
                raise ValueError
            row = {field: source.get(field, "").strip() for field in fields}
            if not all(row[field] for field in ("DATE", "PATIENT", "DESCRIPTION", "VALUE")):
                raise ValueError
            if len(row["DATE"]) == 10:
                date.fromisoformat(row["DATE"])
            else:
                datetime.fromisoformat(row["DATE"].replace("Z", "+00:00"))
            rows.append(row)
        if len({row["PATIENT"] for row in rows}) != 1:
            raise ValueError
        return sorted(rows, key=lambda row: row["DATE"])
    except (ValueError, csv.Error) as exc:
        raise HTTPException(400, "Use a UTF-8 lab CSV for one patient with DATE, PATIENT, "
                            "DESCRIPTION, VALUE, and UNITS columns and valid ISO dates.") from exc


def store_upload(uid: str, upload: UploadFile) -> tuple[str, str, str, int, list[dict[str, str]] | None]:
    """Validate and store an upload, including parsed rows for a lab CSV."""
    original = upload.filename or ""
    ext = _ext_of(original)
    cap = config.MAX_UPLOAD_MB * 1024 * 1024
    raw = upload.file.read(cap + 1)
    if len(raw) > cap:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                            detail=f"File exceeds {config.MAX_UPLOAD_MB} MB limit.")
    sniff(raw, ext)
    rows = parse_lab_csv(raw) if ext == "csv" else None
    stored = f"{uuid.uuid4().hex}.{ext}"
    dst = user_dir(uid) / stored
    # Verify the final path stays inside the user dir (defense in depth).
    dst = dst.resolve()
    if user_dir(uid) != dst.parent:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid path")
    dst.write_bytes(encryption.encrypt(dst.parent, raw))
    return stored, ext, ALLOWED_EXT[ext], len(raw), rows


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
    except (InvalidToken, encryption.KeyUnavailable) as exc:
        # Tampered ciphertext or a master key that doesn't match: fail closed, never
        # hand back partial or garbled bytes. Callers such as pdf_pages() turn this into an
        # empty result, so log it (no user id or file name) to keep the failure visible.
        if isinstance(exc, InvalidToken):  # a key problem is already logged by encryption
            LOG.warning("A stored file failed its integrity check (modified file or a different key).")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                            detail="Stored file failed its integrity check.")


def resolve_file(uid: str, record_stored_name: str) -> Path:
    u = user_dir(uid)
    p = (u / record_stored_name).resolve()
    if (p.parent != u or not p.is_file() or not SAFE_NAME_RE.match(p.name)
            or p.name == encryption.KEY_FILE):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    return p


def pdf_pages(uid: str, stored_name: str, *, include_empty: bool = False):
    import pymupdf

    try:
        # Decrypt in memory: opening the path would hand PyMuPDF ciphertext, and the
        # except below would turn that into an empty, silent result.
        raw = read_file(uid, stored_name)
        with pymupdf.open(stream=raw, filetype="pdf") as document:
            for number, page in enumerate(document, 1):
                text = page.get_text(sort=True).strip()
                if text or include_empty:
                    yield number, text
    except (HTTPException, OSError, RuntimeError, ValueError):
        return


def pdf_excerpt(uid: str, stored_name: str, limit: int = 4000) -> str:
    parts = []
    remaining = limit
    for _, text in pdf_pages(uid, stored_name):
        part = text[:remaining]
        parts.append(part)
        remaining -= len(part) + 1
        if remaining <= 0:
            break
    return "\n".join(parts)


def delete_file(uid: str, record_stored_name: str) -> None:
    p = resolve_file(uid, record_stored_name)
    p.unlink(missing_ok=True)
