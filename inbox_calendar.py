"""
Simple Gmail + Google Calendar connector.

Setup:
  pip install google-api-python-client google-auth-oauthlib
  Put credentials.json (OAuth client, "Desktop app") next to this file.
  python inbox_calendar.py
"""
import base64
import datetime as dt
from email.mime.text import MIMEText
from email.utils import parsedate_to_datetime
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

from backend.app.config import get_zoneinfo, local_now, today_bounds

SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",   # read, label, draft
    "https://www.googleapis.com/auth/calendar",       # read/write events
]
TOKEN = Path("token.json")


def get_credentials():
    creds = None
    if TOKEN.exists():
        creds = Credentials.from_authorized_user_file(TOKEN, SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file("credentials.json", SCOPES)
            creds = flow.run_local_server(port=0)
        TOKEN.write_text(creds.to_json())
    return creds


creds = get_credentials()
gmail = build("gmail", "v1", credentials=creds)
calendar = build("calendar", "v3", credentials=creds)


# ---------- EMAIL ----------
def get_unread(max_results=None):
    """Return today's unread inbox emails as dicts for the configured country timezone."""
    tz = get_zoneinfo()
    start_of_today, start_of_tomorrow = today_bounds(local_now())
    query = f"is:unread in:inbox after:{int(start_of_today.timestamp()) - 1} before:{int(start_of_tomorrow.timestamp())}"
    emails = []
    page_token = None
    while True:
        page_size = 500 if max_results is None else min(500, max(1, max_results - len(emails)))
        kwargs = {"userId": "me", "q": query, "maxResults": page_size}
        if page_token:
            kwargs["pageToken"] = page_token
        res = gmail.users().messages().list(**kwargs).execute()
        for m in res.get("messages", []):
            msg = gmail.users().messages().get(
                userId="me", id=m["id"], format="metadata",
                metadataHeaders=["From", "Subject", "Date"],
            ).execute()
            headers = {h["name"]: h["value"] for h in msg["payload"]["headers"]}
            internal_date = msg.get("internalDate")
            msg_dt = None
            if internal_date is not None:
                msg_dt = dt.datetime.fromtimestamp(int(internal_date) / 1000, tz=dt.timezone.utc).astimezone(tz)
            elif headers.get("Date"):
                parsed = parsedate_to_datetime(headers["Date"])
                msg_dt = parsed.replace(tzinfo=tz) if parsed.tzinfo is None else parsed.astimezone(tz)
            if msg_dt is not None and not (start_of_today <= msg_dt < start_of_tomorrow):
                continue
            emails.append({
                "id": m["id"],
                "thread_id": msg["threadId"],
                "from": headers.get("From", ""),
                "subject": headers.get("Subject", ""),
                "date": headers.get("Date", ""),
                "snippet": msg.get("snippet", ""),
            })
            if max_results is not None and len(emails) >= max_results:
                return emails
        page_token = res.get("nextPageToken")
        if not page_token:
            break
    return emails


def create_draft(thread_id, to, subject, body):
    """Save a reply as a draft (safer than sending automatically)."""
    mime = MIMEText(body)
    mime["to"] = to
    mime["subject"] = subject if subject.lower().startswith("re:") else f"Re: {subject}"
    raw = base64.urlsafe_b64encode(mime.as_bytes()).decode()
    return gmail.users().drafts().create(
        userId="me", body={"message": {"raw": raw, "threadId": thread_id}}
    ).execute()


# ---------- CALENDAR ----------
def get_events(days=1):
    """List upcoming events for the next N days."""
    now = dt.datetime.now(dt.timezone.utc)
    res = calendar.events().list(
        calendarId="primary",
        timeMin=now.isoformat(),
        timeMax=(now + dt.timedelta(days=days)).isoformat(),
        singleEvents=True, orderBy="startTime",
    ).execute()
    return res.get("items", [])


def is_free(start, end):
    """True if there is no event between start and end (timezone-aware datetimes)."""
    res = calendar.freebusy().query(body={
        "timeMin": start.isoformat(),
        "timeMax": end.isoformat(),
        "items": [{"id": "primary"}],
    }).execute()
    return not res["calendars"]["primary"]["busy"]


def create_event(title, start, end, attendees=None):
    """Create an event (timezone-aware datetimes)."""
    body = {
        "summary": title,
        "start": {"dateTime": start.isoformat()},
        "end": {"dateTime": end.isoformat()},
        "attendees": [{"email": a} for a in (attendees or [])],
    }
    return calendar.events().insert(calendarId="primary", body=body).execute()


# ---------- DEMO ----------
if __name__ == "__main__":
    print("=== Unread emails ===")
    for e in get_unread():
        print(f"- {e['from']} | {e['subject']}\n    {e['snippet'][:80]}")

    print("\n=== Next 24 hours ===")
    for ev in get_events():
        start = ev["start"].get("dateTime", ev["start"].get("date"))
        print(f"- {start} | {ev.get('summary', '(no title)')}")

    # Example: book a meeting tomorrow 3-4 PM IST if free
    ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
    tomorrow = dt.datetime.now(ist).replace(hour=15, minute=0, second=0, microsecond=0) + dt.timedelta(days=1)
    slot_end = tomorrow + dt.timedelta(hours=1)
    print("\nTomorrow 3-4 PM free?", is_free(tomorrow, slot_end))
    # create_event("Test meeting", tomorrow, slot_end)   # uncomment to actually book
