# Visit Ready — Team Tasks & Contribution Log

Repo: `BenjaminEinhorn/Final-Project` · MBAX 6418 · Team: Luis Alvarez, Vicente Sutil,
Jose Gonzalez, Benjamin Einhorn, Jacob Appel

---

## Part 1 — What Jose did (detailed contribution log)

Evidence trail: 8 commits on `main` (`d3e1d74` → `b73f093`), 12/12 tests passing,
live demo at `localhost:8000`. All work below was done end-to-end and verified with
real tool output, not stubs.

### 1. Proposal & strategy (Sept 30 → Oct 12)
- Rewrote `MBAX6418_Project_Proposal.docx` per review: "Visit Ready" in the title;
  removed the Salux comparison table and rewrote Section 2 as prose
  (gather → understand → prepare) with the out-of-scope note; marked smart
  upload/extraction, RAG chat and the explainer **MVP** and timeline + visit-prep brief
  **stretch goals**; switched the API plan to the **course OpenAI-compatible endpoints**
  with the "prof can run with his own key" fallback; replaced "Claude Code" with Hermes;
  filled group member names.
- Captured **live Salux web-app screenshots** (dashboard, records/timeline, upload drop
  zone) and inserted them with capture date + source URLs under each (replacing
  placeholder + earlier App Store shots).

### 2. Product architecture decisions
- Stack per proposal: **FastAPI + SQLite (SQLAlchemy) + Jinja2/Tailwind**; all AI via the
  three course endpoints; no third-party AI services.
- **Security by design up front** (not bolted on): synthetic-only data, per-user isolated
  storage, no-PII logging, audit trail, not-medical-advice messaging everywhere.

### 3. Backend build (`app/`)
- `config.py` — env-driven settings (dotenv), 6 discovery fixes during integration
  (see §5), public base URL support.
- `db.py` — SQLAlchemy models: users, records (pending_review → confirmed), chunks
  (embeddings), audit_log; additive SQLite migration for emergency-card profile fields.
- `security.py` — Argon2id hashing, signed HttpOnly session cookies (itsdangerous),
  stateless CSRF (HMAC, constant-time compare, works for anon signup pages), HMAC
  emergency tokens (uid+expiry, 24h TTL), slowapi rate limits (10/min auth+upload,
  20/min chat), audit() helper. Emails/identifiers never logged; no raw-IP storage.
- `storage.py` — per-user `data/users/<uuid>/`, server-generated filenames, extension
  allowlist + magic-byte sniffing (PDF/JPEG/PNG), 10 MB cap enforced on actual bytes,
  traversal-proof by construction (UUIDs only).
