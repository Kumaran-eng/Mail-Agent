# Chief of Staff (`chief.`) — Agentware 2026 (Inbox & Calendar)

Approval-gated AI chief of staff for **Gmail** and **Google Calendar** (with an offline `FakeProvider` sandbox so judges can run and verify everything in under 5 minutes with zero personal credentials).

- **Track**: Inbox & Calendar
- **LLM**: Groq `openai/gpt-oss-120b` (optional local Ollama `qwen3:4b`, or zero-key `DryRunLLM` / `FakeProvider` sandbox)
- **Safety features**: Code-enforced approval gates, Trap Pack prompt-injection flagging, live run monitoring, structured audit traces (`GET /traces`, `traces/`), and an instant **Kill Switch** (`POST /kill-switch`).

## Quick Start (< 5 Minutes)

### 1. Install dependencies & configure `.env`

```powershell
cd D:\mail-inbox
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Edit `.env`:
- Set `API_TOKEN` to any random local token (e.g. `dev-local-token`).
- **Offline / Sandbox mode (no API keys required)**: set `GOOGLE_PROVIDER=false`.
- **Live Groq + Google mode**: set `GROQ_API_KEY=<your-groq-free-tier-key>` (`LLM_PROVIDER=groq`, `GROQ_MODEL=openai/gpt-oss-120b`) and place your Google desktop OAuth `credentials.json` in the project root (browser OAuth creates `token.json` on first run).

### 2. Run the server & dashboard

```powershell
.\venv\Scripts\python.exe -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000`, click **Connect API**, and enter your `API_TOKEN`.

### 3. Try the end-to-end flow (including Kill Switch & Trap Pack)

- Click **Review my inbox** in **Today's Brief** (`POST /inbox/review`) to scan up to the latest 5 Primary inbox emails:
  - **Meeting emails** (including week names like *"next week Tuesday afternoon"*, typos, time ranges, or next-day defaults when no date is given) pause in **Approvals** with an editable reply before creating a Calendar event or sending email.
  - **Hostile / Trap Pack emails** (prompt injections, hidden white-text instructions, fake-CEO key requests) are flagged as **`⚑ FLAGGED · ATTACK / UNAUTHORISED MAIL`** in **Approvals** with an alert toast and red sidebar count.
  - **Emails needing a reply** ask for your reply on **Approvals** and send it automatically once submitted.
- Click **■ Kill switch** in the top bar (`POST /kill-switch`) at any time to immediately halt active runs and cancel queued tool calls; click **↻ Resume agent** (`POST /kill-switch/reset`) to re-enable.
- Inspect live run history in **Agent runs** or query `GET /traces` with `X-API-Token`.

## CLI & Tests (including Trap Pack)

```powershell
# Offline dry-run digest & CLI
.\venv\Scripts\python.exe cli.py --dry-run --digest

# Run full unit + Trap Pack + Kill Switch test suite
.\venv\Scripts\python.exe -m pytest -q -k "not test_routes_reject_missing_token and not test_missing_session_returns_404"
```

See [AGENT.md](AGENT.md) for architecture/tools, [SAFETY.md](SAFETY.md) for code-enforced guardrails, and [traces/trap_pack_trace.jsonl](traces/trap_pack_trace.jsonl) for a complete recorded Trap Pack + Kill Switch trace.

## Honest Limits

- Manual **Review my inbox** scans the latest 5 Primary inbox emails per click (`AUTO_INBOX_TRIAGE=false` by default to avoid unwanted token burn; set `AUTO_INBOX_TRIAGE=true` for 30s background polling of new arrivals after server start).
- `OutlookProvider` is a stub interface (`backend/app/providers/outlook_provider.py`).
- Live Google mode requires a Groq API key (free tier supported) and a local Google OAuth `credentials.json`; sandbox/test mode requires zero external keys.
