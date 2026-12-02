# Visit Ready

**Class research prototype (MBAX 6418)** — a personal health-records app where patients
upload scattered medical documents and an AI assistant turns them into one organized,
understandable health history.

- **Upload & extraction:** upload a PDF, photo or lab CSV; a vision LLM extracts structured
  fields (type, date, provider, lab values, medications, diagnoses) for you to review and confirm.
- **Family members:** keep separate record collections for several people under one account
  and switch between them with the Family Member selector.
- **Understand your records:** ask questions across all confirmed records (answers cite the
  source document), find a specific detail with hybrid search, or get a plain-language
  summary of one record with questions to ask your care team.
- **Prepare for a visit:** pick a provider type and a reason; get a one-page brief built
  from your confirmed records, with numbered citations.
- **Health timeline & search:** confirmed records in one stream. Search names, providers,
  notes, medications, diagnoses, lab values (extracted fields and lab CSV rows) and PDF text;
  filter by record type and date; matching lab values are highlighted. Every filtered view is a shareable link, e.g.
  `/timeline?type=lab` or `/timeline?q=a1c&from=2026-09-01`.
- **About you, emergency card:** optional self-reported context the assistant can use, and a
  printable emergency card with a QR code and a lock-screen wallpaper.
- **Files encrypted at rest:** every upload is encrypted on disk with a per-user key.

> ⚠️ Research use only. Synthetic data only — never upload real patient data.
> The app does not give medical advice.

## Requirements

- **uv**, the Python package manager. It also installs the right Python (3.11) for you.
  Install it once, then open a new terminal:
  - macOS / Linux: `curl -LsSf https://astral.sh/uv/install.sh | sh` (or `brew install uv`)
  - Windows (PowerShell): `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`
