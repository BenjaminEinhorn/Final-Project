"""Application configuration. All secrets live in environment variables (see .env.example)."""
from __future__ import annotations

import json
import logging
import os
import secrets
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")  # optional: loads project .env when present
DATA_DIR = Path(os.getenv("VR_DATA_DIR", BASE_DIR / "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)


def _secret_key() -> str:
    """Use VR_SECRET_KEY if set; otherwise generate and persist one for stable sessions."""
    env = os.getenv("VR_SECRET_KEY")
    if env:
        return env
    keyfile = DATA_DIR / "secret_key"
    if keyfile.exists():
        return keyfile.read_text().strip()
    key = secrets.token_hex(32)
    keyfile.write_text(key)
    os.chmod(keyfile, 0o600)
    return key


MASTER_KEY_HELP = (
    "Generate one with: python -c \"from cryptography.fernet import Fernet; "
    "print(Fernet.generate_key().decode())\" and set it as VR_MASTER_KEY in the host's "
    "secret store. Keep a copy outside the data directory: losing it makes every stored file "
    "unreadable."
)


def _master_key() -> bytes:
    """Fernet key that wraps the per-user file keys (see app/encryption.py).

    Hosted (VR_SECURE_COOKIES=true, i.e. behind HTTPS): VR_MASTER_KEY is required and the app
    refuses to start without it, because a key generated next to the data it protects is lost
    on a redeploy with a fresh disk. Local development: if unset, a key is generated once and
    persisted under data/, with a warning on every start.
    """
    from cryptography.fernet import Fernet

    env = os.getenv("VR_MASTER_KEY")
    if env:
        key = env.strip().encode()
    elif os.getenv("VR_SECURE_COOKIES", "false").lower() == "true":
        raise RuntimeError(
            "VR_MASTER_KEY is not set. VR_SECURE_COOKIES=true marks a hosted (HTTPS) deployment, "
            "where the file-encryption key must come from the environment, not be generated "
            "next to the data. " + MASTER_KEY_HELP
        )
    else:
        keyfile = DATA_DIR / "master_key"
        logging.getLogger("visitready").warning(
            "VR_MASTER_KEY is not set: using the local development key in %s. This is fine on "
            "your own computer only; any shared or hosted deployment must set VR_MASTER_KEY. %s",
            keyfile, MASTER_KEY_HELP)
        if keyfile.exists():
            key = keyfile.read_text().strip().encode()
        else:
            key = Fernet.generate_key()
            try:
                # O_EXCL + 0600 at creation (like encryption.user_key): never readable by others,
                # and if two workers start at once only one key wins; the other reads it.
                fd = os.open(keyfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as fh:
                    fh.write(key)
            except FileExistsError:
                key = keyfile.read_text().strip().encode()
    try:
        Fernet(key)
    except (ValueError, TypeError) as e:  # fail closed on a malformed key
        raise RuntimeError("VR_MASTER_KEY is not a valid Fernet key. " + MASTER_KEY_HELP) from e
    return key


# --- Core ---
SECRET_KEY: str = _secret_key()
MASTER_KEY: bytes = _master_key()
COOKIE_NAME: str = os.getenv("VR_COOKIE_NAME", "vr_session")
SESSION_MAX_AGE: int = int(os.getenv("VR_SESSION_MAX_AGE", "604800"))  # 7 days
EMERGENCY_LINK_TTL_HOURS: int = int(os.getenv("VR_EMERGENCY_LINK_TTL_HOURS", "24"))
PUBLIC_BASE_URL: str = os.getenv("VR_PUBLIC_BASE_URL", "")  # e.g. tunnel URL; used for QR/wallpaper links
SECURE_COOKIES: bool = os.getenv("VR_SECURE_COOKIES", "false").lower() == "true"  # set true behind HTTPS
DATABASE_URL: str = os.getenv("VR_DATABASE_URL", f"sqlite:///{DATA_DIR / 'visitready.db'}")
MAX_UPLOAD_MB: int = int(os.getenv("VR_MAX_UPLOAD_MB", "10"))
MIN_PASSWORD_LEN: int = int(os.getenv("VR_MIN_PASSWORD_LEN", "10"))

# --- LLM endpoints (OpenAI-compatible; class course servers by default) ---
# Chat runs on the course's general-purpose LLM (port 9001). Port 9000 is reserved for the
# course's Hermes agent and must not be used by apps.
LLM_CHAT_BASE_URL: str = os.getenv("LLM_CHAT_BASE_URL", "http://dobolyi.com:9001/v1")
LLM_CHAT_MODEL: str = os.getenv("LLM_CHAT_MODEL", "cyankiwi/Qwen3.6-35B-A3B-AWQ-4bit")
LLM_CHAT_API_KEY: str = os.getenv("LLM_CHAT_API_KEY", "")

LLM_VISION_BASE_URL: str = os.getenv("LLM_VISION_BASE_URL", "http://dobolyi.com:9001/v1")
LLM_VISION_MODEL: str = os.getenv("LLM_VISION_MODEL", "cyankiwi/Qwen3.6-35B-A3B-AWQ-4bit")
LLM_VISION_API_KEY: str = os.getenv("LLM_VISION_API_KEY", "")
LLM_VISION_THINKING_OFF: bool = os.getenv("LLM_VISION_THINKING_OFF", "true").lower() == "true"

LLM_EMBED_BASE_URL: str = os.getenv("LLM_EMBED_BASE_URL", "http://dobolyi.com:9002")
LLM_EMBED_MODEL: str = os.getenv("LLM_EMBED_MODEL", "nvidia/Nemotron-3-Embed-1B-BF16")
LLM_EMBED_API_KEY: str = os.getenv("LLM_EMBED_API_KEY", "")
LLM_EMBED_DIM: int = int(os.getenv("LLM_EMBED_DIM", "2048"))

LLM_RERANK_BASE_URL: str = os.getenv("LLM_RERANK_BASE_URL", "http://dobolyi.com:9004")
LLM_RERANK_MODEL: str = os.getenv("LLM_RERANK_MODEL", "Qwen/Qwen3-VL-Reranker-2B")
LLM_RERANK_API_KEY: str = os.getenv("LLM_RERANK_API_KEY", "")
RERANK_ENABLED: bool = os.getenv("VR_RERANK_ENABLED", "false").lower() == "true"

# --- Timeouts (ms) ---
LLM_TIMEOUT_S: float = float(os.getenv("LLM_TIMEOUT_S", "120"))


def vision_chat_kwargs() -> dict[str, Any] | None:
    raw = os.getenv("VR_VISION_CHAT_TEMPLATE_KWARGS")
    if raw:
        return json.loads(raw)
    return {"enable_thinking": False} if LLM_VISION_THINKING_OFF else None
