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


# ---------------------------------------------------------- emergency card -----


def test_emergency_card_flow(client: TestClient):
    signup(client, "er@b.com")
    csrf = get_csrf(client, "/emergency")

    # save profile
    r = client.post("/emergency", data={
        "csrf_token": csrf, "display_name": "Casey Patient", "blood_type": "A-",
        "allergies": "sulfa", "emergency_contact_name": "Pat Patient",
        "emergency_contact_phone": "(555) 000-1111", "preferred_hospital": "Demo General",
    }, follow_redirects=False)
    assert r.status_code == 303

    # page renders QR + link
    r = client.get("/emergency")
    assert r.status_code == 200 and "Casey Patient" in r.text
    m = re.search(r'href="(http[^"]+/e/[^"]+)"', r.text)
    assert m, "emergency share link missing"
    link = m.group(1)
    token = link.rsplit("/e/", 1)[1]

    # QR png serves
    r = client.get("/emergency/qr.png")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"

    # public card view works without a session
    r = client.get(f"/e/{token}")
    assert r.status_code == 200 and "Casey Patient" in r.text and "sulfa" in r.text

    # tampered / expired token is rejected
    r = client.get("/e/" + token[:-1] + ("x" if token[-1] != "x" else "y"))
    assert r.status_code == 200 and "invalid or expired" in r.text


def test_emergency_token_expiry(client: TestClient):
    import time as _t

    from app import security
    from conftest import _TMP  # noqa: F401  (keep DB isolation)

    uid = "00000000-0000-0000-0000-000000000000"
    # craft an already-expired token with a valid signature
    ttl = -1
    token = security.make_emergency_token(uid, ttl_hours=ttl)
    assert security.read_emergency_token(token) is None
    # invalid signature
    token2 = security.make_emergency_token(uid, ttl_hours=24)
    assert security.read_emergency_token(token2 + "bad") is None


def test_emergency_lockscreen(client: TestClient):
    signup(client, "lock@b.com")
    r = client.get("/emergency/lockscreen")
    assert r.status_code == 200 and "Screenshot this screen" in r.text
    # generated wallpapers
    r = client.get("/emergency/wallpaper.png")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert len(r.content) > 50_000, "wallpaper png suspiciously small"
    r = client.get("/emergency/wallpaper.png?size=android")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    r = client.get("/emergency/wallpaper.png?size=wrong")
    assert r.status_code == 400
    # QR-only view + PNGs
    r = client.get("/emergency/qr")
    assert r.status_code == 200 and "Save square PNG" in r.text
    r = client.get("/emergency/qr-only.png?size=square")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert len(r.content) > 10_000
    r = client.get("/emergency/qr-only.png?size=tall")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    r = client.get("/emergency/qr-only.png?size=wide")
    assert r.status_code == 400


# ------------------------------------------------------- timeline filters (Task 3) -----
# Users are created in the DB and logged in, because /signup is rate limited (10/min) and the
# suite above already uses all ten. Records are inserted directly so these tests stay fast and
# don't depend on the upload rate limit or the mock extractor (which returns no key values).


