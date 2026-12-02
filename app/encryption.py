"""At-rest encryption for uploaded files (envelope encryption).

Design (see SECURITY.md, "File encryption at rest"):
- Master key (key-encryption key): a Fernet key read from ``VR_MASTER_KEY``. It never
  touches a user file directly; it only wraps the per-user data keys. For local
  development, if the variable is unset, a key is generated once and persisted to
  ``data/master_key`` (0600) — production must set ``VR_MASTER_KEY`` in the host's
  secret store so the key does not live next to the data it protects.
- Per-user data key: a random Fernet key per user, stored *wrapped* (encrypted with the
  master key) at ``data/users/<uid>/_dek.wrapped``. A leaked user directory is useless
  without the master key, and rotating the master key only means re-wrapping these small
  key files, not re-encrypting every document.
- File format on disk: ``b"VRENC1\\n"`` + Fernet token. Fernet = AES-128-CBC with an
  HMAC-SHA256 tag, so any tampering is detected on read instead of returning garbage.
- Back-compat: files written before this change have no header and are returned as-is
  until ``scripts/encrypt_existing_files.py`` migrates them.
"""
from __future__ import annotations

import logging
import os
import shutil
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from . import config

LOG = logging.getLogger("visitready.encryption")

HEADER = b"VRENC1\n"
KEY_FILE = "_dek.wrapped"


class KeyUnavailable(RuntimeError):
    """The per-user key could not be unwrapped (wrong or rotated master key)."""


@lru_cache(maxsize=1)
def master() -> Fernet:
    return Fernet(config.MASTER_KEY)


def is_encrypted(blob: bytes) -> bool:
    return blob.startswith(HEADER)


def wrap_key(dek: bytes, kek: Fernet | None = None) -> bytes:
    return (kek or master()).encrypt(dek)


def unwrap_key(wrapped: bytes, kek: Fernet | None = None) -> bytes:
    try:
        return (kek or master()).decrypt(wrapped)
    except InvalidToken as e:
        # No user id, path or file name in the log: only what an operator needs to act on.
        LOG.warning("A per-user file key could not be unwrapped with the current master key. "
                    "Check that VR_MASTER_KEY is the key these files were encrypted with.")
        raise KeyUnavailable("Per-user key cannot be unwrapped with the current master key") from e


def user_key(user_dir: Path, kek: Fernet | None = None) -> Fernet:
    """Return the user's data key, creating and wrapping a new one on first use."""
    path = user_dir / KEY_FILE
    if not path.exists():
        wrapped = wrap_key(Fernet.generate_key(), kek)
        try:
            # O_EXCL: if two uploads race on a brand-new user, only one key wins.
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(wrapped)
        except FileExistsError:
            pass
    return Fernet(unwrap_key(path.read_bytes(), kek))


def encrypt(user_dir: Path, raw: bytes) -> bytes:
    return HEADER + user_key(user_dir).encrypt(raw)


def decrypt(user_dir: Path, blob: bytes) -> bytes:
    """Plaintext of a stored file. Legacy (pre-encryption) files pass through unchanged.

    Raises ``InvalidToken`` if the ciphertext was modified or belongs to another key.
    """
    if not is_encrypted(blob):
        return blob
    return user_key(user_dir).decrypt(blob[len(HEADER):])


def migrate_plaintext_files(users_dir: Path, backup_dir: Path | None = None,
                            dry_run: bool = False) -> dict[str, int]:
    """Encrypt every legacy plaintext upload in place. Safe to run more than once.

    Each file is written to a temp file and atomically swapped in, so a crash mid-run
    never leaves a half-written document. Originals are copied to ``backup_dir`` first
    (when given); that backup is plaintext and should be deleted once verified.
    """
    stats = {"encrypted": 0, "already_encrypted": 0, "users": 0}
    if not users_dir.is_dir():
        return stats
    for udir in sorted(p for p in users_dir.iterdir() if p.is_dir()):
        stats["users"] += 1
        for f in sorted(udir.iterdir()):
            if not f.is_file() or f.name == KEY_FILE or f.name.endswith(".tmp"):
                continue
            blob = f.read_bytes()
            if is_encrypted(blob):
                stats["already_encrypted"] += 1
                continue
            stats["encrypted"] += 1
            if dry_run:
                continue
            if backup_dir is not None:
                dst = backup_dir / udir.name
                dst.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, dst / f.name)
            tmp = f.with_name(f.name + ".tmp")
            tmp.write_bytes(encrypt(udir, blob))
            os.replace(tmp, f)
    return stats


def default_backup_dir() -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return config.DATA_DIR / f"backup_plaintext_{stamp}"
