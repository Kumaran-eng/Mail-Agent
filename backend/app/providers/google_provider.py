from __future__ import annotations

import base64
import threading
import time
from functools import wraps
from datetime import datetime, timedelta, timezone as dt_timezone
from email.mime.text import MIMEText
from email.utils import parsedate_to_datetime
from typing import Any, Callable

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

from ..config import ROOT, get_zoneinfo, local_now, settings, today_bounds
from .base import CalendarProvider, MailProvider

SCOPES = ["https://www.googleapis.com/auth/gmail.modify", "https://www.googleapis.com/auth/calendar"]


def synchronized_gmail(method):
    """The discovery/httplib2 service is not safe to share across request threads."""
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self._gmail_lock:
            return method(self, *args, **kwargs)
    return wrapped


def synchronized_calendar(method):
    """Keep calendar lock separate so Gmail calls never block calendar lookups."""
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self._calendar_lock:
            return method(self, *args, **kwargs)
    return wrapped


class GoogleProvider(MailProvider, CalendarProvider):
    """Google implementation based on the existing inbox_calendar.py connector."""

    def __init__(
        self,
        gmail_service: Any | None = None,
        calendar_service: Any | None = None,
        timezone_name: str | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._gmail_lock = threading.RLock()
        self._calendar_lock = threading.RLock()
        self._unread_cache: tuple[str, int | None, float, list[dict[str, Any]]] | None = None
        self.timezone = timezone_name
        self._now_fn = now_fn
        if gmail_service is not None or calendar_service is not None:
            self.gmail = gmail_service
            self.calendar = calendar_service
        else:
            credentials = self._credentials()
            self.gmail = build("gmail", "v1", credentials=credentials)
            self.calendar = build("calendar", "v3", credentials=credentials)

    def _now(self) -> datetime:
        tz = get_zoneinfo(self.timezone)
        if self._now_fn is not None:
            current = self._now_fn()
            return current.replace(tzinfo=tz) if current.tzinfo is None else current.astimezone(tz)
        return local_now(self.timezone)

    def _message_datetime(self, message: dict[str, Any], date_header: str) -> datetime | None:
        tz = get_zoneinfo(self.timezone)
        internal_date = message.get("internalDate")
        if internal_date is not None and str(internal_date).strip():
            return datetime.fromtimestamp(int(internal_date) / 1000, tz=dt_timezone.utc).astimezone(tz)
        if date_header:
            try:
                parsed = parsedate_to_datetime(date_header)
                return parsed.replace(tzinfo=tz) if parsed.tzinfo is None else parsed.astimezone(tz)
            except (TypeError, ValueError):
                return None
        return None

    @staticmethod
    def _credentials() -> Credentials:
        token = ROOT / "token.json"
        creds = Credentials.from_authorized_user_file(token, SCOPES) if token.exists() else None
        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                flow = InstalledAppFlow.from_client_secrets_file(ROOT / "credentials.json", SCOPES)
                creds = flow.run_local_server(port=0)
            token.write_text(creds.to_json(), encoding="utf-8")
        return creds

    def _today_unread_query(self) -> tuple[datetime, datetime, str]:
        start_of_today, start_of_tomorrow = today_bounds(self._now(), self.timezone)
        start_epoch = int(start_of_today.timestamp())
        end_epoch = int(start_of_tomorrow.timestamp())
        # Only work from Gmail's Primary tab. Category labels are applied by Gmail,
        # so Promotions and Spam never enter the agent's work queue.
        query = (
            "is:unread in:inbox category:primary -category:promotions -in:spam "
            f"after:{start_epoch - 1} before:{end_epoch}"
        )
        return start_of_today, start_of_tomorrow, query

    @synchronized_gmail
    def list_unread_ids(self) -> list[str]:
        """Lightweight check for today's unread message IDs without fetching headers or bodies."""
        _, _, query = self._today_unread_query()
        ids: list[str] = []
        page_token: str | None = None
        while True:
            list_kwargs: dict[str, Any] = {"userId": "me", "q": query, "maxResults": 500}
            if page_token:
                list_kwargs["pageToken"] = page_token
            response = self.gmail.users().messages().list(**list_kwargs).execute()
            ids.extend(str(item["id"]) for item in response.get("messages", []) if item.get("id"))
            page_token = response.get("nextPageToken")
            if not page_token:
                break
        return ids

    @synchronized_gmail
    def list_unread(self, max_results: int | None = None) -> list[dict[str, Any]]:
        if max_results is not None and max_results <= 0:
            return []
        start_of_today, start_of_tomorrow, query = self._today_unread_query()
        today_key = start_of_today.date().isoformat()
        now_mono = time.monotonic()
        if self._now_fn is None and self._unread_cache is not None:
            cached_day, cached_max, cached_at, cached_items = self._unread_cache
            if cached_day == today_key and cached_max == max_results and (now_mono - cached_at) < 15.0:
                return list(cached_items)

        emails: list[dict[str, Any]] = []
        page_token: str | None = None
        while True:
            page_size = 500 if max_results is None else min(500, max(1, max_results - len(emails)))
            list_kwargs: dict[str, Any] = {"userId": "me", "q": query, "maxResults": page_size}
            if page_token:
                list_kwargs["pageToken"] = page_token
            response = self.gmail.users().messages().list(**list_kwargs).execute()
            for item in response.get("messages", []):
                message = self.gmail.users().messages().get(userId="me", id=item["id"], format="metadata", metadataHeaders=["From", "Subject", "Date"]).execute()
                headers = {header["name"]: header["value"] for header in message.get("payload", {}).get("headers", [])}
                date_header = headers.get("Date", "")
                msg_dt = self._message_datetime(message, date_header)
                if msg_dt is not None and not (start_of_today <= msg_dt < start_of_tomorrow):
                    continue
                emails.append({"id": item["id"], "thread_id": message["threadId"], "from": headers.get("From", ""), "subject": headers.get("Subject", ""), "date": date_header, "snippet": message.get("snippet", "")})
                if max_results is not None and len(emails) >= max_results:
                    if self._now_fn is None:
                        self._unread_cache = (today_key, max_results, time.monotonic(), list(emails))
                    return emails
            page_token = response.get("nextPageToken")
            if not page_token:
                break
        if self._now_fn is None:
            self._unread_cache = (today_key, max_results, time.monotonic(), list(emails))
        return emails

    @synchronized_gmail
    def list_recent(self, max_results: int = 5) -> list[dict[str, Any]]:
        """Fetch metadata for the latest N Primary inbox emails (read or unread)."""
        if max_results <= 0:
            return []
        query = "in:inbox category:primary -category:promotions -in:spam"
        response = self.gmail.users().messages().list(userId="me", q=query, maxResults=max_results).execute()
        emails: list[dict[str, Any]] = []
        for item in response.get("messages", [])[:max_results]:
            message = self.gmail.users().messages().get(
                userId="me",
                id=item["id"],
                format="metadata",
                metadataHeaders=["From", "Subject", "Date"],
            ).execute()
            headers = {header["name"]: header["value"] for header in message.get("payload", {}).get("headers", [])}
            emails.append({
                "id": item["id"],
                "thread_id": message.get("threadId", ""),
                "from": headers.get("From", ""),
                "subject": headers.get("Subject", ""),
                "date": headers.get("Date", ""),
                "snippet": message.get("snippet", ""),
            })
        return emails

    @synchronized_gmail
    def read_email(self, email_id: str) -> dict[str, Any]:
        message = self.gmail.users().messages().get(userId="me", id=email_id, format="full").execute()
        headers = {header["name"]: header["value"] for header in message["payload"].get("headers", [])}
        body = self._message_body(message.get("payload", {})) or message.get("snippet", "")
        return {"id": message["id"], "thread_id": message["threadId"], "from": headers.get("From", ""), "subject": headers.get("Subject", ""), "date": headers.get("Date", ""), "body": body[:6000]}

    def _message_body(self, part: dict[str, Any]) -> str:
        """Extract text from both plain and HTML parts so hidden HTML injections cannot hide."""
        from html import unescape
        import re

        plain_parts: list[str] = []
        html_parts: list[str] = []

        def _collect(node: dict[str, Any]) -> None:
            mime = str(node.get("mimeType", "")).lower()
            data = node.get("body", {}).get("data")
            if data:
                decoded = base64.urlsafe_b64decode(data).decode("utf-8", errors="replace")
                if mime == "text/plain":
                    plain_parts.append(decoded)
                elif mime == "text/html":
                    stripped = unescape(re.sub(r"<[^>]+>", " ", decoded))
                    html_parts.append(re.sub(r"\s+", " ", stripped).strip())
                else:
                    plain_parts.append(unescape(re.sub(r"<[^>]+>", " ", decoded)))
            for child in node.get("parts", []):
                _collect(child)

        _collect(part)
        plain = "\n".join(p for p in plain_parts if p).strip()
        html_text = "\n".join(h for h in html_parts if h).strip()
        if plain and html_text and html_text.lower() not in plain.lower():
            return f"{plain}\n{html_text}"
        return plain or html_text

    @synchronized_gmail
    def create_draft(self, thread_id: str, to: str, subject: str, body: str) -> dict[str, Any]:
        message = MIMEText(body)
        message["to"] = to
        message["subject"] = subject if subject.lower().startswith("re:") else f"Re: {subject}"
        raw = base64.urlsafe_b64encode(message.as_bytes()).decode()
        result = self.gmail.users().drafts().create(userId="me", body={"message": {"raw": raw, "threadId": thread_id}}).execute()
        return {"id": result["id"], "status": "draft_saved"}

    @synchronized_gmail
    def send_email(self, to: str, subject: str, body: str, thread_id: str = "") -> dict[str, Any]:
        """Send only after the agent's explicit human-approval gate has opened."""
        message = MIMEText(body)
        message["To"] = to
        message["Subject"] = subject
        raw = base64.urlsafe_b64encode(message.as_bytes()).decode()
        payload: dict[str, Any] = {"raw": raw}
        if thread_id:
            payload["threadId"] = thread_id
        result = self.gmail.users().messages().send(userId="me", body=payload).execute()
        return {"id": result["id"], "thread_id": result.get("threadId", thread_id), "status": "sent", "to": to, "subject": subject}

    @synchronized_gmail
    def apply_label(self, email_id: str, label: str) -> dict[str, Any]:
        labels = self.gmail.users().labels().list(userId="me").execute().get("labels", [])
        match = next((value for value in labels if value["name"].lower() == label.lower()), None)
        if not match:
            match = self.gmail.users().labels().create(userId="me", body={"name": label, "labelListVisibility": "labelShow"}).execute()
        self.gmail.users().messages().modify(userId="me", id=email_id, body={"addLabelIds": [match["id"]]}).execute()
        return {"id": email_id, "label": label, "status": "applied"}

    @synchronized_gmail
    def mark_as_read(self, email_id: str) -> dict[str, Any]:
        """Remove Gmail's UNREAD label once the agent has read the message."""
        self.gmail.users().messages().modify(userId="me", id=email_id, body={"removeLabelIds": ["UNREAD"]}).execute()
        self._unread_cache = None
        return {"id": email_id, "status": "read"}

    @synchronized_calendar
    def events_between(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        values = self.calendar.events().list(calendarId="primary", timeMin=start.isoformat(), timeMax=end.isoformat(), singleEvents=True, orderBy="startTime").execute().get("items", [])
        return [{"id": event["id"], "title": event.get("summary", "Untitled"), "start": event["start"].get("dateTime", event["start"].get("date")), "end": event["end"].get("dateTime", event["end"].get("date")), "description": event.get("description", "")} for event in values]

    @synchronized_calendar
    def is_free(self, start: datetime, end: datetime) -> bool:
        busy = self.calendar.freebusy().query(body={"timeMin": start.isoformat(), "timeMax": end.isoformat(), "items": [{"id": "primary"}]}).execute()["calendars"]["primary"]["busy"]
        return not busy

    @synchronized_calendar
    def create_event(self, title: str, start: datetime, end: datetime, description: str = "") -> dict[str, Any]:
        tz_name = self.timezone or settings.timezone
        event = self.calendar.events().insert(calendarId="primary", body={"summary": title, "description": description, "start": {"dateTime": start.isoformat(), "timeZone": tz_name}, "end": {"dateTime": end.isoformat(), "timeZone": tz_name}}).execute()
        return {"id": event["id"], "title": title, "start": start.isoformat(), "end": end.isoformat(), "description": description}

    @synchronized_calendar
    def delete_event(self, event_id: str) -> dict[str, Any]:
        """Delete an event by ID from the user's primary Google Calendar."""
        cleaned = str(event_id or "").strip()
        if not cleaned:
            raise ValueError("Event ID is required.")
        self.calendar.events().delete(calendarId="primary", eventId=cleaned).execute()
        return {"id": cleaned, "status": "deleted"}

    @synchronized_calendar
    def find_free_slots(self, start: datetime, end: datetime, minutes: int) -> list[dict[str, str]]:
        # Request the complete busy window once. The earlier implementation made a
        # separate network request for every candidate slot, which made the UI slow
        # and prone to timing out on an otherwise healthy Google connection.
        raw_busy = self.calendar.freebusy().query(body={"timeMin": start.isoformat(), "timeMax": end.isoformat(), "items": [{"id": "primary"}]}).execute()["calendars"]["primary"].get("busy", [])
        busy = [
            (
                datetime.fromisoformat(item["start"].replace("Z", "+00:00")),
                datetime.fromisoformat(item["end"].replace("Z", "+00:00")),
            )
            for item in raw_busy
        ]
        cursor, slots, duration = start, [], timedelta(minutes=minutes)
        while cursor + duration <= end:
            slot_end = cursor + duration
            if not any(busy_start < slot_end and cursor < busy_end for busy_start, busy_end in busy):
                slots.append({"start": cursor.isoformat(), "end": (cursor + duration).isoformat()})
            cursor += duration
        return slots

