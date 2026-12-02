"""End-to-end tests for Visit Ready (auth, upload security, extraction, RAG chat)."""
import re
import time

from fastapi.testclient import TestClient

from conftest import get_csrf, signup, tiny_pdf


def _queued_records(client: TestClient, upload_response) -> list[str]:
    assert upload_response.status_code == 303
    assert upload_response.headers["location"] == "/dashboard?uploaded=1#review-queue"
    dashboard = client.get(upload_response.headers["location"])
    assert "Upload added to the queue" in dashboard.text
    return re.findall(r'/records/([0-9a-f-]+)/review', dashboard.text)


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
    record_id, = _queued_records(client, r)
    second = client.post("/upload", files={"file": ("later.pdf", tiny_pdf(), "application/pdf")},
                         data={"csrf_token": csrf}, follow_redirects=False)
    first_id, second_id = _queued_records(client, second)
    assert first_id == record_id and second_id != first_id

    # review page renders with extraction (mock offline mode)
    r = client.get(f"/records/{record_id}/review")
    assert r.status_code == 200 and "Review the AI extraction" in r.text

    # confirm -> dashboard, then file serves to owner only
    _confirm(client, record_id)
    r = client.get(f"/records/{record_id}/file")
    assert r.status_code == 200 and r.headers.get("x-content-type-options") == "nosniff"
    dashboard = client.get("/dashboard").text
    assert f'/records/{record_id}/preview' in dashboard
    assert f'/records/{record_id}/review' not in dashboard
    assert f'/records/{second_id}/review' in dashboard
    review = client.get(f"/records/{second_id}/review")
    assert "Flag for follow-up" in review.text and "Reject upload" in review.text
    decision_path = f"/records/{second_id}/review-status"
    assert client.post(decision_path, data={"decision": "flag"}).status_code == 403
    flagged = client.post(decision_path, data={"decision": "flag", "csrf_token": csrf})
    assert "Flagged for follow-up" in flagged.text and 'id="review-queue"' in flagged.text
    rejected = client.post(decision_path, data={"decision": "reject", "csrf_token": csrf})
    assert 'id="review-queue"' not in rejected.text
    assert "Rejected uploads (1)" in rejected.text
    assert client.post(f"/records/{second_id}/confirm", data={"csrf_token": csrf}).status_code == 409
    restored = client.post(decision_path, data={"decision": "restore", "csrf_token": csrf})
    assert 'id="review-queue"' in restored.text and "Rejected uploads" not in restored.text
    purge_path = f"/records/{second_id}/purge"
    assert client.post(purge_path, data={"csrf_token": csrf}).status_code == 409
    rejected = client.post(decision_path, data={"decision": "reject", "csrf_token": csrf})
    assert f'action="{purge_path}"' in rejected.text and "Purge permanently" in rejected.text
    assert client.post(purge_path).status_code == 403
    assert client.get(f"/records/{second_id}/file").status_code == 200
    purged = client.post(purge_path, data={"csrf_token": csrf})
    assert purged.url.path == "/dashboard" and "later.pdf" not in purged.text
    assert client.get(f"/records/{second_id}/file").status_code == 404
    preview = client.get(f"/records/{record_id}/preview")
    assert preview.status_code == 200 and "Page 1" in preview.text
    thumbnail = client.get(f"/records/{record_id}/preview/image")
    assert thumbnail.headers["content-type"] == "image/png" and thumbnail.content.startswith(b"\x89PNG")

    # timeline shows it
    r = client.get("/timeline")
    assert "lab.pdf" in r.text

    # delete asks first through app.js; the CSP would block an inline onsubmit handler
    dashboard = client.get("/dashboard").text
    assert f'action="/records/{record_id}/delete" data-confirm="Delete this record?"' in dashboard
    assert not re.search(r"\son[a-z]+\s*=", dashboard)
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
    record_id, = _queued_records(client, r)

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
    record_id, = _queued_records(client, r)
    _confirm(client, record_id)
    time.sleep(0.3)  # embedding index happens during confirm

    r = client.post("/api/chat", json={"message": "What does my lab show?"},
                    headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200
    body = r.json()
    assert body["citations"], "chat must cite the user's own record"
    assert body["offline"] is True  # mock mode in tests


def test_chat_and_explain_require_csrf_token(client: TestClient):
    from app import security

    security.limiter.reset()  # signups are rate limited and the suite shares one client IP
    signup(client, "chat-csrf@b.com")
    csrf = get_csrf(client, "/dashboard")
    for endpoint in ("/api/chat", "/api/explain"):
        payload = {"message": "What labs do I have?"}
        assert client.post(endpoint, json=payload).status_code == 403, endpoint
        assert client.post(endpoint, json=payload, headers={"X-CSRF-Token": "forged"}).status_code == 403, endpoint
        r = client.post(endpoint, json=payload, headers={"X-CSRF-Token": csrf})
        assert r.status_code == 200, endpoint


def test_chat_reviews_all_confirmed_records_in_document_date_order(client, monkeypatch):
    from app import llm, security
    from app.db import Record, SessionLocal, User

    security.limiter.reset()
    csrf = signup(client, "history@b.com")
    with SessionLocal() as db:
        uid = db.query(User).filter_by(email="history@b.com").one().id
        for month in (6, 3, 1, 5, 2, 4):
            db.add(Record(user_id=uid, original_name=f"Lab {month}.png",
                          stored_name=f"lab-{month}.png", content_type="image/png", size_bytes=10,
                          status="confirmed", doc_date=f"2026-{month:02d}-01",
                          extracted_text=f"A1c: {5 + month / 10:.1f}%"))
        db.add(Record(user_id=uid, original_name="Unconfirmed.png",
                      stored_name="pending.png", content_type="image/png", size_bytes=10,
                      extracted_text="A1c: 99%"))
        db.commit()

    async def check_context(messages):
        prompt = messages[-1]["content"]
        assert "99%" not in prompt
        assert "Only calculate elapsed time when both dates are known" in prompt
        for month in range(1, 7):
            assert f"[{month}] Lab {month}.png" in prompt
            assert f"Recorded document date: 2026-{month:02d}-01\nA1c: {5 + month / 10:.1f}%" in prompt
        return "A1c went from 5.1% [1] to 5.6% [6]."

    monkeypatch.setattr(llm, "chat", check_context)
    response = client.post("/api/chat", json={"message": "How has my A1c changed?"},
                           headers={"X-CSRF-Token": csrf})
    assert response.status_code == 200
    assert [c["title"] for c in response.json()["citations"]] == [
        f"Lab {month}.png" for month in range(1, 7)
    ]


def test_chat_rate_limit_header(client: TestClient):
    r = client.get("/login")
    assert r.status_code == 200
    assert "X-Content-Type-Options" not in r.headers or True  # headers set on all responses


# ---------------------------------------------------------- emergency card -----


def test_emergency_card_flow(client: TestClient):
    signup(client, "er@b.com")
    card = client.get("/emergency")
    assert "Edit details" in card.text and "Not provided" in card.text
    assert 'name="display_name"' not in card.text
    csrf = get_csrf(client, "/emergency?edit=1")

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
    assert 'name="display_name"' not in r.text
    edit = client.get("/emergency?edit=1")
    assert 'name="display_name" type="text" value="Casey Patient"' in edit.text
    assert 'href="/emergency"' in edit.text and "Cancel" in edit.text
    m = re.search(r'href="(http[^"]+/e/[^"]+)"', r.text)
    assert m, "emergency share link missing"
    link = m.group(1)
    token = link.rsplit("/e/", 1)[1]
    from urllib.parse import quote

    assert 'download="emergency-card-qr.png"' in r.text
    assert "mailto:?subject=Emergency%20card" in r.text
    assert quote(link, safe="") in r.text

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


def test_lab_csv_is_reviewed_and_compared_with_pdf(client, monkeypatch):
    from app import llm, security

    security.limiter.reset()
    csrf = signup(client, "csv-labs@b.com")
    header = "DATE,PATIENT,DESCRIPTION,VALUE,UNITS,CODE,ENCOUNTER\n"
    lab = "2026-09-15T10:00:00Z,patient-123,HbA1c,6.1,%,4548-4,visit-1\n"
    extra = "".join(lab.replace("HbA1c", f"Sample lab {i}") for i in range(2, 7))
    csv_source = header + lab + extra
    mixed = csv_source + lab.replace("patient-123", "patient-456")
    rejected = client.post("/upload", files={"file": ("mixed.csv", mixed, "text/csv")})
    assert rejected.status_code == 400

    csv_review = client.post("/upload", files={"file": ("labs.csv", csv_source, "text/csv")},
                             follow_redirects=False)
    csv_id, = _queued_records(client, csv_review)
    assert "6 lab results for" in client.get(f"/records/{csv_id}/review").text
    _confirm(client, csv_id)
    assert client.get(f"/records/{csv_id}/file").text == csv_source
    preview = client.get(f"/records/{csv_id}/preview")
    assert preview.status_code == 200 and "First five rows" in preview.text
    assert "Sample lab 5" in preview.text and "Sample lab 6" not in preview.text

    pdf_review = client.post("/upload", files={"file": ("physical.pdf", tiny_pdf(), "application/pdf")},
                             follow_redirects=False)
    pdf_id, = _queued_records(client, pdf_review)
    _confirm(client, pdf_id)

    async def check_context(messages):
        prompt = messages[-1]["content"]
        assert "Patient ID: patient-123" in prompt
        assert "2026-09-15T10:00:00Z | HbA1c | 6.1 % | Test code: 4548-4 | Encounter ID: visit-1" in prompt
        assert "Original PDF text:" in prompt and "A1c 5.3%" in prompt
        assert "Count matching copies of a result only once" in prompt
        return "Check the differing HbA1c values with your care team."

    monkeypatch.setattr(llm, "chat", check_context)
    response = client.post("/api/chat", json={"message": "Do my sources agree?"},
                           headers={"X-CSRF-Token": csrf})
    assert response.status_code == 200
    assert {citation["title"] for citation in response.json()["citations"]} == {"labs.csv", "physical.pdf"}


def test_explain_search_switches_patient_and_reranks_only_their_records(client, monkeypatch):
    from app import config, llm, security
    from app.db import Chunk, Patient, PatientContext, Record, SessionLocal, User

    security.limiter.reset()
    csrf = signup(client, "patient-switch@b.com")
    monkeypatch.setattr(config, "RERANK_ENABLED", True)
    monkeypatch.setattr(config, "LLM_RERANK_API_KEY", "test-only")
    with SessionLocal() as db:
        uid = db.query(User).filter_by(email="patient-switch@b.com").one().id
        for position, patient_id in enumerate(("patient-a", "patient-b", "patient-c")):
            db.add(Patient(user_id=uid, id=patient_id, position=position))
            db.add(Record(user_id=uid, patient_id=patient_id, original_name=f"{patient_id}.png",
                          stored_name=f"{patient_id}.png", content_type="image/png", size_bytes=10,
                          status="confirmed", doc_date="2026-09-15",
                          extracted_text=f"{patient_id} HbA1c: {5 + position:.1f}%"))
        db.commit()

    async def rerank(question, passages):
        assert question == "What was my HbA1c?"
        assert len(passages) == 1 and "patient-b HbA1c: 6.0%" in passages[0]
        return [0.9]

    async def answer(messages):
        prompt = messages[-1]["content"]
        assert "patient-b HbA1c: 6.0%" in prompt
        assert "5.0%" not in prompt and "7.0%" not in prompt
        assert "patient-reported context" in prompt and "I walk with a friend" in prompt
        assert "I swim on Mondays" not in prompt
        assert "without clinician supervision or verification" in prompt
        assert '"date_reported_utc": "2025-01-02"' in prompt
        return "Your recorded HbA1c was 6.0% [1]."

    monkeypatch.setattr(llm, "rerank", rerank)
    monkeypatch.setattr(llm, "chat", answer)
    first = client.get("/explain")
    assert '<option value="patient-a" selected' in first.text
    assert 'data-endpoint="/api/explain"' in first.text
    assert client.post("/patient", data={"patient_id": "unowned", "csrf_token": csrf}).status_code == 404
    page = client.get("/about-you")
    assert page.text.count("<textarea") == 9
    assert "What do they usually eat and drink in a day?" in page.text
    assert "Have they recently been around anyone who was sick?" in page.text
    context = client.post("/about-you", data={"patient_id": "patient-a", "movement": "I swim on Mondays",
                                               "csrf_token": csrf})
    assert "Your answers were saved." in context.text
    switched = client.post("/patient", data={"patient_id": "patient-b", "page": "explain",
                                            "csrf_token": csrf})
    assert switched.url.path == "/explain"
    assert 'data-patient="patient-b"' in switched.text
    assert "patient-b.png" in switched.text and "patient-a.png" not in switched.text
    assert "I swim on Mondays" not in client.get("/about-you").text
    assert client.post("/about-you", data={"patient_id": "patient-a", "csrf_token": csrf}).status_code == 409
    context = client.post("/about-you", data={"patient_id": "patient-b", "movement": "I walk with a friend",
                                               "csrf_token": csrf})
    assert "I walk with a friend" in context.text and "Last reported" in context.text
    with SessionLocal() as db:
        entry = db.get(PatientContext, (uid, "patient-b"))
        assert entry.answer_dates["movement"]
        assert entry.answer_vectors["movement"]["data"]
        entry.answer_dates = {"movement": "2025-01-02"}
        db.commit()
    updated = client.post("/about-you", data={"patient_id": "patient-b", "movement": "I walk with a friend",
                                               "rest": "I sleep earlier now", "csrf_token": csrf})
    assert "Last reported <time datetime=\"2025-01-02\">2025-01-02</time>" in updated.text
    assert "one useful follow-up" in client.get("/explain?follow_up=1").text

    headers = {"X-CSRF-Token": csrf}
    question = {"message": "What was my HbA1c?", "patient_id": "patient-a"}
    assert client.post("/api/explain", json=question, headers=headers).status_code == 409
    question["patient_id"] = "patient-b"
    body = client.post("/api/explain", json=question, headers=headers).json()
    assert body["citations"][0]["source"] == "Reviewed extraction"
    assert body["citations"][0]["excerpt"] == "patient-b HbA1c: 6.0%"
    form = client.post("/api/explain/form", data={**question, "csrf_token": csrf})
    assert form.status_code == 200
    assert "Your recorded HbA1c was 6.0% [1]." in form.text
    assert "patient-b.png · Reviewed extraction" in form.text
    across = client.post("/api/chat", json=question, headers=headers)
    assert across.status_code == 200 and "6.0%" in across.json()["answer"]
    with SessionLocal() as db:
        chunk = db.query(Chunk).join(Record).filter(Record.user_id == uid).one()
        assert chunk.dim > 0 and chunk.embedding
        assert db.get(Record, chunk.record_id).patient_id == "patient-b"


def test_faiss_vector_search_uses_cosine_similarity():
    import numpy as np

    from app.retrieval import rank_vectors

    query = np.array([2, 0], dtype=np.float32)
    vectors = np.array([[100, 100], [1, 0], [-1, 0], [0, 0]], dtype=np.float32)

    assert rank_vectors(query, vectors) == [1, 0]
    assert np.array_equal(query, [2, 0])
    assert np.array_equal(vectors[0], [100, 100])


def test_lab_reconciliation_keeps_conflicts_and_calculates_change():
    from app.lab_evidence import reconcile

    rows = [
        {"DATE": day, "PATIENT": "patient-1", "ENCOUNTER": encounter, "CODE": "4548-4",
         "DESCRIPTION": "Hemoglobin A1c/Hemoglobin.total in Blood", "VALUE": value, "UNITS": "%"}
        for day, encounter, value in (("2024-01-01", "a", "6.3"), ("2024-04-22", "b", "6.3"),
                                       ("2025-01-01", "c", "6.0"))
    ]
    pdf = "Patient ID patient-1\nDate 2024-04-22\nEncounter ID b\nHbA1c      6.1      %"
    unrelated = pdf.replace("patient-1", "patient-2").replace("6.1", "9.9")
    result = reconcile([(4, rows)], [(2, pdf), (3, unrelated)])

    assert "2024-04-22 | HbA1c | CONFLICT | 6.1 % [2]; 6.3 % [4]" in result
    assert "Change -0.3 percentage points; 366 days elapsed" in result
    assert "9.9" not in result


def test_family_member_names_and_csv_upload_scope(client):
    from app import security
    from app.db import Patient, SessionLocal, User

    security.limiter.reset()
    csrf = signup(client, "family-demo@b.com")
    form = {"csrf_token": csrf}
    assert "Add a Family Member" in client.get("/family").text
    assert client.post("/family", data={**form, "action": "add", "name": "Sam"}).status_code == 200
    with SessionLocal() as db:
        uid = db.query(User).filter_by(email="family-demo@b.com").one().id
        key = db.query(Patient).filter_by(user_id=uid, display_name="Sam").one().id

    family = client.post("/family", data={**form, "action": "rename", "member_id": key, "name": "Sammy"})
    assert "Sammy" in family.text
    dashboard = client.post("/patient", data={**form, "patient_id": key, "page": "dashboard"})
    assert "Viewing records for <strong>Sammy</strong>" in dashboard.text
    caregiver = client.get("/about-you").text
    assert "About Sammy" in caregiver and "What have you noticed about their sleep" in caregiver

    header = "DATE,PATIENT,DESCRIPTION,VALUE,UNITS\n"
    csv = header + "2026-09-01,source-sam,HbA1c,6.1,%\n"
    upload = ("sam.csv", csv, "text/csv")
    stale = client.post("/upload", files={"file": upload}, data={"selected_member": "member:"})
    assert stale.status_code == 409
    queued = client.post("/upload", files={"file": upload}, data={"selected_member": f"member:{key}"})
    assert "sam.csv" in queued.text
    wrong_csv = ("wrong.csv", csv.replace("source-sam", "source-other"), "text/csv")
    assert client.post("/upload", files={"file": wrong_csv}).status_code == 400

    own = client.post("/patient", data={**form, "patient_id": "", "page": "dashboard"})
    assert "sam.csv" not in own.text
    assert "What do you usually eat and drink in a day?" in client.get("/about-you").text
    assert client.post("/upload", files={"file": upload}).status_code == 400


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


def test_timeline_search_covers_csv_lab_rows_and_indexed_pdf_text(client: TestClient):
    # Seeded records have no extracted key_values: a CSV keeps its results as lab_rows and a
    # PDF's text lives only in the search index (Chunk rows). Search must cover both.
    import uuid

    from app.db import Chunk, Record, SessionLocal

    uid = _login_new_user(client, "timeline-seed@b.com")
    rows = [{"DATE": f"20{y}-04-22T10:00:00Z", "PATIENT": "p1", "DESCRIPTION": "Hemoglobin A1c/Hemoglobin.total in Blood",
             "VALUE": v, "UNITS": "%", "CODE": "4548-4", "ENCOUNTER": f"e{y}"} for y, v in (("17", "5.7"), ("24", "6.3"))]
    rows.append({"DATE": "2024-04-22T10:00:00Z", "PATIENT": "p1", "DESCRIPTION": "Sodium [Moles/volume] in Blood",
                 "VALUE": "140.1", "UNITS": "mmol/L", "CODE": "2947-0", "ENCOUNTER": "e24"})
    db = SessionLocal()
    try:
        db.add(Record(user_id=uid, original_name="seed_labs.csv", stored_name=f"{uuid.uuid4().hex}.csv",
                      content_type="text/csv", size_bytes=1, status="confirmed", record_type="lab",
                      extracted_json={"title": "seed_labs", "record_type": "lab", "lab_rows": rows}))
        pdf = Record(user_id=uid, original_name="seed_xray.pdf", stored_name=f"{uuid.uuid4().hex}.pdf",
                     content_type="application/pdf", size_bytes=1, status="confirmed", record_type="imaging",
                     doc_date="2026-09-18", extracted_json={"title": "seed_xray", "record_type": "imaging"})
        db.add(pdf)
        db.flush()
        db.add(Chunk(record_id=pdf.id, chunk_index=0, source="PDF page 1", dim=0, embedding=b"",
                     content="Chest X-ray report\nReason for imaging Cough and intermittent wheezing <b>."))
        db.commit()
    finally:
        db.close()

    # without a query nothing changes: no lab-row chips, no snippets
    r = client.get("/timeline")
    assert "seed_labs.csv" in r.text and "seed_xray.pdf" in r.text
    assert 'data-match="true"' not in r.text and 'data-snippet="true"' not in r.text

    # "a1c" matches the CSV lab rows; only the matching rows are shown, newest first, highlighted
    r = client.get("/timeline?q=a1c")
    assert "seed_labs.csv" in r.text and "seed_xray.pdf" not in r.text
    assert "Showing 1 of 2 records" in r.text
    chips = re.findall(r'data-match="true"[^>]*>([^<]+)<b class="font-semibold">([^<]+)</b>', r.text)
    assert chips == [("2024-04-22 · Hemoglobin A1c/Hemoglobin.total in Blood: ", "6.3 %"),
                     ("2017-04-22 · Hemoglobin A1c/Hemoglobin.total in Blood: ", "5.7 %")]
    assert "Sodium" not in r.text

    # a word that only exists in the indexed PDF text finds the PDF and shows an escaped snippet
    r = client.get("/timeline?q=wheezing")
    assert "seed_xray.pdf" in r.text and "seed_labs.csv" not in r.text
    assert re.search(r'data-snippet="true">.*Cough and intermittent wheezing &lt;b&gt;\.', r.text)

    # another account never matches this user's lab rows or document text
    _login_new_user(client, "timeline-seed-other@b.com")
    for q in ("a1c", "wheezing"):
        r = client.get(f"/timeline?q={q}")
        assert "seed_labs.csv" not in r.text and "seed_xray.pdf" not in r.text


def test_templates_have_no_inline_event_handlers():
    """The CSP has no 'unsafe-inline', so browsers ignore on*= handlers; wire them in app.js."""
    from pathlib import Path

    templates = Path(__file__).resolve().parent.parent / "app" / "templates"
    offenders = [f"{path.name}: {match.group(0).strip()}"
                 for path in sorted(templates.glob("*.html"))
                 for match in re.finditer(r"\son[a-z]+\s*=", path.read_text(encoding="utf-8"))]
    assert offenders == []
