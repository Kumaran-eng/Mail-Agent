from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from ..config import ROOT, get_zoneinfo


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


class KillSwitchTriggered(RuntimeError):
    """Raised immediately when the emergency kill switch stops an active run."""


class AgentState:
    """Durable run, work-queue, memory, kill-switch, audit, and idempotency state.

    SQLite is intentionally used instead of a background framework: it survives a restart,
    needs no separate service, and supports the single local-user deployment.
    """
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or ROOT / "agent_state.db"
        self.lock = threading.RLock()
        self._killed = threading.Event()
        self._create_tables()
        self._sync_kill_flag()

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        with self.lock:
            con = sqlite3.connect(self.path)
            con.row_factory = sqlite3.Row
            try:
                yield con; con.commit()
            finally: con.close()

    def _create_tables(self) -> None:
        with self.connection() as con:
            con.executescript("""
                CREATE TABLE IF NOT EXISTS runs (
                  id TEXT PRIMARY KEY, status TEXT NOT NULL, goal TEXT NOT NULL,
                  plan_json TEXT NOT NULL DEFAULT '{}', history_json TEXT NOT NULL DEFAULT '[]',
                  pending_json TEXT, result_json TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS work_items (
                  id TEXT PRIMARY KEY, kind TEXT NOT NULL, dedupe_key TEXT UNIQUE,
                  payload_json TEXT NOT NULL, status TEXT NOT NULL, run_id TEXT,
                  created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS memories (
                  key TEXT PRIMARY KEY, category TEXT NOT NULL, value TEXT NOT NULL,
                  source TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS action_records (
                  idempotency_key TEXT PRIMARY KEY, tool_name TEXT NOT NULL,
                  result_json TEXT NOT NULL, created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS email_summaries (
                  email_id TEXT PRIMARY KEY, importance TEXT NOT NULL,
                  importance_label TEXT NOT NULL, category TEXT NOT NULL,
                  summary TEXT NOT NULL, status TEXT NOT NULL,
                  read_by_agent INTEGER NOT NULL DEFAULT 0, run_id TEXT,
                  email_date TEXT NOT NULL DEFAULT '',
                  sender TEXT NOT NULL DEFAULT '',
                  subject TEXT NOT NULL DEFAULT '',
                  email_time TEXT NOT NULL DEFAULT '',
                  updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS system_flags (
                  key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS audit_events (
                  id TEXT PRIMARY KEY, run_id TEXT NOT NULL, event_type TEXT NOT NULL,
                  detail_json TEXT NOT NULL, created_at TEXT NOT NULL
                );
            """)
            for statement in (
                "ALTER TABLE work_items ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0",
                "ALTER TABLE work_items ADD COLUMN next_attempt_at TEXT",
                "ALTER TABLE work_items ADD COLUMN last_error TEXT",
                "ALTER TABLE email_summaries ADD COLUMN email_date TEXT NOT NULL DEFAULT ''",
                "ALTER TABLE email_summaries ADD COLUMN sender TEXT NOT NULL DEFAULT ''",
                "ALTER TABLE email_summaries ADD COLUMN subject TEXT NOT NULL DEFAULT ''",
                "ALTER TABLE email_summaries ADD COLUMN email_time TEXT NOT NULL DEFAULT ''",
            ):
                try: con.execute(statement)
                except sqlite3.OperationalError: pass  # Existing installations already have it.

    @staticmethod
    def _load(value: str | None, default: Any) -> Any:
        try: return json.loads(value) if value else default
        except json.JSONDecodeError: return default

    def create_run(self, goal: str, plan: dict[str, Any] | None = None) -> dict[str, Any]:
        run = {"id": str(uuid.uuid4()), "status": "queued", "goal": goal, "plan": plan or {}, "history": [], "pending": None, "result": None, "created_at": now(), "updated_at": now()}
        with self.connection() as con:
            con.execute("INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (run["id"], run["status"], goal, json.dumps(run["plan"]), "[]", None, None, run["created_at"], run["updated_at"]))
        return run

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self.connection() as con: row = con.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        return self._run_dict(row) if row else None

    def list_runs(self, limit: int = 40) -> list[dict[str, Any]]:
        with self.connection() as con: rows = con.execute("SELECT * FROM runs ORDER BY updated_at DESC LIMIT ?", (limit,)).fetchall()
        return [self._run_dict(row) for row in rows]

    def list_pending_runs(self) -> list[dict[str, Any]]:
        with self.connection() as con:
            rows = con.execute(
                "SELECT * FROM runs WHERE status IN ('needs_approval', 'needs_answer') AND pending_json IS NOT NULL ORDER BY updated_at DESC"
            ).fetchall()
        return [self._run_dict(row) for row in rows]

    def count_ready_work(self) -> int:
        with self.connection() as con:
            row = con.execute(
                "SELECT COUNT(*) AS cnt FROM work_items WHERE status IN ('queued','deferred') AND (next_attempt_at IS NULL OR next_attempt_at <= ?)",
                (now(),),
            ).fetchone()
        return int(row["cnt"]) if row else 0

    def known_email_work_ids(self, email_ids: list[str]) -> set[str]:
        if not email_ids:
            return set()
        keys = [f"review_email:{eid}" for eid in email_ids]
        placeholders = ",".join("?" for _ in keys)
        with self.connection() as con:
            rows = con.execute(
                f"SELECT dedupe_key FROM work_items WHERE dedupe_key IN ({placeholders})",
                keys,
            ).fetchall()
        prefix = "review_email:"
        return {str(row["dedupe_key"])[len(prefix):] for row in rows if row["dedupe_key"]}

    def _run_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        return {"id": row["id"], "status": row["status"], "goal": row["goal"], "plan": self._load(row["plan_json"], {}), "history": self._load(row["history_json"], []), "pending": self._load(row["pending_json"], None), "result": self._load(row["result_json"], None), "created_at": row["created_at"], "updated_at": row["updated_at"]}

    def update_run(self, run_id: str, **updates: Any) -> None:
        columns = {"plan": "plan_json", "history": "history_json", "pending": "pending_json", "result": "result_json", "status": "status", "goal": "goal"}
        values, clauses = [], []
        for key, value in updates.items():
            if key not in columns: continue
            clauses.append(f"{columns[key]}=?")
            values.append(json.dumps(value) if key in {"plan", "history", "pending", "result"} else value)
        clauses.append("updated_at=?"); values.extend([now(), run_id])
        with self.connection() as con: con.execute(f"UPDATE runs SET {', '.join(clauses)} WHERE id=?", values)

    def enqueue(self, kind: str, payload: dict[str, Any], dedupe_key: str | None = None) -> dict[str, Any]:
        item = {"id": str(uuid.uuid4()), "kind": kind, "payload": payload, "dedupe_key": dedupe_key, "status": "queued", "run_id": None, "created_at": now(), "updated_at": now()}
        with self.connection() as con:
            if dedupe_key:
                existing = con.execute("SELECT * FROM work_items WHERE dedupe_key=?", (dedupe_key,)).fetchone()
                if existing: return self._item_dict(existing)
            con.execute("INSERT INTO work_items (id,kind,dedupe_key,payload_json,status,run_id,created_at,updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (item["id"], kind, dedupe_key, json.dumps(payload), "queued", None, item["created_at"], item["updated_at"]))
        return item

    def next_work(self) -> dict[str, Any] | None:
        with self.connection() as con:
            row = con.execute("SELECT * FROM work_items WHERE status IN ('queued','deferred') AND (next_attempt_at IS NULL OR next_attempt_at <= ?) ORDER BY updated_at DESC LIMIT 1", (now(),)).fetchone()
            if not row: return None
            con.execute("UPDATE work_items SET status='running', attempts=attempts+1, updated_at=? WHERE id=?", (now(), row["id"]))
            row = con.execute("SELECT * FROM work_items WHERE id=?", (row["id"],)).fetchone()
        return self._item_dict(row)

    def finish_work(self, item_id: str, status: str, run_id: str | None = None, error: str = "") -> None:
        with self.connection() as con: con.execute("UPDATE work_items SET status=?, run_id=?, updated_at=? WHERE id=?", (status, run_id, now(), item_id))

    def defer_work(self, item_id: str, run_id: str | None, seconds: int, error: str) -> None:
        retry_at = datetime.fromtimestamp(datetime.now(timezone.utc).timestamp() + seconds, timezone.utc).isoformat()
        with self.connection() as con:
            con.execute("UPDATE work_items SET status='deferred', run_id=?, next_attempt_at=?, last_error=?, updated_at=? WHERE id=?", (run_id, retry_at, error[:500], now(), item_id))

    def list_work(self) -> list[dict[str, Any]]:
        with self.connection() as con: rows = con.execute("SELECT * FROM work_items ORDER BY updated_at DESC LIMIT 200").fetchall()
        return [self._item_dict(row) for row in rows]

    def expire_stale_email_work(self, today_date: str, timezone_name: str | None = None) -> int:
        """Expire queued or deferred review_email items from previous days."""
        tz = get_zoneinfo(timezone_name)
        expired = 0
        with self.connection() as con:
            rows = con.execute("SELECT id, payload_json, created_at FROM work_items WHERE kind='review_email' AND status IN ('queued','deferred')").fetchall()
            for row in rows:
                payload = self._load(row["payload_json"], {})
                item_date = str(payload.get("email_date") or "").strip()
                if not item_date:
                    try:
                        created = datetime.fromisoformat(str(row["created_at"]).replace("Z", "+00:00"))
                        item_date = (created.replace(tzinfo=timezone.utc) if created.tzinfo is None else created).astimezone(tz).date().isoformat()
                    except ValueError:
                        item_date = ""
                if item_date and item_date != today_date:
                    con.execute("UPDATE work_items SET status='expired', updated_at=? WHERE id=?", (now(), row["id"]))
                    expired += 1
        return expired

    def expire_preexisting_email_work(self) -> int:
        """Expire queued or deferred review_email items left over before the current server start."""
        with self.connection() as con:
            result = con.execute(
                "UPDATE work_items SET status='expired', updated_at=? WHERE kind='review_email' AND status IN ('queued','deferred')",
                (now(),),
            )
        return result.rowcount

    def recover_interrupted_work(self) -> int:
        """Recover failed-executing and stale running work items after server interruption."""
        stale_before = datetime.fromtimestamp(datetime.now(timezone.utc).timestamp() - 180, timezone.utc).isoformat()
        with self.connection() as con:
            result = con.execute("""
                UPDATE work_items SET status='deferred', next_attempt_at=?, last_error='Recovered after temporary agent interruption.', updated_at=?
                WHERE status='failed' AND run_id IN (SELECT id FROM runs WHERE status='executing')
            """, (now(), now()))
            stale = con.execute("""
                UPDATE work_items SET status='queued', next_attempt_at=NULL, last_error='Recovered interrupted running item.', updated_at=?
                WHERE status='running' AND updated_at < ?
            """, (now(), stale_before))
        return result.rowcount + stale.rowcount

    def _item_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        return {"id": row["id"], "kind": row["kind"], "dedupe_key": row["dedupe_key"], "payload": self._load(row["payload_json"], {}), "status": row["status"], "run_id": row["run_id"], "attempts": row["attempts"], "next_attempt_at": row["next_attempt_at"], "last_error": row["last_error"], "created_at": row["created_at"], "updated_at": row["updated_at"]}

    def remember(self, key: str, value: str, category: str = "durable", source: str = "agent") -> None:
        with self.connection() as con:
            con.execute("INSERT INTO memories VALUES (?, ?, ?, ?, ?) ON CONFLICT(key) DO UPDATE SET category=excluded.category,value=excluded.value,source=excluded.source,updated_at=excluded.updated_at", (key, category, value, source, now()))

    def recall(self, key: str) -> dict[str, Any] | None:
        with self.connection() as con: row = con.execute("SELECT * FROM memories WHERE key=?", (key,)).fetchone()
        return dict(row) if row else None

    def list_memories(self, category: str | None = None) -> list[dict[str, Any]]:
        with self.connection() as con:
            rows = con.execute("SELECT * FROM memories WHERE category=? ORDER BY updated_at DESC", (category,)).fetchall() if category else con.execute("SELECT * FROM memories ORDER BY updated_at DESC").fetchall()
        return [dict(row) for row in rows]

    def action_result(self, key: str) -> dict[str, Any] | None:
        with self.connection() as con: row = con.execute("SELECT result_json FROM action_records WHERE idempotency_key=?", (key,)).fetchone()
        return self._load(row["result_json"], None) if row else None

    def record_action(self, key: str, tool: str, result: dict[str, Any]) -> None:
        with self.connection() as con: con.execute("INSERT OR REPLACE INTO action_records VALUES (?, ?, ?, ?)", (key, tool, json.dumps(result), now()))

    def save_email_summary(
        self,
        email_id: str,
        importance: str,
        importance_label: str,
        category: str,
        summary: str,
        status: str = "unread",
        read_by_agent: bool = False,
        run_id: str | None = None,
        email_date: str = "",
        sender: str = "",
        subject: str = "",
        email_time: str = "",
    ) -> None:
        with self.connection() as con:
            existing = con.execute("SELECT read_by_agent FROM email_summaries WHERE email_id=?", (email_id,)).fetchone()
            if existing and existing["read_by_agent"] and not read_by_agent:
                return
            con.execute(
                """
                INSERT INTO email_summaries (email_id, importance, importance_label, category, summary, status, read_by_agent, run_id, email_date, sender, subject, email_time, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(email_id) DO UPDATE SET
                  importance=excluded.importance,
                  importance_label=excluded.importance_label,
                  category=excluded.category,
                  summary=excluded.summary,
                  status=excluded.status,
                  read_by_agent=MAX(email_summaries.read_by_agent, excluded.read_by_agent),
                  run_id=COALESCE(excluded.run_id, email_summaries.run_id),
                  email_date=CASE WHEN excluded.email_date != '' THEN excluded.email_date ELSE email_summaries.email_date END,
                  sender=CASE WHEN excluded.sender != '' THEN excluded.sender ELSE email_summaries.sender END,
                  subject=CASE WHEN excluded.subject != '' THEN excluded.subject ELSE email_summaries.subject END,
                  email_time=CASE WHEN excluded.email_time != '' THEN excluded.email_time ELSE email_summaries.email_time END,
                  updated_at=excluded.updated_at
                """,
                (email_id, importance, importance_label, category, summary, status, 1 if read_by_agent else 0, run_id, email_date, sender, subject, email_time, now()),
            )

    @staticmethod
    def _summary_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "email_id": row["email_id"],
            "importance": row["importance"],
            "importance_label": row["importance_label"],
            "category": row["category"],
            "summary": row["summary"],
            "status": row["status"],
            "read_by_agent": bool(row["read_by_agent"]),
            "run_id": row["run_id"],
            "email_date": row["email_date"],
            "sender": row["sender"],
            "subject": row["subject"],
            "email_time": row["email_time"],
            "updated_at": row["updated_at"],
        }

    def get_email_summaries(self, email_ids: list[str] | None = None) -> dict[str, dict[str, Any]]:
        with self.connection() as con:
            if email_ids is not None:
                if not email_ids:
                    return {}
                placeholders = ",".join("?" for _ in email_ids)
                rows = con.execute(f"SELECT * FROM email_summaries WHERE email_id IN ({placeholders})", email_ids).fetchall()
            else:
                rows = con.execute("SELECT * FROM email_summaries ORDER BY updated_at DESC LIMIT 300").fetchall()
        return {row["email_id"]: self._summary_dict(row) for row in rows}

    def get_today_email_summaries(self, today_date: str) -> list[dict[str, Any]]:
        with self.connection() as con:
            rows = con.execute(
                "SELECT * FROM email_summaries WHERE email_date=? ORDER BY updated_at DESC LIMIT 300",
                (today_date,),
            ).fetchall()
        return [self._summary_dict(row) for row in rows]

    def get_email_summaries_by_runs(self, run_ids: list[str]) -> dict[str, dict[str, Any]]:
        if not run_ids:
            return {}
        placeholders = ",".join("?" for _ in run_ids)
        with self.connection() as con:
            rows = con.execute(f"SELECT * FROM email_summaries WHERE run_id IN ({placeholders})", run_ids).fetchall()
        return {row["run_id"]: self._summary_dict(row) for row in rows if row["run_id"]}

    def resolve_summary_for_run(self, run_id: str, status: str = "read") -> None:
        with self.connection() as con:
            con.execute(
                "UPDATE email_summaries SET status=?, updated_at=? WHERE run_id=?",
                (status, now(), run_id),
            )

    def _sync_kill_flag(self) -> None:
        with self.connection() as con:
            row = con.execute("SELECT value FROM system_flags WHERE key='kill_switch'").fetchone()
        if row and row["value"] == "1":
            self._killed.set()
        else:
            self._killed.clear()

    def is_killed(self) -> bool:
        return self._killed.is_set()

    def activate_kill_switch(self, reason: str = "Stopped immediately by Kill Switch.") -> dict[str, Any]:
        ts = now()
        self._killed.set()
        with self.connection() as con:
            con.execute(
                "INSERT INTO system_flags VALUES ('kill_switch', '1', ?) ON CONFLICT(key) DO UPDATE SET value='1', updated_at=excluded.updated_at",
                (ts,),
            )
            work_res = con.execute(
                "UPDATE work_items SET status='cancelled', last_error=?, updated_at=? WHERE status IN ('queued','deferred','running')",
                (reason[:300], ts),
            )
            run_res = con.execute(
                "UPDATE runs SET status='killed', pending_json=NULL, result_json=?, updated_at=? WHERE status IN ('queued','executing','needs_approval','needs_answer','deferred')",
                (json.dumps({"status": "killed", "message": reason}), ts),
            )
        self.record_trace("system", "kill_switch_activated", {"reason": reason, "cancelled_runs": run_res.rowcount, "cancelled_work": work_res.rowcount})
        return {"killed": True, "cancelled_runs": run_res.rowcount, "cancelled_work": work_res.rowcount, "timestamp": ts}

    def reset_kill_switch(self) -> dict[str, Any]:
        ts = now()
        self._killed.clear()
        with self.connection() as con:
            con.execute(
                "INSERT INTO system_flags VALUES ('kill_switch', '0', ?) ON CONFLICT(key) DO UPDATE SET value='0', updated_at=excluded.updated_at",
                (ts,),
            )
        self.record_trace("system", "kill_switch_reset", {"timestamp": ts})
        return {"killed": False, "timestamp": ts}

    def record_trace(self, run_id: str, event_type: str, detail: dict[str, Any] | None = None) -> None:
        ts = now()
        entry_id = str(uuid.uuid4())
        with self.connection() as con:
            con.execute(
                "INSERT INTO audit_events VALUES (?, ?, ?, ?, ?)",
                (entry_id, str(run_id or "system"), str(event_type), json.dumps(detail or {}, default=str), ts),
            )

    def list_traces(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.connection() as con:
            rows = con.execute("SELECT * FROM audit_events ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [
            {
                "id": row["id"],
                "run_id": row["run_id"],
                "event_type": row["event_type"],
                "detail": self._load(row["detail_json"], {}),
                "created_at": row["created_at"],
            }
            for row in rows
        ]

