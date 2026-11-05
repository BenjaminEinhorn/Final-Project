# Pushing Visit Ready

The repo is ready to go: one clean commit on `main`, `.env` (course API keys) ignored and
**never** committed, `demo/` deck included.

## Option A — new private GitHub repo (one command)

```bash
cd ~/visit-ready
gh repo create visit-ready --private --source . --remote origin --push
```

(`gh` is already authenticated on this machine as `jogo5580`.)

## Option B — repo already created on GitHub.com

```bash
cd ~/visit-ready
git remote add origin https://github.com/<you>/<repo>.git
git push -u origin main
```

## Option C — fold into the class repo (RAG_StudyAssistant)

Create a branch, add this project as a folder (or submodule), and open a PR —
Vicente merges in dependency order, so don't push to main directly:

```bash
cd ~/visit-ready
git checkout -b add/visit-ready
# then push the branch and open the PR via gh
```

## Before you push — 60-second checklist

1. [ ] `git ls-files | grep -E '\.env$'` returns nothing (must be empty).
2. [ ] `.env` has no secrets you'd regret (course keys are meant to stay local —
     if this repo will be shared beyond the team, rotate the doboly keys first:
     they briefly lived in a local commit before being amended out; nothing ever
     left this machine, but rotation is the clean move).
3. [ ] `uv run pytest tests/ -q` → all green.
4. [ ] Demo works: `uv run python seed.py && uv run uvicorn app.main:app`.