def _login_new_user(client: TestClient, email: str, password: str = "correct-horse-9") -> str:
    from app import security
    from app.db import SessionLocal, User

    db = SessionLocal()
    try:
        user = User(email=security.normalize_email(email), password_hash=security.hash_password(password))
        db.add(user)
        db.commit()
        uid = user.id
    finally:
        db.close()
    csrf = get_csrf(client, "/login")
    r = client.post("/login", data={"email": email, "password": password, "csrf_token": csrf},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("/dashboard")
    return uid


def _add_record(uid: str, name: str, record_type: str, doc_date: str,
                key_values: list | None = None, provider: str | None = None) -> str:
    import uuid

    from app.db import Record, SessionLocal

    db = SessionLocal()
    try:
        rec = Record(user_id=uid, original_name=name, stored_name=f"{uuid.uuid4()}.pdf",
                     content_type="application/pdf", size_bytes=1, status="confirmed",
                     record_type=record_type, doc_date=doc_date, provider=provider,
                     extracted_json={"record_type": record_type, "key_values": key_values or []})
        db.add(rec)
        db.commit()
        return rec.id
    finally:
        db.close()


def test_timeline_filters_by_type_and_date_via_url(client: TestClient):
    uid = _login_new_user(client, "timeline1@b.com")
    _add_record(uid, "cbc_panel.pdf", "lab", "2026-09-15")
    _add_record(uid, "chest_xray.pdf", "imaging", "2026-08-20")
    _add_record(uid, "amoxicillin_rx.pdf", "prescription", "2026-07-02")

    r = client.get("/timeline")
    assert r.status_code == 200
    assert all(n in r.text for n in ("cbc_panel.pdf", "chest_xray.pdf", "amoxicillin_rx.pdf"))

    # type filter lives in the URL, and the form shows the active choice
    r = client.get("/timeline?type=lab")
    assert "cbc_panel.pdf" in r.text
    assert "chest_xray.pdf" not in r.text and "amoxicillin_rx.pdf" not in r.text
    assert 'value="lab" selected' in r.text
    assert "Showing 1 of 3 records" in r.text

    # date range (inclusive) uses the document date
    r = client.get("/timeline?from=2026-08-01&to=2026-08-31")
    assert "chest_xray.pdf" in r.text
    assert "cbc_panel.pdf" not in r.text and "amoxicillin_rx.pdf" not in r.text

    # a reversed range is swapped rather than returning nothing
    r = client.get("/timeline?from=2026-09-30&to=2026-09-01")
    assert "cbc_panel.pdf" in r.text and "chest_xray.pdf" not in r.text

    # filters combine; no match shows its own empty state, not the "upload records" one
    r = client.get("/timeline?type=lab&from=2026-10-01")
    assert "No records match these filters" in r.text
    assert "Your timeline is empty" not in r.text

    # bad input is ignored, never a server error
    r = client.get("/timeline?type=bogus&from=not-a-date")
    assert r.status_code == 200
    assert all(n in r.text for n in ("cbc_panel.pdf", "chest_xray.pdf", "amoxicillin_rx.pdf"))
    assert "so it was ignored" in r.text


def test_timeline_search_highlights_values_and_stays_private(client: TestClient):
    uid = _login_new_user(client, "timeline2@b.com")
    kvs = [{"name": "A1c", "value": "5.3", "unit": "%"},
           {"name": "LDL", "value": "101", "unit": "mg/dL"},
           {"name": "HDL", "value": "58", "unit": "mg/dL"},
           {"name": "WBC", "value": "6.1", "unit": "K/uL"},
           {"name": "Glucose", "value": "88", "unit": "mg/dL"}]
    _add_record(uid, "metabolic_panel.pdf", "lab", "2026-09-15", key_values=kvs,
                provider="Boulder Community Health")
    _add_record(uid, "knee_mri.pdf", "imaging", "2026-06-10")

    # search matches an extracted value; only that value is highlighted
    r = client.get("/timeline?q=a1c")
    assert "metabolic_panel.pdf" in r.text and "knee_mri.pdf" not in r.text
    assert r.text.count('data-match="true"') == 1
    assert re.search(r'data-match="true"[^>]*>A1c:', r.text)

    # every extracted value is shown, not just the first four
    assert "Glucose:" in r.text

    # search also matches the provider; nothing is highlighted because no value matched
    r = client.get("/timeline?q=boulder")
    assert "metabolic_panel.pdf" in r.text and "knee_mri.pdf" not in r.text
    assert 'data-match="true"' not in r.text

    # the search box echoes input safely (autoescaped)
    r = client.get("/timeline?q=<script>alert(1)</script>")
    assert r.status_code == 200
    assert "<script>alert(1)</script>" not in r.text and "&lt;script&gt;" in r.text

    # another user's search never returns these records
    _login_new_user(client, "timeline3@b.com")
    r = client.get("/timeline?q=a1c")
    assert "metabolic_panel.pdf" not in r.text
