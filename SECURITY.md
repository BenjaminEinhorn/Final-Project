# Visit Ready — Security & Privacy Posture

This document states what the app does and — equally important — what it deliberately
**does not** do, since privacy and cybersecurity are design constraints for this project.

## Threat model (in scope)

- An attacker who signs up can reach **only their own** records/files.
- Uploaded files are never served or listed without the owner's session.
- Session cookies can't be forged without the server secret; CSRF-protected state changes.
- Brute-force/abuse of auth and LLM endpoints is rate-limited.
- Prompts to the LLM are scoped per user; the model is told to answer only from
  provided excerpts and never to give medical advice.

## What we do

**Data minimization & logging**
- Synthetic patient data only — the app is a research prototype.
- Request logs contain opaque user ids and paths only. **No emails, filenames,
  document content, or query text are ever logged.** IP addresses are used for rate
  limiting but never persisted (no raw-IP storage).
- The audit log records actions (`signup`, `login`, `upload`, `confirm`, `delete`,
  `chat`, `explain`) + entity ids, with no content.

**Authentication & sessions**
- Passwords: **Argon2id** (memory-hard), per-user salt; no plaintext ever stored.
- Password policy: ≥ 10 characters with at least one digit/symbol.
- Sessions: signed (HMAC timestamped) cookie containing only a user id; `HttpOnly`,
  `SameSite=Lax`; `Secure` flag toggled by `VR_SECURE_COOKIES` — **enable behind TLS**.
- CSRF: every state-changing form/endpoint carries a secret-bound token (forms +
  header); verified server-side with constant-time comparison.
- Rate limiting (slowapi): 10/min on signup/login/upload, 20/min on chat.

**File storage**
- Per-user directory `data/users/<uuid>/`; paths are server-generated UUIDs — user
  input is never used in filesystem paths (traversal impossible by construction).
- Upload validation: extension allowlist (PDF/JPEG/PNG), 10 MB cap enforced on the
  actual byte read, and **magic-byte sniffing** so a renamed executable or `.txt` cannot
  pass as a document. Stored filenames are `<uuid>.<ext>`; original names live only in
  the DB and render autoescaped.
- Files stream back with `X-Content-Type-Options: nosniff`.

**File encryption at rest (envelope encryption)** — `app/encryption.py`
- Every uploaded file is encrypted before it is written to disk. On-disk format:
  `VRENC1\n` header + a Fernet token (AES-128-CBC + HMAC-SHA256), so a modified or
  swapped file is rejected on read (HTTP 500, no bytes returned) instead of served.
- **Per-user data keys:** each user gets a random key, stored only in *wrapped* form
  (encrypted with the master key) at `data/users/<uuid>/_dek.wrapped`. One user's key
  cannot open another user's files, and the key file is never servable as a record.
- **Master key from the environment:** `VR_MASTER_KEY` (a Fernet key) wraps the user
  keys and is never used on documents directly. A malformed key stops the app at
  startup.
  - **Hosted (HTTPS):** with `VR_SECURE_COOKIES=true` and no `VR_MASTER_KEY`, the app
    **refuses to start** and prints how to generate the key. A key generated next to the
    data protects nothing against someone who copies the data folder, and is lost on a
    redeploy with a fresh disk, which would make every stored file unreadable.
  - **Local development:** if unset, a key is generated once into `data/master_key` and
    every start logs a warning. The file is created with `O_CREAT | O_EXCL` and mode 0600
    (never readable by others; if two workers start at once, only one key is kept), the
    same way per-user key files are created.
- **Decryption failures are logged:** if a per-user key can't be unwrapped with the
  current master key, or a stored file fails its integrity check, the request fails
  closed and a warning is logged, so a wrong `VR_MASTER_KEY` doesn't just make chat and
  search look empty. These messages contain no user id, path or file name.
- **Plaintext stays in memory:** validation (size cap, magic bytes) runs on the upload
  before encryption; PDF rendering for the vision model and downloads decrypt in memory.
- **Migration / back-compat:** files stored before this change (no header) still
  download. `uv run python scripts/encrypt_existing_files.py` encrypts them in place
  (atomic temp-file swap, idempotent, `--dry-run` available). It copies originals to
  `data/backup_plaintext_<timestamp>/` first — that backup is plaintext: verify a few
  downloads, then delete it.
- **Key rotation path:** rotating the master key only requires re-wrapping the small
  per-user key files, not re-encrypting documents (not automated yet).
- **Not covered:** the SQLite database (extracted fields, RAG chunks, embeddings) is
  not encrypted by this layer — it needs disk/volume encryption on the host. Seed
  source PDFs in `data/seed_tmp/` are synthetic and stay plaintext.

**Transport & headers**
- Security headers on every response: CSP (`default-src 'self'`; Tailwind CDN allowed;
  no inline scripts), `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`,
  `Permissions-Policy` (camera/mic/geo denied), `X-Content-Type-Options: nosniff`.
- Deploy behind TLS; `VR_SECURE_COOKIES=true` must be set in production.

**LLM boundaries**
- Only course-owned servers (dobolyi.com) receive document text/images — keys never
  leave `.env`; no third-party LLM service is called.
- Extraction prompt: "return ONLY what is visible in the image". Chat system prompt:
  answer strictly from provided excerpts, cite them, refuse to invent, never give
  medical advice. Outputs are informational.

**Emergency card links (signed, expiring, audited)**
- The QR encodes a READ-ONLY URL carrying an HMAC-signed token (uid + expiry), never
  card data itself — a QR photographed after the link expires is worthless.
- Default TTL 24 h (`VR_EMERGENCY_LINK_TTL_HOURS`); every public card view is
  written to the audit log; the owner can rotate links by regenerating the page.
- Public view renders only confirmed, synthetic data and a not-medical-advice banner.

## What we deliberately do NOT do (and why)

- **No real patient data.** Storage, logs, and audit trail are designed around synthetic
  data; don't point this at production PHI without a full HIPAA review.
- **No application-level encryption of the database.** Uploaded files are encrypted
  (see above), but extracted text and embeddings in SQLite rely on host disk
  encryption. Field-level DB encryption would break the similarity search and is out
  of scope for the prototype.
- **No email/SMS verification, password reset, or MFA.** Auth is intentionally small;
  adding password-reset email flows widens the phishing surface for a class prototype.
- **No sharing / multi-party access yet.** Out of scope per the proposal; permission
  granularity would be its own security review.
- **No raw-IP or device fingerprinting**, even for abuse detection — privacy above
  forensics at this stage.

## Operational checklist (before any wider demo)

1. Run behind TLS (e.g. Caddy/nginx) and set `VR_SECURE_COOKIES=true`. With that flag
   the app will not start until `VR_MASTER_KEY` is set (step 3).
2. Set `VR_SECRET_KEY` to a long random value; rotate deliberately.
3. Set `VR_MASTER_KEY` in the host secret store and keep an offline copy outside the
   data directory. **If the master key is lost, every stored file is unreadable.**
   After upgrading an existing deployment, run
   `uv run python scripts/encrypt_existing_files.py`, verify downloads, then delete the
   plaintext backup folder it reports.
4. Keep `.env` out of git (already ignored); never commit keys.
5. Re-run `uv run pytest tests/ -q` and the manual smoke flow before demos.
6. Confirm the demo DB/data dir contain only synthetic content.
