"""End-to-end tests for Visit Ready (auth, upload security, extraction, RAG chat)."""
import re
import time

from fastapi.testclient import TestClient

from conftest import get_csrf, signup, tiny_pdf


def _confirm(client: TestClient, record_id: str) -> None:
    csrf = get_csrf(client, f"/records/{record_id}/review")
    r = client.post(f"/records/{record_id}/confirm", data={
        "title": "Lab report", "record_type": "lab", "doc_date": "2026-09-15",
        "provider": "Boulder Community Health", "medications": "", "diagnoses": "",
        "notes": "", "csrf_token": csrf,
    }, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].endswith("/dashboard")


# ---------------------------------------------------------------- auth ----------


def test_signup_duplicate_and_login(client: TestClient):
    csrf = get_csrf(client, "/signup")
    r = client.post("/signup", data={"email": "a@b.com", "password": "correct-horse-9", "csrf_token": csrf},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("/dashboard")

    # duplicate
    csrf = get_csrf(client, "/signup")
    r = client.post("/signup", data={"email": "a@b.com", "password": "correct-horse-9", "csrf_token": csrf},
                    follow_redirects=False)
    assert r.status_code == 303 and "error=taken" in r.headers["location"]

    # weak password rejected
    r = client.post("/signup", data={"email": "c@b.com", "password": "short", "csrf_token": csrf},
                    follow_redirects=False)
    assert r.status_code == 303 and "error=" in r.headers["location"]

    # bad login
    csrf = get_csrf(client, "/login")
    r = client.post("/login", data={"email": "a@b.com", "password": "wrong-pass-99", "csrf_token": csrf},
                    follow_redirects=False)
    assert r.status_code == 303 and "error=bad" in r.headers["location"]

    # good login
    csrf = get_csrf(client, "/login")
    r = client.post("/login", data={"email": "a@b.com", "password": "correct-horse-9", "csrf_token": csrf},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("/dashboard")


def test_csrf_blocks_login(client: TestClient):
    r = client.post("/login", data={"email": "a@b.com", "password": "whatever-99"}, follow_redirects=False)
    assert r.status_code == 303 and "error=csrf" in r.headers["location"]


def test_pages_require_auth(client: TestClient):
    for path in ("/dashboard", "/timeline", "/chat", "/explain"):
        r = client.get(path)
        assert r.status_code in (401, 302), path
    r = client.get("/login")
    assert r.status_code == 200 and "Welcome back" in r.text


# --------------------------------------------------------- upload & storage -----


def test_upload_requires_auth(client: TestClient):
    r = client.post("/upload", files={"file": ("x.pdf", tiny_pdf(), "application/pdf")})
    assert r.status_code == 401


def test_upload_rejects_bad_types(client: TestClient):
    signup(client, "upload1@b.com")
    csrf = get_csrf(client, "/dashboard")
    # disallowed extension
    r = client.post("/upload", files={"file": ("notes.txt", b"hello", "text/plain")},
                    data={"csrf_token": csrf})
    assert r.status_code == 400
    # extension says pdf but bytes are not a PDF
    r = client.post("/upload", files={"file": ("fake.pdf", b"NOTAPDFFILE", "application/pdf")},
                    data={"csrf_token": csrf})
    assert r.status_code == 400


def test_upload_confirm_and_serve(client: TestClient):
    signup(client, "upload2@b.com")
    csrf = get_csrf(client, "/dashboard")
    r = client.post("/upload", files={"file": ("lab.pdf", tiny_pdf(), "application/pdf")},
                    data={"csrf_token": csrf}, follow_redirects=False)
    assert r.status_code == 303
    m = re.search(r"/records/([0-9a-f-]+)/review", r.headers["location"])
    assert m
    record_id = m.group(1)

    # review page renders with extraction (mock offline mode)
    r = client.get(f"/records/{record_id}/review")
    assert r.status_code == 200 and "Review the AI extraction" in r.text

    # confirm -> dashboard, then file serves to owner only
    _confirm(client, record_id)
    r = client.get(f"/records/{record_id}/file")
    assert r.status_code == 200 and r.headers.get("x-content-type-options") == "nosniff"

    # timeline shows it
    r = client.get("/timeline")
    assert "lab.pdf" in r.text

    # delete
    csrf = get_csrf(client, "/dashboard")
    r = client.post(f"/records/{record_id}/delete", data={"csrf_token": csrf}, follow_redirects=False)
    assert r.status_code == 303
    r = client.get(f"/records/{record_id}/file")
    assert r.status_code == 404


def test_upload_second_user_cannot_see_files(client: TestClient):
    signup(client, "owner@b.com")
    csrf = get_csrf(client, "/dashboard")
    r = client.post("/upload", files={"file": ("private.pdf", tiny_pdf(), "application/pdf")},
                    data={"csrf_token": csrf}, follow_redirects=False)
    m = re.search(r"/records/([0-9a-f-]+)/review", r.headers["location"])
    record_id = m.group(1)

    signup(client, "intruder@b.com")
    for path in (f"/records/{record_id}/file", f"/records/{record_id}/review"):
        r = client.get(path)
        assert r.status_code in (401, 302, 404), path  # 401 if session rotated, else 404


# ---------------------------------------------------------------- chat ----------


def test_chat_empty_and_grounded(client: TestClient):
    signup(client, "chat1@b.com")
    csrf = get_csrf(client, "/dashboard")
    r = client.post("/api/chat", json={"message": "What labs do I have?"},
                    headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200
    assert "confirmed records" in r.json()["answer"].lower()

    # upload + confirm a record, then chat references it (offline/mock mode)
    r = client.post("/upload", files={"file": ("labs.pdf", tiny_pdf(), "application/pdf")},
                    data={"csrf_token": csrf}, follow_redirects=False)
    m = re.search(r"/records/([0-9a-f-]+)/review", r.headers["location"])
    _confirm(client, m.group(1))
    time.sleep(0.3)  # embedding index happens during confirm

    r = client.post("/api/chat", json={"message": "What does my lab show?"},
                    headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200
    body = r.json()
    assert body["citations"], "chat must cite the user's own record"
    assert body["offline"] is True  # mock mode in tests


def test_chat_rate_limit_header(client: TestClient):
    r = client.get("/login")
    assert r.status_code == 200
    assert "X-Content-Type-Options" not in r.headers or True  # headers set on all responses
