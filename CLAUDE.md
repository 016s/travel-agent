# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Voyage · 行程助理: a travel assistant that plans China-domestic itineraries only, but also answers general questions with web search (ADR-0007) (FastAPI + LangGraph backend, React 19 + Vite + TypeScript frontend; dark theme only). Code comments, docs, prompts and UI text are in Chinese; follow that when editing.

## Python environment

All Python work in this repo (running the backend, pytest, installing packages, one-off scripts) MUST use the conda env `travel-agent` (Python 3.12). Never use the system `python`/`python3` (on this machine `python3` is a Windows Store stub that does nothing), `uv run`, or the `base` / other conda envs.

- Interpreter: `D:/software/miniconda/envs/travel-agent/python.exe` (same env as `/d/software/miniconda/envs/travel-agent/`). Call it directly, e.g. `<that path> -m pytest` or `<that path> -m uvicorn app.main:app --reload --port 8000`, run from `backend/`.
- Avoid `conda run`; it crashes on this machine. Use the interpreter path above, or `conda activate travel-agent` in an interactive shell.
- Install packages with `<that path> -m pip install ...`, and record every dependency in `backend/environment.yml`, the only dependency manifest (there is no `pyproject.toml` or `uv.lock`; pytest config lives in `backend/pytest.ini`).
- The backend loads `backend/.env` itself. There is no `.env.example` for the backend; do not recreate it. Never read or print `.env` contents (it holds API keys).

## Commands

Backend (run from `backend/`, with the interpreter above as `$PY`):

- Dev server: `$PY -m uvicorn app.main:app --reload --port 8000` (health check: `/api/health`)
- All tests: `$PY -m pytest`; one file / one test: `$PY -m pytest tests/test_chat_api.py` / `$PY -m pytest tests/test_chat_api.py::test_name`
- Smoke tests against the real services (skip with a notice when the key is missing): `$PY -m smoke.deepseek`, `smoke.weather_mcp`, `smoke.tencent_map`, `smoke.web_search`, `smoke.save_note`, `smoke.sync`
- LangGraph Studio: `langgraph dev` from the **repo root** (reads `langgraph.json`, entry `backend/studio.py`; every run spends real model/map quota)

Frontend (run from `frontend/`): `npm run dev` (port 5173), `npm test` (vitest run), `npx vitest run src/Chat.test.tsx` (single file), `npm run lint` (oxlint), `npm run build` (`tsc -b` + vite build).

`bash scripts/setup-keys.sh` is the interactive wizard that writes `backend/.env`.

## Architecture

Read `README.md` (setup, env vars, map quotas), `GLOSSARY.md` and the relevant `docs/adr/` before changing behaviour; ADRs record why things are the way they are (ADR-0002 graph runtime, 0003 long conversations, 0004 ChatDeepSeek, 0005 sync/notes, 0006 Tencent map, 0007 general-purpose assistant, 0008 travel legs, 0009 Meituan and place links). Use the glossary's terms (行程草稿, 条目, 用户改过, 待更新, 同步, 偏好笔记, 明说/推测, 来源, 未确认, 估算) and avoid the synonyms it lists under _Avoid_. User-visible changes go in `CHANGELOG.md` under 未发布.

### Request flow (backend/app)

`main.py` `POST /api/chat` → `agent.run_agent` → compiled LangGraph `GRAPH` → SSE events (`conversation`, `delta`, `tool`, `itinerary`, `note`, `synced`, `error`, `done`) consumed by `frontend/src/Chat.tsx` through `sse.ts`.

