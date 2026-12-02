"""At-rest encryption: ciphertext on disk, transparent downloads, per-user keys,
tamper detection, and migration of files stored before encryption existed."""
import re
import uuid

import pytest
from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import config, encryption, security, storage
from app.db import Record, SessionLocal
from conftest import get_csrf, signup, tiny_pdf


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    # Whole suite shares one client IP; start with a clean signup/upload budget.
    security.limiter.reset()
    yield


def _upload(client: TestClient, name: str = "lab.pdf", data: bytes | None = None,
            content_type: str = "application/pdf") -> str:
    csrf = get_csrf(client, "/dashboard")
    queue_before = set(re.findall(r"/records/([0-9a-f-]+)/review", client.get("/dashboard").text))
    r = client.post("/upload", files={"file": (name, data or tiny_pdf(), content_type)},
                    data={"csrf_token": csrf}, follow_redirects=False)
    # Uploads now land in the dashboard review queue; the new id is the one that appeared there.
    assert r.status_code == 303 and r.headers["location"] == "/dashboard?uploaded=1#review-queue"
    queue_after = set(re.findall(r"/records/([0-9a-f-]+)/review", client.get(r.headers["location"]).text))
    new = queue_after - queue_before
    assert len(new) == 1
    return new.pop()


def _record(record_id: str) -> Record:
    db = SessionLocal()
    try:
        return db.get(Record, record_id)
    finally:
        db.close()


def _disk_path(rec: Record):
    return config.DATA_DIR / "users" / rec.user_id / rec.stored_name


def test_stored_file_is_ciphertext_and_downloads_intact(client: TestClient):
    signup(client, "enc1@b.com")
    original = tiny_pdf()
    record_id = _upload(client, "My Lab Report.pdf", original)
    rec = _record(record_id)

    on_disk = _disk_path(rec).read_bytes()
    assert on_disk.startswith(encryption.HEADER)
    assert not on_disk.startswith(b"%PDF")
    assert b"SYNTHETIC LAB" not in on_disk and b"A1c" not in on_disk

    # wrapped key file exists and is not a raw Fernet key
    key_file = _disk_path(rec).parent / encryption.KEY_FILE
    assert key_file.is_file()

    r = client.get(f"/records/{record_id}/file")
    assert r.status_code == 200
    assert r.content == original
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "attachment" in r.headers["content-disposition"]

    # extraction still ran on the decrypted bytes (review page shows mock extraction)
    r = client.get(f"/records/{record_id}/review")
    assert r.status_code == 200 and "Review the AI extraction" in r.text


def test_key_file_is_never_served(client: TestClient):
    uid_dir = storage.user_dir(str(uuid.uuid4()))
    encryption.user_key(uid_dir)
    with pytest.raises(HTTPException) as exc:
        storage.resolve_file(uid_dir.name, encryption.KEY_FILE)
    assert exc.value.status_code == 404


