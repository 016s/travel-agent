## Python environment

All Python work in this repo (running the backend, pytest, installing packages, one-off scripts) MUST use the conda env `travel-agent` (Python 3.12). Never use the system `python`/`python3` (on this machine `python3` is a Windows Store stub that does nothing), `uv run`, or the `base` / other conda envs.

- Interpreter: `D:/software/miniconda/envs/travel-agent/python.exe` (same env as `/d/software/miniconda/envs/travel-agent/`). Call it directly, e.g. `<that path> -m pytest` or `<that path> -m uvicorn app.main:app --reload --port 8000`, run from `backend/`.
- Avoid `conda run`; it crashes on this machine. Use the interpreter path above, or `conda activate travel-agent` in an interactive shell.
- Install packages with `<that path> -m pip install ...`, and record every dependency in `backend/environment.yml`, the only dependency manifest (there is no `pyproject.toml` or `uv.lock`; pytest config lives in `backend/pytest.ini`).
- The backend loads `backend/.env` itself. There is no `.env.example` for the backend; do not recreate it. Never read or print `.env` contents (it holds API keys).

## Agent skills

### Issue tracker

Issues are tracked in GitHub Issues (016s/travel-agent) via the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Default five-label vocabulary (needs-triage, needs-info, ready-for-agent, ready-for-human, wontfix). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `GLOSSARY.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.
