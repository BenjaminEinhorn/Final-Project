"""SQLAlchemy models + session management.

Privacy notes:
- No IP addresses, device fingerprints, or raw email search fields are persisted.
- The audit log stores action + entity ids only; filenames are never logged.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, DateTime, ForeignKey, Index, Integer, LargeBinary, String, Text, create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from . import config


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    # emergency-card info (still synthetic-only; used only by the emergency card feature)
    display_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    blood_type: Mapped[str | None] = mapped_column(String(8), nullable=True)
    allergies: Mapped[str | None] = mapped_column(Text, nullable=True)
    emergency_contact_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    emergency_contact_phone: Mapped[str | None] = mapped_column(String(40), nullable=True)
    preferred_hospital: Mapped[str | None] = mapped_column(String(160), nullable=True)


class Patient(Base):
    __tablename__ = "patients"
    __table_args__ = (Index("ix_patients_user_source", "user_id", "source_patient_id", unique=True),)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), primary_key=True)
    id: Mapped[str] = mapped_column(String(120), primary_key=True)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    display_name: Mapped[str | None] = mapped_column(String(80), nullable=True)
    source_patient_id: Mapped[str | None] = mapped_column(String(120), nullable=True)


class PatientContext(Base):
    __tablename__ = "patient_context"
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), primary_key=True)
    patient_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    answers: Mapped[dict[str, str]] = mapped_column(JSON, nullable=False)
    answer_dates: Mapped[dict[str, str] | None] = mapped_column(JSON, nullable=True)
    answer_vectors: Mapped[dict[str, dict[str, str]] | None] = mapped_column(JSON, nullable=True)


class Record(Base):
    __tablename__ = "records"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), index=True, nullable=False)
    patient_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    original_name: Mapped[str] = mapped_column(Text, nullable=False)
    stored_name: Mapped[str] = mapped_column(Text, nullable=False)  # uuid.ext, no user content
    content_type: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    # Uploads wait in pending_review or flagged, then become confirmed or rejected.
    status: Mapped[str] = mapped_column(String(24), default="pending_review", index=True)
    record_type: Mapped[str | None] = mapped_column(String(64), nullable=True)  # lab, imaging, prescription, ...
    doc_date: Mapped[str | None] = mapped_column(String(32), nullable=True)  # YYYY-MM-DD from extraction
    provider: Mapped[str | None] = mapped_column(Text, nullable=True)
    extracted_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    extracted_text: Mapped[str | None] = mapped_column(Text, nullable=True)  # plain text used for RAG/explain
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class Chunk(Base):
    __tablename__ = "chunks"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    record_id: Mapped[str] = mapped_column(String(36), ForeignKey("records.id"), index=True, nullable=False)
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=False)  # float32 numpy bytes
    dim: Mapped[int] = mapped_column(Integer, nullable=False)
    source: Mapped[str | None] = mapped_column(String(120), nullable=True)
    embedding_model: Mapped[str | None] = mapped_column(String(255), nullable=True)


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True, nullable=False)
    action: Mapped[str] = mapped_column(String(48), nullable=False)  # signup, login, upload, confirm, delete, chat
    entity: Mapped[str | None] = mapped_column(String(64), nullable=True)  # record id / opaque id
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


engine = create_engine(
    config.DATABASE_URL,
    connect_args={"check_same_thread": False} if config.DATABASE_URL.startswith("sqlite") else {},
    pool_pre_ping=True,
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def init_db() -> None:
    Base.metadata.create_all(engine)
    migrate_users()
    _add_columns("records", {"patient_id": "VARCHAR(120)"})
    _add_columns("patients", {"display_name": "VARCHAR(80)", "source_patient_id": "VARCHAR(120)"})
    next(iter(Patient.__table__.indexes)).create(engine, checkfirst=True)
    _add_columns("chunks", {"source": "VARCHAR(120)", "embedding_model": "VARCHAR(255)"})
    _add_columns("patient_context", {"answer_dates": "JSON", "answer_vectors": "JSON"})


def migrate_users() -> None:
    """Additive migration for SQLite (create_all won't add columns to existing tables)."""
    _add_columns("users", {
        "display_name": "VARCHAR(120)",
        "blood_type": "VARCHAR(8)",
        "allergies": "TEXT",
        "emergency_contact_name": "VARCHAR(120)",
        "emergency_contact_phone": "VARCHAR(40)",
        "preferred_hospital": "VARCHAR(160)",
    })


def _add_columns(table: str, wanted: dict[str, str]) -> None:
    cols = {column["name"] for column in inspect(engine).get_columns(table)}
    with engine.begin() as conn:
        for name, ddl_type in wanted.items():
            if name not in cols:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl_type}"))


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
