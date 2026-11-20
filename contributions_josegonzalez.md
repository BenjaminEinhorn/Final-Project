# Contributions & Lessons Learned

**Project:** Visit Ready — Personal Health Records App  
**Course:** MBAX 6418 — Track B / Task 2 Prep-Brief Feature  

---

## App Demo — Flow & Features

```
Dashboard/Timeline → "Prepare for a visit" 
   → pick provider type (e.g. Cardiology) + reason (e.g. "Follow-up on cholesterol")
   → Generate brief (instant)
```

| Section | Content |
|---|---|
| Relevant history | Patient diagnoses pulled from confirmed records, cited `[N]` |
| Current medications | Verified med list, dosages, frequencies — each cites source record |
| Recent results | Lab values, imaging summaries — sorted by date, cited `[N]` |
| Suggested questions | Condition-specific prompts tailored to the visit reason |

Every bullet carries a citation `[2]`, `[7]` etc. A **"Records used"** list at the bottom links back to each source record. Disclaimer always shown. Print/Save PDF button prints only the brief (not the nav chrome).

---

## Software / Model Stack

| Layer | Tech | Notes |
|---|---|---|
| LLM backend | `llm.chat()` → DeepSeek-V4-Flash (course endpoint, port :9000) | Reuses existing chat model; no new endpoints added |
| Data scope | Confirmed records only | Extracted fields (meds, diagnoses, lab values) — nothing external |
| Offline mode | No API key required | Brief generates straight from extracted structured data; identical UX |
| Frontend | Streamlit dashboard | Provider-type selector + reason text input → one-click generation |

---

## Build Process

| Step | Detail |
|---|---|
| **Agent** | Claude (Opus 5.5) running as coding agent on Mac |
| **Repo workflow** | Feature branch → PR → merge to `main` |
| **Test coverage (Task 2)** | 2 new tests written before merging |
| | • Input validation + auth guard |
| | • Brief cites *only* user's own records + includes mandatory disclaimer |

### Bugs Found During Testing

1. **Record-edit persistence** — Confirming a record didn't save edited meds/diagnoses. JSON was mutated in place; DB never received the commit. **Fixed in 1 line.** Benefits emergency card + timeline flows too.
2. **Signup rate limit** — Integration tests share one client IP → hit 10/min ceiling. **Resolved** by resetting limiter in test fixture (`test_reset_signup_limiter`).

### Code Review

Jacob reviewed and test-merged #1 + #2 together: zero conflicts, **16/16 tests green**. Applied his fix (timeline button stays visible when a filter matches nothing).

---

## Contributions Summary

| Contributor | Deliverable |
|---|---|
| **Luis** | Visit-prep brief feature (Task 2), record-confirmation bug fix, tests, PR review fixes |

---

## Lessons Learned & Limitations

### Learnings

- Writing tests first found a real bug the UI never showed during manual use. Worth doing early — catches silent failures before demos.

### Open Limitations

1. **Offline-only testing** — The brief works entirely on extracted structured data. Needs one check with the real DeepSeek-V4-Flash endpoint before live demos.
2. **No relevance ranking** — Uses up to 12 most recent records but doesn't rank them against the selected visit reason. Cosine similarity over diagnosis/med embeddings would address this quickly.
3. **Not medical advice** — Synthetic/demo data only. Any public-facing demo requires HIPAA-compliant data handling.

---

*Disclaimer: This report covers synthetic-data development work only. Not medical advice.*
