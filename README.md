# Visit Ready

**Class research prototype (MBAX 6418)** — a personal health-records app where patients
upload scattered medical documents and an AI assistant turns them into one organized,
understandable health history.

- **Upload & extraction (MVP):** upload a PDF/photo/scan; a vision LLM extracts structured
  fields (type, date, provider, lab values, medications, diagnoses) for you to review and confirm.
- **Ask your records (RAG chat, MVP):** questions are answered strictly from your own
  confirmed records, with citations to the source document.
- **Explain in plain language (MVP):** one click turns any record into an easy summary
  plus questions to ask your doctor.
- **Health timeline & search:** confirmed records in one stream. Search names, providers,
  notes, medications, diagnoses and lab values; filter by record type and date; matching lab
  values are highlighted. Every filtered view is a shareable link, e.g. `/timeline?type=lab`
  or `/timeline?q=a1c&from=2026-09-01`.

> ⚠️ Research use only. Synthetic data only — never upload real patient data.
> The app does not give medical advice.

## Quick start

```bash
uv sync                 # install dependencies
cp .env.example .env    # add your course API keys
uv run python seed.py   # creates three synthetic patient collections under one demo account
uv run uvicorn app.main:app --port 8000
```

Open http://127.0.0.1:8000 — demo login: `demo@visitready.local` / `demo-pass-123`.

Use the Patient ID dropdown to switch collections. The first patient has a Synthea
lab CSV and five companion PDFs. Each additional patient has a lab CSV and two
dated PDFs. Under Understand Your Records, ask whether the first patient's CSV and PDF agree
on the April 22, 2024 HbA1c result. The PDF contains a deliberate transcription mismatch.

Find a Specific Detail searches the selected patient's indexed PDF passages, CSV rows,
and reviewed extraction text. It combines keyword ranking with exact FAISS cosine search
over the selected patient's embeddings, then uses the
course reranker when `LLM_RERANK_API_KEY` and `VR_RERANK_ENABLED=true` are set.
Set `LLM_EMBED_API_KEY` before seeding for course embeddings. The demo stores
vectors in SQLite and falls back to local hashed vectors when no embedding key is set.

No course keys? The app degrades to an offline mock mode so the flows still work
(responses are marked `[offline mode]`).

## Architecture

```
app/
  main.py        FastAPI app, security headers, rate limits, logging (ids only)
  config.py      env-driven configuration (dotenv)
  db.py          SQLAlchemy: users, records, chunks, audit log
  security.py    Argon2id passwords, signed HttpOnly sessions, CSRF, rate limiting
  storage.py     per-user isolated storage, magic-byte sniffing, 10 MB cap
  llm.py         OpenAI-compatible clients for the course servers (chat/vision/embed/rerank)
  routes/        auth, records (upload→extract→confirm), chat, pages
  templates/     Jinja2 + Tailwind (CSP-safe: no inline scripts)
tests/           pytest suite (hermetic: temp DB + mock LLM)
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

## Project status

MVP complete: auth, upload → AI extraction → review/confirm, grounded RAG chat with
citations, plain-language explainer, timeline/dashboard UI, security hardening,
synthetic seed data. Stretch goals (documented in the proposal): timeline search and
filters (done), visit-prep brief.

See [SECURITY.md](./SECURITY.md) for the privacy & security posture.