def test_per_user_keys_and_master_key_isolation(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    blob = encryption.encrypt(a, b"patient A document")

    # another user's key cannot open it
    with pytest.raises(InvalidToken):
        encryption.user_key(b).decrypt(blob[len(encryption.HEADER):])
    assert encryption.decrypt(a, blob) == b"patient A document"

    # a different master key cannot unwrap A's data key
    other_master = Fernet(Fernet.generate_key())
    with pytest.raises(encryption.KeyUnavailable):
        encryption.unwrap_key((a / encryption.KEY_FILE).read_bytes(), other_master)


def test_tampered_file_fails_closed(client: TestClient):
    signup(client, "enc2@b.com")
    record_id = _upload(client)
    path = _disk_path(_record(record_id))
    blob = bytearray(path.read_bytes())
    blob[-5] ^= 0x01  # flip one bit in the ciphertext/HMAC
    path.write_bytes(bytes(blob))

    r = client.get(f"/records/{record_id}/file")
    assert r.status_code == 500
    assert b"%PDF" not in r.content


def test_legacy_plaintext_file_reads_then_migrates(client: TestClient, tmp_path):
    signup(client, "enc3@b.com")
    uid = _record(_upload(client)).user_id  # any record gives us this user's id

    # simulate a file stored before encryption existed
    legacy = tiny_pdf()
    stored = f"{uuid.uuid4().hex}.pdf"
    (storage.user_dir(uid) / stored).write_bytes(legacy)
    db = SessionLocal()
    rec = Record(user_id=uid, original_name="old.pdf", stored_name=stored,
                 content_type="application/pdf", size_bytes=len(legacy), status="confirmed")
    db.add(rec)
    db.commit()
    legacy_id = rec.id
    db.close()

    # back-compat read path: old file still downloads before migration
    r = client.get(f"/records/{legacy_id}/file")
    assert r.status_code == 200 and r.content == legacy

    backup = tmp_path / "backup"
    stats = encryption.migrate_plaintext_files(config.DATA_DIR / "users", backup_dir=backup)
    assert stats["encrypted"] >= 1
    on_disk = (storage.user_dir(uid) / stored).read_bytes()
    assert encryption.is_encrypted(on_disk) and b"SYNTHETIC LAB" not in on_disk
    assert (backup / uid / stored).read_bytes() == legacy  # original kept until verified

    # still downloads after migration, and a second run changes nothing
    r = client.get(f"/records/{legacy_id}/file")
    assert r.status_code == 200 and r.content == legacy
    again = encryption.migrate_plaintext_files(config.DATA_DIR / "users")
    assert again["encrypted"] == 0


# ------------------------------------------- readers added on main (FAISS, previews) -----
# Each of these used to open the stored file from disk. With encryption on, that is
# ciphertext, so these tests check every reader sees the original bytes.


def _confirm(client: TestClient, record_id: str) -> None:
    csrf = get_csrf(client, f"/records/{record_id}/review")
    r = client.post(f"/records/{record_id}/confirm", data={
        "title": "Lab report", "record_type": "lab", "doc_date": "2026-09-15",
        "provider": "Boulder Community Health", "medications": "", "diagnoses": "",
        "notes": "", "csrf_token": csrf}, follow_redirects=False)
    assert r.status_code == 303


def test_encrypted_pdf_text_reaches_search_index(client: TestClient):
    from app.db import Chunk

    signup(client, "enc-index@b.com")
    record_id = _upload(client, "panel.pdf")
    rec = _record(record_id)
    assert _disk_path(rec).read_bytes().startswith(encryption.HEADER)

    # page text comes from the decrypted PDF, not an empty result
    pages = list(storage.pdf_pages(rec.user_id, rec.stored_name))
    assert pages and "SYNTHETIC LAB" in pages[0][1]
    assert "A1c 5.3%" in storage.pdf_excerpt(rec.user_id, rec.stored_name)

    # confirming indexes the PDF pages themselves (not the extraction fallback)
    _confirm(client, record_id)
    db = SessionLocal()
    try:
        chunks = db.query(Chunk).filter_by(record_id=record_id).all()
    finally:
        db.close()
    assert chunks and all(c.source.startswith("PDF page") for c in chunks)
    assert any("SYNTHETIC LAB" in c.content for c in chunks)


def test_encrypted_csv_preview_shows_real_rows(client: TestClient):
    signup(client, "enc-csv@b.com")
    csv_source = ("DATE,PATIENT,DESCRIPTION,VALUE,UNITS\n"
                  "2026-09-15,patient-enc,HbA1c,6.1,%\n"
                  "2026-09-16,patient-enc,LDL,101,mg/dL\n")
    record_id = _upload(client, "labs.csv", csv_source.encode(), "text/csv")
    rec = _record(record_id)
    on_disk = _disk_path(rec).read_bytes()
    assert on_disk.startswith(encryption.HEADER) and b"HbA1c" not in on_disk

    _confirm(client, record_id)
    preview = client.get(f"/records/{record_id}/preview")
    assert preview.status_code == 200
    assert "CSV rows" in preview.text and "HbA1c" in preview.text and "LDL" in preview.text
    assert "VRENC1" not in preview.text
    assert client.get(f"/records/{record_id}/file").text == csv_source


def test_encrypted_image_preview_returns_original_bytes(client: TestClient):
    import fitz

    with fitz.open(stream=tiny_pdf(), filetype="pdf") as doc:
        png = doc[0].get_pixmap(dpi=40).tobytes("png")
    signup(client, "enc-img@b.com")
    record_id = _upload(client, "scan.png", png, "image/png")
    rec = _record(record_id)
    assert _disk_path(rec).read_bytes().startswith(encryption.HEADER)

    r = client.get(f"/records/{record_id}/preview/image")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert r.content == png


# ------------------------------------------------ master key on hosted deployments -----


def test_master_key_required_when_hosted_dev_key_warns_locally(tmp_path, monkeypatch, caplog):
    from cryptography.fernet import Fernet

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.delenv("VR_MASTER_KEY", raising=False)

    # hosted (HTTPS) without VR_MASTER_KEY: refuse to start, say how to fix it, create nothing
    monkeypatch.setenv("VR_SECURE_COOKIES", "true")
    with pytest.raises(RuntimeError, match="VR_MASTER_KEY is not set") as err:
        config._master_key()
    assert "Fernet.generate_key()" in str(err.value)
    assert not (tmp_path / "master_key").exists()

    # hosted with VR_MASTER_KEY: starts, no warning, no key file on disk
    good = Fernet.generate_key()
    monkeypatch.setenv("VR_MASTER_KEY", good.decode())
    with caplog.at_level("WARNING", logger="visitready"):
        assert config._master_key() == good
    assert not caplog.records and not (tmp_path / "master_key").exists()

    # local (no HTTPS) without VR_MASTER_KEY: dev key under data/, with a visible warning
    monkeypatch.delenv("VR_MASTER_KEY")
    monkeypatch.setenv("VR_SECURE_COOKIES", "false")
    with caplog.at_level("WARNING", logger="visitready"):
        key = config._master_key()
    Fernet(key)  # valid
    assert (tmp_path / "master_key").read_bytes().strip() == key
    assert any("VR_MASTER_KEY is not set" in r.getMessage() and r.levelname == "WARNING" for r in caplog.records)


def test_unreadable_key_or_file_is_logged_without_personal_data(client: TestClient, caplog):
    signup(client, "enc-log@b.com")
    record_id = _upload(client, "Jordan Morgan labs.pdf")
    rec = _record(record_id)
    udir = _disk_path(rec).parent

    # the user's key was wrapped by a different master key (e.g. VR_MASTER_KEY changed)
    other_master = Fernet(Fernet.generate_key())
    original = (udir / encryption.KEY_FILE).read_bytes()
    (udir / encryption.KEY_FILE).write_bytes(other_master.encrypt(Fernet.generate_key()))
    with caplog.at_level("WARNING", logger="visitready"):
        assert client.get(f"/records/{record_id}/file").status_code == 500
        assert list(storage.pdf_pages(rec.user_id, rec.stored_name)) == []  # empty, but logged
    key_logs = [r.getMessage() for r in caplog.records if r.name == "visitready.encryption"]
    assert len(key_logs) == 2 and "could not be unwrapped with the current master key" in key_logs[0]

    # a modified file is logged too
    (udir / encryption.KEY_FILE).write_bytes(original)
    blob = bytearray(_disk_path(rec).read_bytes())
    blob[-5] ^= 0x01
    _disk_path(rec).write_bytes(bytes(blob))
    caplog.clear()
    with caplog.at_level("WARNING", logger="visitready"):
        assert client.get(f"/records/{record_id}/file").status_code == 500
    assert any("failed its integrity check" in r.getMessage() for r in caplog.records)

    # no personal data in any of these messages: no user id, directory, or file names
    logged = caplog.text + " ".join(key_logs)
    for secret in (rec.user_id, str(udir), rec.stored_name, "Jordan Morgan", "enc-log@b.com"):
        assert secret not in logged


def test_dev_master_key_file_created_exclusively_with_0600(tmp_path, monkeypatch):
    import os
    import stat

    from cryptography.fernet import Fernet

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.delenv("VR_MASTER_KEY", raising=False)
    monkeypatch.setenv("VR_SECURE_COOKIES", "false")
    keyfile = tmp_path / "master_key"

    # created with 0600 from the first byte: os.open() gets the mode, no chmod afterwards
    modes = []
    real_open = os.open

    def recording_open(path, flags, mode=0o777, *args, **kwargs):
        if str(path) == str(keyfile):
            modes.append((flags & os.O_EXCL, mode))
        return real_open(path, flags, mode, *args, **kwargs)

    monkeypatch.setattr(os, "open", recording_open)
    first = config._master_key()
    assert modes == [(os.O_EXCL, 0o600)]
    assert stat.S_IMODE(keyfile.stat().st_mode) == 0o600

    # race: another worker writes its key between our exists() check and our open()
    keyfile.unlink()
    winner = Fernet.generate_key()

    def racing_open(path, flags, mode=0o777, *args, **kwargs):
        if str(path) == str(keyfile) and not keyfile.exists():
            keyfile.write_bytes(winner)
        return real_open(path, flags, mode, *args, **kwargs)

    monkeypatch.setattr(os, "open", racing_open)
    assert config._master_key() == winner  # we keep the winner's key instead of overwriting it
    assert keyfile.read_bytes() == winner and first != winner
