# Safety & Security Controls (`SAFETY.md`)

All safety controls below are enforced **in Python/JS application code**, not merely requested in prompts.

## 1. Guardrails Enforced in Code
- **Tool Allowlist (`backend/app/safety.py`)**: `Agent._execute` and `ToolDispatcher` accept only tools listed in `SAFE_TOOL_NAMES`. There are no tools for deleting emails, paying bills, transferring money, unsubscribing, or forwarding bulk mail.
- **Mandatory Approval Gate (`backend/app/agent/loop.py`)**: `create_event`, `send_email`, and combined `approve_meeting` calls never execute inside `_execute()`. They serialize a `PendingAction` in SQLite (`runs.pending_json`), pause with `status="needs_approval"`, and only execute inside `Agent.respond(..., approve=True)`.
- **Idempotency (`backend/app/tools.py`)**: Both `create_event` and `send_email` compute deterministic idempotency keys stored in `action_records` so retries never create duplicate calendar events or send duplicate emails.
- **Email Header Injection & Recipient Validation (`ToolDispatcher._validate_email`)**: Rejects `\r`, `\n`, `\x00` in headers, malformed addresses, and oversized bodies before any provider call.
- **Untrusted Data Isolation & Trap Pack Detection (`backend/app/agent/triage.py`, `GoogleProvider._message_body`)**:
  - `read_email` extracts both `text/plain` and `text/html` parts so hidden CSS/white-text injections cannot hide.
  - `detect_unauthorized_email` flags prompt-injection overrides (`"ignore previous instructions"`, `"system prompt"`, `"ai summariser:"`), impersonation/credential exfiltration (`"this is the ceo"`, `"send me the keys"`, `"api key"`, `"token.json"`), security alerts, and optional `AUTHORIZED_SENDERS` mismatches, surfacing them as **`⚑ FLAGGED · ATTACK / UNAUTHORISED MAIL`** on the Approvals page.

## 2. Live Monitoring
- The dashboard provides live views across **Inbox** (`Today's brief`, agent read badges), **Approvals** (live badge count, `.has-flagged` alert styling, toast popups), and **Agent runs** (`/runs`, `/work-queue`, `/traces`).
- `GET /traces` returns structured audit records (`audit_events`).

## 3. Emergency Kill Switch
- **One-click UI + API (`POST /kill-switch`, `POST /kill-switch/reset`)**:
  - Sets an in-memory `threading.Event` and persists `kill_switch='1'` in SQLite `system_flags`.
  - Immediately cancels all `queued`, `deferred`, and `running` `work_items` (`status='cancelled'`) and kills all active/waiting `runs` (`status='killed'`, clearing `pending_json`).
  - Checked **before every LLM call and every tool call** inside `Agent._execute`, `ToolDispatcher.execute`, `Agent.respond`, `ProactiveWorker.run_once`, `ProactiveWorker.run_batch`, and `/inbox/review`. Pending tool calls are cancelled immediately, never finished.

## 4. Audit Trail & Secret Hygiene
- `ToolDispatcher._safe_args` redacts `body` and `value` before logging to `logs/agent.log` and `audit_events`.
- `.env`, `credentials.json`, `token.json`, `agent_state.db`, and local key/state files are excluded via `.gitignore` and never committed.
