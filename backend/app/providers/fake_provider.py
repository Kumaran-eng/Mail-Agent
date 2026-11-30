from __future__ import annotations

from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any, Callable

from ..config import get_zoneinfo, local_now, today_bounds
from .base import CalendarProvider, MailProvider


class FakeProvider(MailProvider, CalendarProvider):
    """In-memory provider used by tests and ``cli.py --dry-run``."""

    def __init__(
        self,
        timezone_name: str | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.timezone = timezone_name
        self._now_fn = now_fn
        today_nine = self._now().replace(hour=9, minute=0, second=0, microsecond=0).isoformat()
        self.emails: list[dict[str, Any]] = [
            {"id": "exam-1", "thread_id": "exam-thread", "from": "College Office", "subject": "October exam timetable", "date": today_nine, "snippet": "Afternoon exams on 2, 4, 6, 8 and 10 October.", "body": "Exam timetable: afternoon exams on 2, 4, 6, 8, 10 October."},
            {"id": "hack-1", "thread_id": "hack-thread", "from": "Hackathon Team", "subject": "Live video demo", "date": today_nine, "snippet": "Attend 6 Oct, 1:10-1:20 PM; not strictly fixed.", "body": "Attend a live video demo on 6 Oct, 1:10-1:20 PM. It is not strictly fixed."},
        ]
        self.events: list[dict[str, Any]] = []
        self.drafts: list[dict[str, Any]] = []
        self.sent: list[dict[str, Any]] = []
        self.read_ids: set[str] = set()

    def _now(self) -> datetime:
        tz = get_zoneinfo(self.timezone)
        if self._now_fn is not None:
            current = self._now_fn()
            return current.replace(tzinfo=tz) if current.tzinfo is None else current.astimezone(tz)
        return local_now(self.timezone)

    def _parse_email_datetime(self, value: str) -> datetime | None:
        if not value:
            return None
        tz = get_zoneinfo(self.timezone)
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            try:
                parsed = parsedate_to_datetime(value)
            except (TypeError, ValueError):
                return None
        return parsed.replace(tzinfo=tz) if parsed.tzinfo is None else parsed.astimezone(tz)

    def list_unread_ids(self) -> list[str]:
        return [str(email["id"]) for email in self.list_unread()]

    def list_unread(self, max_results: int | None = None) -> list[dict[str, Any]]:
        if max_results is not None and max_results <= 0:
            return []
        start_of_today, start_of_tomorrow = today_bounds(self._now(), self.timezone)
        todays = []
        for email in self.emails:
            if email["id"] in self.read_ids or email.get("unread") is False:
                continue
            # Match the production Gmail provider: fixtures without a category are
            # treated as Primary, while Promotions and Spam are excluded.
            if str(email.get("category", "primary")).strip().lower() != "primary":
                continue
            msg_dt = self._parse_email_datetime(str(email.get("date", "")))
            if msg_dt is not None and not (start_of_today <= msg_dt < start_of_tomorrow):
                continue
            todays.append({key: email[key] for key in ("id", "thread_id", "from", "subject", "date", "snippet")})
            if max_results is not None and len(todays) >= max_results:
                break
        return todays

    def list_recent(self, max_results: int = 5) -> list[dict[str, Any]]:
        """Return the latest N Primary inbox emails (newest first)."""
        if max_results <= 0:
            return []
        primary = [
            {key: email[key] for key in ("id", "thread_id", "from", "subject", "date", "snippet")}
            for email in self.emails
            if str(email.get("category", "primary")).strip().lower() == "primary"
        ]
        return list(reversed(primary))[:max_results]

    def read_email(self, email_id: str) -> dict[str, Any]:
        return next(email for email in self.emails if email["id"] == email_id)

    def create_draft(self, thread_id: str, to: str, subject: str, body: str) -> dict[str, Any]:
        draft = {"id": f"draft-{len(self.drafts) + 1}", "thread_id": thread_id, "to": to, "subject": subject, "body": body}
        self.drafts.append(draft)
        return {"id": draft["id"], "status": "draft_saved"}

    def send_email(self, to: str, subject: str, body: str, thread_id: str = "") -> dict[str, Any]:
        message = {"id": f"sent-{len(self.sent) + 1}", "thread_id": thread_id, "to": to, "subject": subject, "body": body}
        self.sent.append(message)
        return {"id": message["id"], "thread_id": thread_id, "status": "sent", "to": to, "subject": subject}

    def apply_label(self, email_id: str, label: str) -> dict[str, Any]:
        return {"id": email_id, "label": label, "status": "applied"}

    def mark_as_read(self, email_id: str) -> dict[str, Any]:
        self.read_ids.add(email_id)
        for email in self.emails:
            if email["id"] == email_id:
                email["unread"] = False
        return {"id": email_id, "status": "read"}

    def events_between(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        return [event for event in self.events if datetime.fromisoformat(event["start"]) < end and datetime.fromisoformat(event["end"]) > start]

    def is_free(self, start: datetime, end: datetime) -> bool:
        return not self.events_between(start, end)

    def create_event(self, title: str, start: datetime, end: datetime, description: str = "") -> dict[str, Any]:
        if not self.is_free(start, end):
            raise ValueError("calendar conflict")
        event = {"id": f"event-{len(self.events) + 1}", "title": title, "start": start.isoformat(), "end": end.isoformat(), "description": description}
        self.events.append(event)
        return event

    def delete_event(self, event_id: str) -> dict[str, Any]:
        cleaned = str(event_id or "").strip()
        for index, event in enumerate(self.events):
            if str(event.get("id", "")) == cleaned:
                self.events.pop(index)
                return {"id": cleaned, "status": "deleted"}
        raise ValueError("Event not found.")

    def find_free_slots(self, start: datetime, end: datetime, minutes: int) -> list[dict[str, str]]:
        cursor, slots, span = start, [], timedelta(minutes=minutes)
        while cursor + span <= end:
            slot_end = cursor + span
            if self.is_free(cursor, slot_end):
                slots.append({"start": cursor.isoformat(), "end": slot_end.isoformat()})
            cursor = slot_end
        return slots

