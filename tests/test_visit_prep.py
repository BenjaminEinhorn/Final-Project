"""Visit-prep brief: input validation, auth, citations back to the user's records, disclaimer."""
import re

import pytest
from fastapi.testclient import TestClient

from app import security
from conftest import get_csrf, signup, tiny_pdf


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    # The whole suite shares one test-client "IP"; earlier tests use up most of the
    # 10/min signup + upload budget, so start these tests with a clean limiter.
    security.limiter.reset()
    yield


def _upload_and_confirm(client: TestClient, csrf: str, name: str, **fields) -> str:
    r = client.post("/upload", files={"file": (name, tiny_pdf(), "application/pdf")},
                    data={"csrf_token": csrf}, follow_redirects=False)
    # Uploads now land in the dashboard review queue; each helper call confirms right away,
    # so the queue holds only this upload.
    assert r.status_code == 303 and r.headers["location"] == "/dashboard?uploaded=1#review-queue"
    queued = re.findall(r"/records/([0-9a-f-]+)/review", client.get(r.headers["location"]).text)
    assert len(set(queued)) == 1
    record_id = queued[0]
    review_csrf = get_csrf(client, f"/records/{record_id}/review")
    data = {"title": name, "record_type": "lab", "doc_date": "2026-09-15",
            "provider": "Boulder Community Health", "medications": "", "diagnoses": "",
            "notes": "", "csrf_token": review_csrf}
    data.update(fields)
    r = client.post(f"/records/{record_id}/confirm", data=data, follow_redirects=False)
    assert r.status_code == 303
    return record_id


def test_visit_prep_validation_and_auth(client: TestClient):
    # not signed in -> rejected
    r = client.post("/api/visit-prep", json={"provider_type": "Primary care", "reason": "checkup"})
    assert r.status_code == 401

    signup(client, "prep1@b.com")
    csrf = get_csrf(client, "/visit-prep")
    headers = {"X-CSRF-Token": csrf}

    # page renders; with no records it points the user to upload first
    r = client.get("/visit-prep")
    assert r.status_code == 200 and "Prepare for a visit" in r.text
    assert "at least one confirmed record" in r.text

    # missing CSRF -> forbidden
    r = client.post("/api/visit-prep", json={"provider_type": "Primary care", "reason": "checkup"})
    assert r.status_code == 403
    # provider type must come from the list; reason required and length-capped
    r = client.post("/api/visit-prep", json={"provider_type": "Wizard", "reason": "checkup"}, headers=headers)
    assert r.status_code == 400
    r = client.post("/api/visit-prep", json={"provider_type": "Primary care", "reason": "   "}, headers=headers)
    assert r.status_code == 400
    r = client.post("/api/visit-prep", json={"provider_type": "Primary care", "reason": "x" * 301}, headers=headers)
    assert r.status_code == 400

    # valid request but no confirmed records -> friendly message, no sources, disclaimer still present
    r = client.post("/api/visit-prep", json={"provider_type": "Primary care", "reason": "checkup"}, headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body["sources"] == [] and "confirmed records" in body["brief"]
    assert "not medical advice" in body["disclaimer"]

    # entry points exist on dashboard and timeline
    assert 'href="/visit-prep"' in client.get("/dashboard").text


def test_visit_prep_brief_cites_own_records(client: TestClient):
    # another user's record must never appear in my brief
    signup(client, "prep-other@b.com")
    other_id = _upload_and_confirm(client, get_csrf(client, "/dashboard"), "other-person.pdf")

    signup(client, "prep2@b.com")
    csrf = get_csrf(client, "/dashboard")
    lab_id = _upload_and_confirm(client, csrf, "cholesterol-panel.pdf",
                                 diagnoses="High LDL cholesterol")
    rx_id = _upload_and_confirm(client, csrf, "statin-rx.pdf", record_type="prescription",
                                doc_date="2026-10-01", medications="Atorvastatin 10 mg")

    r = client.post("/api/visit-prep",
                    json={"provider_type": "Cardiology", "reason": "Follow-up on cholesterol"},
                    headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200
    body = r.json()
    brief, sources = body["brief"], body["sources"]

    # all four sections are present
    for heading in ("Relevant history", "Current medications", "Recent results", "Suggested questions"):
        assert heading in brief, heading

    # the brief cites records by number, and every number maps to one of MY records
    ids = {s["id"] for s in sources}
    assert ids == {lab_id, rx_id} and other_id not in ids
    by_id = {s["id"]: s for s in sources}
    assert "Atorvastatin 10 mg [{}]".format(by_id[rx_id]["n"]) in brief
    assert "High LDL cholesterol [{}]".format(by_id[lab_id]["n"]) in brief
    assert all(s["cited"] for s in sources)
    # newest document first
    assert by_id[rx_id]["n"] == 1

    # disclaimer always present
    assert "not medical advice" in body["disclaimer"]
    assert body["offline"] is True  # mock mode in tests

    # timeline links to the brief
    assert 'href="/visit-prep"' in client.get("/timeline").text


def test_visit_prep_uses_only_selected_family_member(client: TestClient):
    # One account, two family members: the brief must only use the selected member's records.
    import uuid

    from app.db import Patient, Record, SessionLocal, User

    signup(client, "prep-family@b.com")
    db = SessionLocal()
    try:
        uid = db.query(User).filter_by(email="prep-family@b.com").one().id
        db.add_all([Patient(user_id=uid, id="member-a", position=0, display_name="Alex"),
                    Patient(user_id=uid, id="member-b", position=1, display_name="Blair")])
        for member, name in (("member-a", "alex-lipids.pdf"), ("member-b", "blair-thyroid.pdf")):
            db.add(Record(user_id=uid, patient_id=member, original_name=name,
                          stored_name=f"{uuid.uuid4().hex}.pdf", content_type="application/pdf",
                          size_bytes=1, status="confirmed", record_type="lab", doc_date="2026-09-15",
                          extracted_json={"record_type": "lab", "title": name}))
        db.commit()
    finally:
        db.close()

    csrf = get_csrf(client, "/dashboard")
    r = client.post("/patient", data={"patient_id": "member-b", "csrf_token": csrf, "page": "dashboard"},
                    follow_redirects=False)
    assert r.status_code == 303
    r = client.post("/api/visit-prep", json={"provider_type": "Primary care", "reason": "checkup"},
                    headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200
    names = {s["title"] for s in r.json()["sources"]}
    assert names == {"blair-thyroid.pdf"}
