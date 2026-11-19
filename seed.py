"""Seed the app with clearly-marked SYNTHETIC patient records.

Generates three PDFs (visit/lab/prescription), runs them through the same
upload->extraction->confirmation pipeline a real user would use, and embeds
them for RAG. All data is invented; each document is stamped synthetic.
"""
from __future__ import annotations

import asyncio
import uuid

import fitz  # pymupdf

from app import config, llm, security, storage
from app.db import Chunk, Record, SessionLocal
from app.routes.records import _reindex_chunks, _text_for_rag

import os

EMAIL = os.getenv("SEED_EMAIL", "demo@visitready.local")
PASSWORD = os.getenv("SEED_PASSWORD", "demo-pass-123")
CARD_NAME = os.getenv("SEED_NAME", "Alex Morgan")


SYNTH = "SYNTHETIC RESEARCH DATA — NOT A REAL MEDICAL RECORD"


def _pdf(text_blocks: list[tuple[str, str]], out: str) -> None:
    """text_blocks: (heading, body) pairs. Writes a single-page PDF."""
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    y = 60
    page.insert_text((55, y), "Visit Ready — demo document", fontsize=13, fontname="hebo")
    y += 22
    page.insert_text((55, y), SYNTH, fontsize=9, fontname="hebo", color=(0.62, 0.1, 0.15))
    y += 26
    for heading, body in text_blocks:
        page.insert_text((55, y), heading, fontsize=11, fontname="hebo")
        y += 16
        for line in body.splitlines():
            page.insert_text((55, y), line[:96], fontsize=9, fontname="helv")
            y += 13
        y += 8
    doc.save(out)
    doc.close()


def _make_records() -> list[tuple[str, bytes, str]]:
    """Return [(original_name, pdf_bytes, expected_type)] for synthetic docs."""
    docs = []
    out = config.DATA_DIR / "seed_tmp"
    out.mkdir(parents=True, exist_ok=True)

    # 1. Annual physical + lab panel (visit with key values)
    p = out / "annual_physical_lab.pdf"
    _pdf([
        ("Annual Physical Examination", "Patient: Alex Morgan (synthetic)\nDOB: 1989-04-22 · Provider: Dr. Rivera, Boulder Community Health\nDate: 2026-09-15"),
        ("Vitals", "BP 118/76 mmHg · HR 72 bpm · Weight 71.4 kg · Height 172 cm\nBMI 24.1"),
        ("Labs", "Complete blood count: WBC 6.1 (ref 4.0-11.0), RBC 4.9, Hgb 14.2 g/dL, Hct 42.1%\nLipid panel: Total cholesterol 182 mg/dL, LDL 101 mg/dL, HDL 52 mg/dL, Trig 128 mg/dL\nA1c: 5.3%"),
        ("Summary", "Normal annual exam. Continue healthy diet and exercise; repeat labs in 1 year."),
    ], str(p))
    docs.append(("Annual_Physical_Lab_Sep2026.pdf", p.read_bytes(), "lab"))

    # 2. Prescription
    p = out / "rx_amoxicillin.pdf"
    _pdf([
        ("Prescription", "Patient: Alex Morgan (synthetic) · DOB 1989-04-22"),
        ("Medication", "Amoxicillin 500 mg — one capsule by mouth three times daily for 7 days\nRefills: 0 · Written: 2026-08-03 by Dr. Rivera"),
        ("Indication", "Acute sinusitis"),
        ("Note", "Take with food. Complete the full course even if symptoms improve."),
    ], str(p))
    docs.append(("Rx_Amoxicillin_Aug2026.pdf", p.read_bytes(), "prescription"))

    # 3. Chest x-ray report
    p = out / "chest_xray.pdf"
    _pdf([
        ("Chest X-Ray (PA & Lateral)", "Patient: Alex Morgan (synthetic) · DOB 1989-04-22\nFacility: Boulder Community Health Imaging · Date: 2026-08-20"),
        ("Findings", "Lungs are clear without focal consolidation. No pleural effusion.\nCardiac silhouette within normal limits. No acute osseous abnormality."),
        ("Impression", "Normal chest radiograph."),
    ], str(p))
    docs.append(("Chest_XRay_Aug2026.pdf", p.read_bytes(), "imaging"))
    return docs


async def main() -> None:
    from app.db import User, init_db

    init_db()
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.email == EMAIL).first()
        if not user:
            user = User(email=EMAIL, password_hash=security.hash_password(PASSWORD))
            db.add(user)
        # emergency card profile (synthetic)
        user.display_name = CARD_NAME
        user.blood_type = "O+"
        user.allergies = "Penicillin"
        user.emergency_contact_name = "Jordan Morgan"
        user.emergency_contact_phone = "(555) 010-1234"
        user.preferred_hospital = "Boulder Community Health"
        db.commit()
        security.audit(db, user.id, "signup" if not user else "seed_profile")
        uid = user.id
        existing = db.query(Record).filter(Record.user_id == uid).count()
        if existing:
            print(f"Clean DB? {existing} records already exist for demo user — skipping seed. "
                  "Delete data/visitready.db to reseed.")
            return
    finally:
        db.close()

    docs = _make_records()
    for name, pdf_bytes, _rt in docs:
        db = SessionLocal()
        try:
            ext = "pdf"
            stored = f"{uuid.uuid4().hex}.{ext}"
            storage.write_file(uid, stored, pdf_bytes)  # encrypted at rest
            rec = Record(user_id=uid, original_name=name, stored_name=stored,
                         content_type="application/pdf", size_bytes=len(pdf_bytes))
            db.add(rec)
            db.commit()

            # render first page + run the same vision extraction used in production
            import fitz as _fz

            with _fz.open(stream=pdf_bytes, filetype="pdf") as doc:
                pix = doc[0].get_pixmap(dpi=150)
            try:
                extracted = await llm.vision_extract(pix.tobytes("png"), "application/pdf", name)
            except Exception as e:  # noqa: BLE001
                print(f"  extraction failed for {name}: {e}")
                extracted = {}
            rec.extracted_json = extracted
            rec.extracted_text = _text_for_rag(extracted, None)
            rec.record_type = extracted.get("record_type")
            rec.doc_date = extracted.get("doc_date")
            rec.provider = extracted.get("provider")
            rec.status = "confirmed"
            db.commit()
            await _reindex_chunks(rec, db)
            print(f"seeded {name} -> type={rec.record_type} chunks indexed")
        finally:
            db.close()
    print("Done. Sign in with:", EMAIL, "/", PASSWORD)


if __name__ == "__main__":
    asyncio.run(main())
