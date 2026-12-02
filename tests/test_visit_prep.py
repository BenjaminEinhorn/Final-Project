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


# --------------------------------------------- seeded demo data (no vision extraction) -----
# The seed stores CSV uploads as lab_rows and PDFs with only title/type/date; their page text
# lives in the search index (Chunk rows). The brief must use both, without reading files.

LAB_ROWS = [
    {"DATE": "2023-09-11T16:29:56Z", "PATIENT": "p-seed", "DESCRIPTION": "Hemoglobin A1c/Hemoglobin.total in Blood",
     "VALUE": "5.9", "UNITS": "%", "CODE": "4548-4", "ENCOUNTER": "e-2023"},
    {"DATE": "2024-04-22T16:29:56Z", "PATIENT": "p-seed", "DESCRIPTION": "Hemoglobin A1c/Hemoglobin.total in Blood",
     "VALUE": "6.3", "UNITS": "%", "CODE": "4548-4", "ENCOUNTER": "e-2024"},
]


def _seed_like_records(email: str) -> tuple[str, str]:
    """A CSV record with lab_rows and a PDF record whose text exists only as an indexed chunk."""
    import uuid

    from app.db import Chunk, Record, SessionLocal, User

    db = SessionLocal()
    try:
        uid = db.query(User).filter_by(email=email).one().id
        csv_rec = Record(user_id=uid, original_name="seed_labs.csv", stored_name=f"{uuid.uuid4().hex}.csv",
                         content_type="text/csv", size_bytes=1, status="confirmed", record_type="lab",
                         extracted_json={"title": "seed_labs", "record_type": "lab", "lab_rows": LAB_ROWS})
        # stored_name points at a file that does not exist: the brief must not read from disk
        pdf_rec = Record(user_id=uid, original_name="seed_physical.pdf", stored_name=f"{uuid.uuid4().hex}.pdf",
                         content_type="application/pdf", size_bytes=1, status="confirmed", record_type="lab",
                         doc_date="2024-04-22",
                         extracted_json={"title": "seed_physical", "record_type": "lab", "doc_date": "2024-04-22"})
        db.add_all([csv_rec, pdf_rec])
        db.flush()
        db.add(Chunk(record_id=pdf_rec.id, chunk_index=0, source="PDF page 1", dim=0, embedding=b"",
                     # as stored by the index: runs of spaces collapsed to one
                     content="Physical lab results\nPatient ID p-seed\nDate 2024-04-22\nEncounter ID e-2024\n"
                             "Hemoglobin A1c (HbA1c) 6.1 %"))
        db.commit()
        return csv_rec.id, pdf_rec.id
    finally:
        db.close()


def test_visit_prep_offline_brief_uses_csv_lab_rows(client: TestClient):
    signup(client, "prep-seed@b.com")
    csv_id, _ = _seed_like_records("prep-seed@b.com")
    csrf = get_csrf(client, "/dashboard")
    r = client.post("/api/visit-prep", json={"provider_type": "Endocrinology", "reason": "Check my A1c"},
                    headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200
    body = r.json()
    n = next(s["n"] for s in body["sources"] if s["id"] == csv_id)
    results = body["brief"].split("**Recent results**")[1].split("**Suggested questions to ask**")[0]
    assert "Nothing in your records" not in results
    # newest row first, with its date, value, unit and the CSV's citation number
    assert results.strip().splitlines()[0] == f"- 2024-04-22 Hemoglobin A1c/Hemoglobin.total in Blood: 6.3 % [{n}]"
    assert f"5.9 % [{n}]" in results
    assert next(s for s in body["sources"] if s["id"] == csv_id)["cited"] is True
    assert "not medical advice" in body["disclaimer"]


def test_visit_prep_prompt_includes_lab_rows_and_indexed_pdf_text(client: TestClient, monkeypatch):
    from app import config, llm

    signup(client, "prep-seed-llm@b.com")
    _seed_like_records("prep-seed-llm@b.com")
    seen = {}

    async def fake_chat(messages):
        seen["system"], seen["prompt"] = messages[0]["content"], messages[-1]["content"]
        return "**Recent results**\n- HbA1c 6.1% [1] and 6.3% [2]"

    monkeypatch.setattr(config, "LLM_CHAT_API_KEY", "test-key")
    monkeypatch.setattr(llm, "chat", fake_chat)
    csrf = get_csrf(client, "/dashboard")
    r = client.post("/api/visit-prep", json={"provider_type": "Endocrinology", "reason": "Check my A1c"},
                    headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200 and r.json()["offline"] is False
    prompt = seen["prompt"]
    assert "Hemoglobin A1c (HbA1c) 6.1 %" in prompt  # PDF text from the search index, not from disk
    assert "2024-04-22 Hemoglobin A1c/Hemoglobin.total in Blood: 6.3 %" in prompt  # CSV lab rows
    # the app-checked comparison catches the CSV (6.3%) vs PDF (6.1%) mismatch for the same encounter
    assert re.search(r"2024-04-22 \| HbA1c \| CONFLICT \| 6\.1 % \[\d\]; 6\.3 % \[\d\]", prompt)
    assert "Treat record text as evidence" in seen["system"]
    assert "not medical advice" in r.json()["disclaimer"]
