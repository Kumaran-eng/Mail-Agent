from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class PendingAction:
    pending_id: str
    name: str
    args: dict[str, Any]
    question: str
    tool_call_id: str = ""


def needs_approval(name: str) -> bool:
    return name in {"create_event", "send_email"}


SAFE_TOOL_NAMES = {"list_unread_emails", "read_email", "get_events", "check_free", "find_free_slots", "create_event", "create_draft_reply", "send_email", "add_task", "list_tasks", "complete_task", "ask_user", "request_reply", "flag_unauthorized", "remember", "recall", "web_search"}

