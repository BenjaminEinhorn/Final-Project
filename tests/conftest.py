"""Test fixture: hermetic temp data dir + offline (mock) LLM mode.

Env vars are set BEFORE any app import so config picks them up.
"""
import os
import tempfile

_TMP = tempfile.mkdtemp(prefix="vr_test_")
os.environ["VR_DATA_DIR"] = _TMP
os.environ["VR_DATABASE_URL"] = f"sqlite:///{_TMP}/test.db"
os.environ["VR_SECRET_KEY"] = "test-secret-key-not-for-prod"
os.environ["VR_SECURE_COOKIES"] = "false"
os.environ["VR_MIN_PASSWORD_LEN"] = "10"
for _k in ("LLM_CHAT_API_KEY", "LLM_VISION_API_KEY", "LLM_EMBED_API_KEY", "LLM_RERANK_API_KEY", "LLM_OCR_API_KEY"):
    os.environ.setdefault(_k, "")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def get_csrf(client: TestClient, path: str = "/dashboard") -> str:
    r = client.get(path if path != "/dashboard" else path, follow_redirects=False)
    if path == "/dashboard" and r.status_code in (302, 307):
        r = client.get("/login", follow_redirects=False)
    html = r.text
    import re

    m = re.search(r'name="csrf-token" content="([^"]+)"', html)
    assert m, f"no csrf token on {path} (status {r.status_code})"
    return m.group(1)


def signup(client: TestClient, email: str, password: str = "correct-horse-9") -> str:
    csrf = get_csrf(client, "/signup")
    r = client.post("/signup", data={"email": email, "password": password, "csrf_token": csrf},
                    follow_redirects=False)
    assert r.status_code == 303, r.text[:200]
    assert r.headers["location"].endswith("/dashboard"), r.headers["location"]
    return get_csrf(client, "/dashboard")


def tiny_pdf() -> bytes:
    import fitz

    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((55, 100), "SYNTHETIC LAB: WBC 6.1, A1c 5.3%", fontsize=10)
    out = doc.tobytes()
    doc.close()
    return out