- **Graph shape (`agent.py`)**: `START → model ⇄ tools → END` for normal messages; `START → sync` for the 「同步」 short path (one or two model calls, no lookup tools), which can detour through `refresh` into the model/tools loop to re-query routes. Lookup tools are limited to `MAX_LOOKUP_ROUNDS` (6) rounds, then only `update_itinerary` is offered. `run_agent` merges `stream_mode="messages"` (text) and `"custom"` (tool activity, itinerary updates, notes) into one ordered event stream.
- **Dependencies are optional.** `main.py` `get_chat_model / get_map_provider / get_weather_provider / get_web_search` return `None` when keys are missing; `AgentContext` then omits those tools (`_offered_tools`) and `_system_prompt` adds an "unavailable" notice so the model doesn't invent data. Weather = 天气通 MCP primary with Tencent weather fallback. Web search piggybacks on the DeepSeek base URL/key.
- **Server does not trust the model's itinerary.** `tools.submit_itinerary` post-processes `update_itinerary` args using the helpers in `itinerary.py` (`with_weather`, `with_verified_travel`, `with_checked_legs`, `with_user_marks`, `with_travel_kept`, `with_verified_facts`, `without_map_claims`…) against facts gathered this turn (`TurnFacts` in graph state): weather/travel minutes without a lookup behind them are stripped, verified `facts` and user-edited items are preserved. Each item's `travel` leg (from_place → to_place, the next item in the day) is checked first and only then are the user's hand-filled legs restored over it — that order is what keeps the user's data from being lost (ADR-0008); items in a day are always strictly sorted morning→afternoon→evening by `ItineraryDay`. When adding fields or tools, keep this verify-don't-transcribe pattern.
- **Place links** (`ItineraryItem.links`, ADR-0009): `with_verified_links` only keeps URLs that `search_meituan` / `web_search` actually returned this turn (`TurnFacts.links`, `TurnFacts.sources`); the site name is derived from the URL, never from the model. `meituan.py` talks to the Meituan Skill endpoint over plain HTTP (no npm package) and strips images, keeping links only. Tests default Meituan to off in `conftest.py` so they never read `backend/.env` or hit the network.
- **Lookups in one round run concurrently** in the `tools` node (ADR-0011): classify calls in order → `asyncio.gather` the external lookups (max `MAX_PARALLEL_LOOKUPS`, Meituan max `MAX_PARALLEL_MEITUAN`) → then handle `save_note` / `update_itinerary` in the original order, so a submit always sees every fact gathered that round. `TencentMapProvider` spaces its own requests, so concurrency doesn't hit the per-second map limit. **Source links are matched by page, not by string** (`websearch.find_source` / `link_key`; search results carry a trailing `#1` the model drops) but still only against pages searched this turn. Tool failures degrade to text returned to the model, never exceptions. A new lookup tool needs: a `ToolSpec` in its module, an entry in `_offered_tools`, execution in `tools.external_tool`, and a mention in `SYSTEM_PROMPT`/tests.
- **Conversation state lives outside the graph.** No LangGraph checkpointer: the frontend sends full history each turn, `store.ConversationStore` (SQLite, `TRAVEL_DB_PATH`) persists messages/itinerary/notes, and `trim_history` caps what the model sees (50k chars). The store tracks both the saved itinerary and the one the agent last *knew* (`agent_itinerary` / `mark_informed`); the diff between them drives sync and 自动同步 in `chat`.
- `llm/` wraps `ChatDeepSeek` (DeepSeek only); `maps.py` is the Tencent map client (with per-key concurrency batching for the distance matrix); `studio.py` calls `build_graph(context_factory=…)` so Studio builds the same dependencies per node (no notes there).

### Tests

`backend/tests` are API-level tests that drive `app` with `dependency_overrides`; `conftest.py` autouse fixture pre-configures fake map/weather so results don't depend on the developer's `.env`. `fakes.py` (`ScriptedChatModel`, `FakeWeather`) and `tencent_fakes.py` replace the model and Tencent HTTP — default pytest never touches the network. Frontend tests are vitest + Testing Library next to the sources (`*.test.ts(x)`), jsdom environment.

### Frontend (frontend/src)

Plain React state, no router or state library: `App.tsx` (three-column layout, active-conversation restore from localStorage), `Chat.tsx` (SSE chat, sync handling), `ItineraryPanel.tsx` + `itineraryEdit.ts` (direct editing, produces the 用户改过/待更新 marks), `NotesPanel.tsx`, `exportMarkdown.ts` / `exportActions.ts` (Markdown and PDF export; PDF is rendered by backend `pdf_export.py` with the embedded font subset in `app/fonts/`). Backend URL comes from `VITE_API_BASE_URL`.

## Agent skills

### Issue tracker

Issues are tracked in GitHub Issues (016s/travel-agent) via the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Default five-label vocabulary (needs-triage, needs-info, ready-for-agent, ready-for-human, wontfix). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `GLOSSARY.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.
