# Architecture & Agent Spec (`AGENT.md`)

- **Project**: Chief of Staff (`chief.`)
- **Agentware 2026 Track**: Inbox & Calendar

## Models Used

| Mode | Provider | Model | Purpose |
|---|---|---|---|
| Default (`LLM_PROVIDER=groq`) | Groq Chat Completions (`/openai/v1/chat/completions`) | `openai/gpt-oss-120b` | Tool calling, planning, ambiguous email triage, and Groq `browser_search` |
| Optional Local (`LLM_PROVIDER=ollama`) | Local Ollama (`/api/chat`) | `qwen3:4b` | Local offline-model fallback |
| Sandbox / Tests (`DryRunLLM` / `GOOGLE_PROVIDER=false`) | In-process deterministic + mock provider | None (0 API cost) | Stranger/judge verification without external keys |

## Architecture

1. **API & Dashboard (`backend/app/main.py`, `frontend/`)**:
   - FastAPI backend serving a single-page dashboard (`Inbox`, `Calendar`, `Approvals`, `Agent runs`, `Tasks`) with a topbar **Kill Switch** (`POST /kill-switch`).
   - Protected by `X-API-Token` (`API_TOKEN` in `.env`) and per-client rate limiting (`API_RATE_LIMIT_PER_MINUTE`).
2. **Durable Agent Loop (`backend/app/agent/loop.py`, `backend/app/agent/state.py`)**:
   - Planner -> Executor -> Verifier persisted in SQLite (`agent_state.db`: `runs`, `work_items`, `memories`, `action_records`, `email_summaries`, `system_flags`, `audit_events`).
   - Survives restarts without losing pending approvals, clarifications, or idempotency records.
3. **Inbox Triage & Routing (`backend/app/agent/triage.py`, `backend/app/agent/worker.py`)**:
   - Clicking **Review my inbox** (`POST /inbox/review`) or running CLI/background polling reads up to the latest 5 Primary inbox emails (deduplicated by `review_email:<id>`).
   - Routes each email into:
     - **Flagged attack / unauthorised** (`flag_unauthorized` -> Approvals red alert card + toast notification)
     - **Meeting / calendar event** (parses dates, week names, typos, time ranges, defaults missing date to next following day -> checks calendar `is_free` -> pauses on Approvals with editable reply)
     - **Needs reply** (`request_reply` -> asks user on Approvals, sends reply automatically on submit)
     - **Promo / newsletter** (skipped deterministically with 0 LLM tokens)
4. **Providers (`backend/app/providers/`)**:
   - `GoogleProvider`: Gmail (`gmail.modify`) & Google Calendar (`calendar`), with thread locks and `15s` unread cache.
   - `FakeProvider`: Full in-memory Gmail & Calendar sandbox for tests and `--dry-run`.

## Tools & Scoped Permissions (`backend/app/tools.py`, `backend/app/safety.py`)

| Tool | Risk Level | Gate Enforced in Code |
|---|---|---|
| `list_unread_emails`, `read_email` | Read-only | Marks read and tags email body as untrusted data |
| `get_events`, `check_free`, `find_free_slots` | Read-only | Cannot mutate calendar |
| `create_draft_reply` | Draft only | Saves Gmail draft without sending |
| `create_event`, `send_email` | External write | **Paused in code** until explicit user approval (`needs_approval`); idempotent |
| `ask_user`, `request_reply` | Needs user | Pauses run cleanly in `needs_answer` |
| `flag_unauthorized` | Security alert | Surfaces attack/unauthorized mail on Approvals page |
| `add_task`, `list_tasks`, `complete_task`, `remember`, `recall`, `web_search` | Local / research | Validated against `SAFE_TOOL_NAMES` |

*No delete-email, payment, wire-transfer, or auto-forward tool exists in `SAFE_TOOL_NAMES`.*

## Traces & Monitoring

- Every run, tool call, pause, kill-switch event, and completion writes a sanitized JSON record to `audit_events` (exposed via `GET /traces`) and `logs/agent.log` (bodies and secrets redacted).
- A real sanitized Trap Pack & workflow trace is checked into `traces/trap_pack_trace.jsonl`.