- `llm.py` — OpenAI-compatible async clients: chat (Qwen3.6-35B :9001; :9000 is reserved for the course's Hermes agent),
  vision extraction (Qwen3.6-35B :9001), embeddings (Nemotron :9002), optional rerank
  (:9004); offline deterministic mock fallback so tests/dev run without keys.
- `routes/` — auth (signup/login/logout), records (upload → render PDF page → vision
  extract → review/confirm → chunk+embed), chat (embed → cosine top-k → grounded
  Qwen3.6 answer with citations), pages, emergency.
- `main.py` — middleware (CSP, nosniff, X-Frame-Options DENY, no-referrer,
  permissions), id-only request logging, rate-limit handler, 401→login redirect.

### 4. Features — each verified against the real course models
- **Upload + extraction:** multipart upload → pymupdf page render → Qwen3.6 vision →
  structured JSON (type/date/provider/key_values/medications/diagnoses) → user review
  screen → confirm gates RAG/search. Real result: BP 118/76, HR 72, WBC 6.1, A1c 5.3%,
  LDL 101 mg/dL, Amoxicillin 500 mg extracted from synthetic PDFs.
- **RAG chat:** confirmed records chunked (~900 chars), embedded with Nemotron (2048-d,
  normalized), cosine retrieval over **only the user's own chunks**, Qwen3.6 answers
  with `[n]` citations + clickable source chips; refuses to answer from nothing.
- **Explainer:** any confirmed record → plain-language summary + "questions to ask your
  doctor" + repeat disclaimer.
- **Timeline/dashboard:** health-timeline stream, per-record view/download/delete,
  pending-review queue, storage stat.

### 5. LLM integration debugging (worth recording for the team)
- Embeddings endpoint: course server exposes **`/v1/embeddings`** (OpenAI shape), not
  `/v2/embed` as assumed; model id is **`nvidia/Nemotron-3-Embed-1B-BF16`** (prefix
  required).
- Vision model id is **`cyankiwi/Qwen3.6-35B-A3B-AWQ-4bit`** (prefix required).
- `enable_thinking: False` chat_template_kwargs passed for the vision model.
- Chat moved from DeepSeek on :9000 to Qwen3.6 on :9001 (#4): the course reserves
  :9000 for its Hermes agent, so the app never calls it.
- `.env` is loaded explicitly (dotenv) so direct uvicorn ≠ `uv run` behaves the same.

### 6. Emergency card + lock-screen flow (Salux-inspired)
- Signed expiring QR: token = HMAC(secret, uid+expiry), 24h TTL, zero PHI in the QR;
  public read-only `/e/{token}` card (audit-logged view), invalid/expired page;
  owner rotates by regenerating.
- Lock-screen view (phone-ratio dark card), **iPhone/Android wallpaper generator**
  (1290×2796 / 1080×2400 via Pillow, clock zone kept clear, home-indicator safe —
  verified by render inspection), **QR-only view + square/tall PNGs** (no wallpaper
  replacement), native **Medical ID / Safety & emergency** setup guide (the only true
  OS lock-screen slot; apps cannot write to the OS lock screen).

### 7. QA discipline
- 12 pytest tests: auth (signup dup/weak pw, csrf, protected pages), upload security
  (401, bad ext, magic-byte mismatch, cross-user isolation, delete), chat (empty +
  grounded + citations), emergency (link flow, tamper/expiry, QR PNGs, wallpapers).
- Vision-based UI review loop: rendered every page/deck slide and inspected screenshots
  (caught + fixed raw-markdown rendering in chat/explain, wallpaper clock-zone
  collision, empty-heading/layout issues).
- QR content **decoded with a real scanner** to confirm it encodes the public tunnel URL.

### 8. Demo & ops
- 10-slide demo deck (`demo/VisitReady_Demo_Deck.pptx`) built + layout-inspected.
- Seed system: env-configurable (`SEED_EMAIL/PASSWORD/NAME`) → `demo@…` and
  `guest@…` accounts with synthetic records + filled emergency cards.
- Ops: uvicorn on 0.0.0.0, Cloudflare tunnel for the shareable link,
  `VR_PUBLIC_BASE_URL` so QRs/wallpapers resolve publicly, on-call restarts, port
  collision diagnosis, server-under-running-DB pitfall documented by fixing it.

### 9. Repo hygiene
- Caught and **amended out a `.env` commit** (API keys) before any push — verified
  `.env`/`data/` untracked in the pushed history; PUSHING.md checklist.
- Pushed `main` to `BenjaminEinhorn/Final-Project` (HTTP 400 fixed via
  `http.postBuffer` + HTTP/1.1).

---

## Part 2 — Task board (assignment draft — reshuffle freely)

Deadline plan: **finish stretch code by week 1, wrap submission assets by week 2.**

### ⭐ P0 — shared / everyone
- [ ] **T0 (all):** review `README.md` + run the app once (commands in README).
- [ ] **T0 (all):** confirm task assignments below; leaves are fine as long as
      owners announce swaps here.

### Task 1 — Deploy to a real host  → **Benjamin Einhorn** (repo owner; has the keys)
- Status: ⏳ in progress.
- Deliverable: app reachable at a stable URL (fly.io/Railway/class VM); HTTPS +
  `VR_SECURE_COOKIES=true`; env vars set: `VR_MASTER_KEY` (keep a backup copy; losing it makes
  every stored file unreadable), `VR_SECRET_KEY` and the course API keys in the host
  secret store; restart policy.
- Acceptance: clean signup → upload → chat works from a phone on a different network;
  PDF render path confirmed working server-side (pymupdf).
- Deps: none (repo is pushable).

### Task 2 — Visit-prep brief (stretch feature) → **Luis Alvarez**
- Status: ✅ done (#1; demo-data fix in #6).
- Deliverable: on any confirmed record (or "prepare" flow): pick provider type + reason
  for visit → LLM generates one-page brief (relevant history, current meds, recent
  results, suggested questions) — reuse `llm.chat()` + existing extracted data; UI
  entry from dashboard/timeline; print/share.
- Acceptance: 2 new tests; brief answers cite the records it uses; disclaimer present.
- Deps: read `app/llm.py`, `app/routes/records.py` first (patterns to reuse).

### Task 3 — Timeline filters + key-value highlights → **Jacob Appel**
- Status: ✅ done (#2; CSV/PDF search in #7).
- Deliverable: timeline search + filter by type/date; highlight extracted key_values
  on each entry (data already in `record.extracted_json['key_values']`).
- Acceptance: filtering is URL-shareable (`/timeline?type=lab`); 2 new tests.
- Deps: none.

### Task 4 — At-rest encryption + security review → **Vicente Sutil** (security owner)
- Status: ✅ done (#3; key-handling hardening in #4).
- Deliverable: per-user envelope-key encryption for uploaded files (recommend
  `cryptography.Fernet`, key wrapped by a master key from env); migration + back-compat
  read path; update SECURITY.md threat model; re-run full test suite.
- Acceptance: stored files are ciphertext (verify bytes), downloads still work for
  old+new records, 12+ tests green, SECURITY.md updated.
- Deps: read `app/storage.py` + `SECURITY.md` first.

### Task 5 — Submission pack: deck refresh + clean demo + final docs → **Jose Gonzalez**
- Status: ⏳ in progress. Done: deck chat model fixed (#9), demo data reseeded with
  encrypted files, this file updated, README reviewed (#5).
- Deliverable: refresh `demo/VisitReady_Demo_Deck.pptx` with emergency-card +
  lock-screen slides; reseed a clean submission DB (no stray test uploads); optional
  screencast of the demo script; confirmation pass over proposal ↔ app consistency.
- Acceptance: deck renders clean (no overflow), demo account shows only intentional
  seeded data, README matches final state.
- Deps: Task 2/3 UI may add screenshots — coordinate ordering.

### Integration / sequencing (proposal convention → keep)
- Merge order: Task 3 (isolated UI) → Task 2 (reuses chat) → Task 4 (touches storage)
  → Task 1 last if it changes env/headers. Use branches + PRs; no direct pushes to
  `main` from now on.

### First meeting check
- Assign PR reviewer rotation; decide TTL policy (24h default) stays for the emergency
  card; confirm demo host by (date).
