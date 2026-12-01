"""Seed three synthetic patient collections under a single demo login."""
from __future__ import annotations

import asyncio
import os
import re
import uuid
from pathlib import Path

from app import config, retrieval, security, storage
from app.db import Chunk, Patient, Record, SessionLocal, User, init_db
from app.routes.records import _text_for_rag

EMAIL = os.getenv("SEED_EMAIL", "demo@visitready.local")
PASSWORD = os.getenv("SEED_PASSWORD", "demo-pass-123")
DEMO_DIR = config.BASE_DIR / "demo"
MAIN_PDFS = {
    "physical_labs_2023-09-11.pdf": "lab",
    "physical_labs_2024-04-22_reconciliation.pdf": "lab",
    "physical_labs_2026-09-14.pdf": "lab",
    "prescription_2026-09-16.pdf": "prescription",
    "chest_xray_2026-09-18.pdf": "imaging",
}


def _fixtures() -> list[dict[Path, str]]:
    main = {DEMO_DIR / "synthea_single_patient_labs.csv": "lab"}
    main.update({DEMO_DIR / "synthea_patient_pdfs" / name: kind for name, kind in MAIN_PDFS.items()})
    additional = [
        {directory / "lab_observations.csv": "lab",
         **{path: "lab" for path in sorted(directory.glob("*.pdf"))}}
        for directory in sorted((DEMO_DIR / "synthea_patients").iterdir()) if directory.is_dir()
    ]
    return [main, *additional]


async def main() -> None:
    init_db()
    with SessionLocal() as db:
        user = db.query(User).filter_by(email=EMAIL).first()
        if user is None:
            user = User(email=EMAIL, password_hash=security.hash_password(PASSWORD))
            db.add(user)
            db.commit()

        for position, files in enumerate(_fixtures()):
            csv_path = next(path for path in files if path.suffix == ".csv")
            rows = storage.parse_lab_csv(csv_path.read_bytes())
            patient_id = rows[0]["PATIENT"]
            if db.get(Patient, (user.id, patient_id)) is None:
                db.add(Patient(user_id=user.id, id=patient_id, position=position))
            if position == 0 and not user.display_name:
                user.display_name = patient_id
            db.commit()

            for source, kind in files.items():
                matching = db.query(Record).filter_by(user_id=user.id, original_name=source.name)
                record = matching.filter_by(patient_id=patient_id).first()
                if record is None and position == 0:
                    record = matching.filter_by(patient_id=None).first()
                    if record:
                        record.patient_id = patient_id
                        db.commit()
                if record is None:
                    raw = source.read_bytes()
                    stored = f"{uuid.uuid4().hex}{source.suffix}"
                    storage.write_file(user.id, stored, raw)  # encrypted at rest
                    fields = {"title": source.stem, "record_type": kind}
                    document_date = None
                    if source == csv_path:
                        fields["lab_rows"] = rows
                    else:
                        document_date = re.search(r"\d{4}-\d{2}-\d{2}", source.name)[0]
                        fields["doc_date"] = document_date
                    record = Record(
                        user_id=user.id, patient_id=patient_id, original_name=source.name, stored_name=stored,
                        content_type=storage.ALLOWED_EXT[source.suffix[1:]], size_bytes=len(raw),
                        extracted_json=fields, extracted_text=_text_for_rag(fields, None), record_type=kind,
                        doc_date=document_date, status="confirmed",
                    )
                    db.add(record)
                    db.commit()

                indexed = db.query(Chunk.id).filter_by(record_id=record.id, embedding_model=retrieval.embedding_model())
                if indexed.filter(Chunk.dim > 0).first() is None:
                    await retrieval.index_record(record, db)
                    print(f"Indexed {patient_id} / {source.name}", flush=True)

    print("Sign in with:", EMAIL, "/", PASSWORD)


if __name__ == "__main__":
    asyncio.run(main())
