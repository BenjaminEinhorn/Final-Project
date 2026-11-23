"""Select a family member's record collection within one signed-in account."""
from fastapi import Request
from sqlalchemy.orm import Session

from .db import Patient, Record

COOKIE = "vr_patient"


def collections(db: Session, uid: str) -> list[str]:
    rows = db.query(Patient.id).filter_by(user_id=uid).order_by(Patient.position, Patient.id).all()
    choices = [patient_id for (patient_id,) in rows]
    if choices and "" not in choices and db.query(Record.id).filter_by(user_id=uid, patient_id=None).first():
        choices.append("")
    return choices


def labels(db: Session, uid: str, choices: list[str]) -> dict[str, str]:
    saved = {member.id: member.display_name for member in db.query(Patient).filter_by(user_id=uid)}
    return {key: saved.get(key) or (f"Family Member {i}" if key else "Me")
            for i, key in enumerate(choices, 1)}


def selected(request: Request, choices: list[str]) -> str | None:
    if not choices:
        return None
    requested = request.cookies.get(COOKIE)
    return (requested if requested in choices else choices[0]) or None


def records_for(request: Request, db: Session, uid: str):
    patient_id = selected(request, collections(db, uid))
    return db.query(Record).filter(Record.user_id == uid, Record.patient_id == patient_id)
