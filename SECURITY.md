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
- **No at-rest encryption of files yet.** Files sit on the server disk with OS/disk
  permissions. At-rest encryption (per-user envelope keys) is a documented next step —
  flagged, not silently omitted.
- **No email/SMS verification, password reset, or MFA.** Auth is intentionally small;
  adding password-reset email flows widens the phishing surface for a class prototype.
- **No sharing / multi-party access yet.** Out of scope per the proposal; permission
  granularity would be its own security review.
- **No raw-IP or device fingerprinting**, even for abuse detection — privacy above
  forensics at this stage.

## Operational checklist (before any wider demo)

1. Run behind TLS (e.g. Caddy/nginx) and set `VR_SECURE_COOKIES=true`.
2. Set `VR_SECRET_KEY` to a long random value; rotate deliberately.
3. Keep `.env` out of git (already ignored); never commit keys.
4. Re-run `uv run pytest tests/ -q` and the manual smoke flow before demos.
5. Confirm the demo DB/data dir contain only synthetic content.