- **git**, and access to this repository (it is private).
- Optional: the course API key, to use the real AI models (see [Course API keys](#course-api-keys)).
  Without it the app runs in offline mode.

## Quick start

```bash
git clone https://github.com/BenjaminEinhorn/Final-Project.git
cd Final-Project
uv sync                 # install dependencies (first run downloads Python 3.11)
cp .env.example .env    # optional: paste the course API key into it (next section)
uv run python seed.py   # creates the demo account with three synthetic family members
uv run uvicorn app.main:app --port 8000
```

Open http://127.0.0.1:8000 and sign in with the demo account:
`demo@visitready.local` / `demo-pass-123`. Stop the server with Ctrl+C.

**No course key?** Skip the `cp` line, or leave the keys empty. Everything still runs in an
offline mock mode, and AI answers are marked `[offline mode]`.

**Warnings you can ignore:** a `FutureWarning` about the `fitz` API (from the PDF library)
on every command; on your own computer, `VR_MASTER_KEY is not set: using the local
development key` (expected locally; see [Running on a server](#running-on-a-server-https));
and, with newer versions of uv, a warning that `build_system.requires` does not contain your
uv version.

## Course API keys

The instructor's course endpoint list gives one API key for the course servers. Put that
same key in each of these lines of `.env`:

```
LLM_CHAT_API_KEY=<course key>
LLM_VISION_API_KEY=<course key>
LLM_EMBED_API_KEY=<course key>
LLM_RERANK_API_KEY=<course key>
```

- `LLM_OCR_API_KEY` is not used by the app yet; you can leave it empty.
- To turn on the course reranker for "Find a specific detail", also uncomment
  `VR_RERANK_ENABLED=true` in `.env`.
- The server URLs and models already default to the course servers; you don't need to set them.
- Set the keys **before** running `seed.py` so the demo uses the course embeddings. If you
  seeded without keys, add them and run `uv run python seed.py` again: it upgrades the
  embeddings without duplicating records.
- `.env` is gitignored. Never commit it or paste the key anywhere else.

## Running on a server (HTTPS)

On your own computer you don't need any of this. For a shared or hosted deployment, set
these in the host's environment or secret store (not in a committed file):

- `VR_SECURE_COOKIES=true`, so session cookies are only sent over HTTPS.
- `VR_MASTER_KEY`, the key that protects every user's file-encryption key. With
  `VR_SECURE_COOKIES=true` the app **refuses to start** without it and prints how to make one:

  ```bash
  uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
  ```

  Keep a copy outside the `data/` folder and reuse the same key on every restart and
  redeploy. **If the key is lost, every stored file becomes unreadable.**
- `VR_SECRET_KEY`, a long random value that signs session cookies.

Locally, when `VR_MASTER_KEY` is unset, the app creates a development key in
`data/master_key` (readable only by you) and logs a warning on every start. See
[SECURITY.md](./SECURITY.md) for details.

## Demo walkthrough

**About the demo data:** every demo record is synthetic (generated with Synthea) and comes
from the `demo/` folder. `seed.py` stores the records as already confirmed, with the files
encrypted on disk, and skips vision extraction: their lab values come from the CSV rows and
the PDF text, which the chat, "Find a specific detail" and the visit brief use. Running
`seed.py` again doesn't duplicate records. If your `data/` folder was created before file
encryption was added, run `uv run python scripts/encrypt_existing_files.py` (see
[SECURITY.md](./SECURITY.md)).

After signing in with the demo account:

1. **Family Member selector** (left sidebar): switch between *Family Member 1, 2 and 3*.
   Family Member 1 has a Synthea lab CSV and five companion PDFs; the others have a lab CSV
   and two dated PDFs. Rename them under **Family Members**.
2. **Understand your records → Ask across your records:** with Family Member 1 selected, ask
   *"Do my lab CSV and PDF agree on the April 22, 2024 HbA1c result?"*. One PDF contains a
   deliberate transcription mismatch (6.1% vs 6.3% in the CSV), and the answer should flag it
   with citations to both files.
3. **Find a specific detail:** searches the selected family member's PDF passages, CSV rows
   and reviewed extraction text. It combines keyword ranking (BM25) with FAISS cosine search
   over the embeddings, then uses the course reranker when it is enabled.
4. **Summarize one record:** pick a file for a plain-language overview.
5. **Prepare for a visit:** choose a provider type and a reason to get a cited one-page brief.
6. **Upload a record** (Dashboard): try one of the synthetic PDFs in
   `demo/synthea_patient_pdfs/`. Review the extracted fields and confirm. The lab values
   you confirm become searchable in the Health timeline, where matches are highlighted.
7. **Health timeline, About you, Emergency card, Tech explanation:** the remaining menu
   sections. Tech explanation describes how answers are built.

## Architecture

```
app/
  main.py             FastAPI app, security headers, rate limits, logging (ids only)
  config.py           env-driven configuration (dotenv)
  db.py               SQLAlchemy: users, family members, records, chunks, context, audit log
  security.py         Argon2id passwords, signed HttpOnly sessions, CSRF, rate limiting
  storage.py          per-user isolated storage, magic-byte sniffing, lab CSV checks, 10 MB cap
  encryption.py       per-user file keys wrapped by VR_MASTER_KEY (encryption at rest)
  llm.py              OpenAI-compatible clients for the course servers (chat/vision/embed/rerank)
  retrieval.py        indexing and hybrid search (BM25 + FAISS cosine + optional reranker)
  lab_evidence.py     matches CSV and PDF lab results; flags agreements and conflicts
  patients.py         family-member collections within one account
  patient_context.py  "About you" answers used as dated, self-reported context
  routes/             auth, records (upload→extract→confirm), chat, pages, visit_prep, emergency
  templates/          Jinja2 + Tailwind (CSP-safe: no inline scripts)
demo/                 synthetic Synthea records used by seed.py
scripts/              encrypt_existing_files.py (encrypts files stored before encryption)
seed.py               creates the demo account and its records
src/visit_ready/      packaging stub created by `uv init`; the app itself lives in app/
tests/                pytest suite (hermetic: temp DB + mock LLM)
```

## Course LLM endpoints (all OpenAI-compatible)

| Service | Endpoint | Model (default) |
| --- | --- | --- |
| Chat / explainer | `dobolyi.com:9001/v1/chat/completions` | `cyankiwi/Qwen3.6-35B-A3B-AWQ-4bit` |
| Vision extraction | `dobolyi.com:9001/v1/chat/completions` | `cyankiwi/Qwen3.6-35B-A3B-AWQ-4bit` |
| Embeddings | `dobolyi.com:9002/v1/embeddings` | `nvidia/Nemotron-3-Embed-1B-BF16` |
| Rerank (optional) | `dobolyi.com:9004/rerank` | `Qwen/Qwen3-VL-Reranker-2B` |

Port 9000 is reserved for the course's Hermes agent, so the app never calls it.

## Tests

```bash
uv run pytest tests/ -q
```

The tests never call the course servers, even if `.env` has keys.

## Project status

MVP complete: auth, upload → AI extraction → review/confirm, grounded RAG chat with
citations, plain-language explainer, timeline/dashboard UI, security hardening,
synthetic seed data. Stretch goals (documented in the proposal): timeline search and
filters (done), visit-prep brief (done). Added since: family members, hybrid search with
FAISS and a reranker, CSV/PDF lab reconciliation, About you context, emergency card with
QR and lock-screen wallpaper, tech explanation tab, and file encryption at rest.

See [SECURITY.md](./SECURITY.md) for the privacy & security posture.

## Emergency card

Open **Emergency card** (`/emergency`) to fill in the essentials an ER team needs
(name, blood type, allergies, emergency contact and preferred hospital). The card adds
your medications, conditions and most recent lab values from your confirmed records.
The app then gives you:

- a **QR code** that encodes a read-only link, not the card data itself. The link is
  HMAC-signed and expires after 24 hours;
- a **public read-only card** at `/e/<token>` that opens without a login and is
  audit-logged each time it is viewed;
- a **lock-screen view** and downloadable **wallpaper PNGs** (iPhone and Android sizes)
  with the QR in a clear area, plus QR-only PNGs and a print view;
- a short guide to the phone's built-in Medical ID, the only place an app's details
  can actually appear on the OS lock screen.

For a scannable QR during a demo, set `VR_PUBLIC_BASE_URL` to an address other devices
can reach (for example a tunnel URL); otherwise the link points at localhost.

## Source app and what we built ourselves

Our first design looked at **Salux**, an existing personal health-records app. The
project proposal (submitted Oct 14, 2026) included screenshots of three Salux web
screens: the dashboard, the records/timeline view, and the upload drop zone, with
their capture date and source URLs. We used them only as layout references.

Everything in this repository was written from scratch for this course, starting from
an empty repo. Visit Ready's AI features are our own: vision-model extraction with a
human review step, answers grounded only in your own records with citations, the
plain-language explainer, the visit-prep brief, timeline search and filters, and the
emergency card. All AI calls go to the course servers on dobolyi.com.

## AI tools used to build this app

| Team member | AI coding tools and models | Used for |
| --- | --- | --- |
| Jacob Appel | Claude Code (Claude Opus 5.5 and Claude Fable 5.2) | Timeline search, type/date filters, shareable filter links, lab-value highlighting and tests (Task 3); README updates; reviews of PRs #1, #7 and #11 |
| Luis Alvarez | Claude (Claude Opus 5.5) | Visit-prep brief (Task 2), record-confirmation bug fix, tests |
| Vicente Sutil | Claude desktop app + Claude Code (Claude Opus 5.5) | Encryption at rest (Task 4), conflict resolution and merges, fixes |
| Jose Gonzalez | Claude (Claude Opus 5.5) | MVP build, emergency card, demo deck |
| Benjamin Einhorn | Codex (Sol 6.2 Medium Reasoning) | Vector database for embeddings, hybrid search with reranking, family-member records, tech explanation tab |

Commits by Jacob, Luis and Vicente carry a `Co-Authored-By` tag so the history shows
where AI was used.
