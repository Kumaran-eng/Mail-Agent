from __future__ import annotations

import html
import re
from datetime import date, datetime, timedelta
from email.utils import parseaddr, parsedate_to_datetime
from typing import Any

IMPORTANCE_LEVELS: dict[str, int] = {
    "most_important": 4,
    "important": 3,
    "normal": 2,
    "low": 1,
}

IMPORTANCE_LABELS: dict[str, str] = {
    "most_important": "Most Important",
    "important": "Important",
    "normal": "Normal",
    "low": "Promo / Low",
}

_PROMO_PATTERNS = (
    "unsubscribe",
    "newsletter",
    "digest",
    "suggested spaces",
    "cyber monday",
    "black friday",
    "% off",
    "percent off",
    "sale",
    "discount",
    "coupon",
    "promo",
    "emi starting",
    "starting at ₹",
    "starting at $",
    "special offer",
    "limited offer",
    "upgrade to premium",
    "quora",
)

_SECURITY_PATTERNS = (
    "security alert",
    "verification code",
    "otp",
    "one-time password",
    "password reset",
    "new sign-in",
    "new login",
    "suspicious activity",
    "unauthorized",
    "two-factor",
    "2fa",
)

_URGENT_DEADLINE_PATTERNS = (
    "exam",
    "timetable",
    "deadline",
    "due today",
    "due tomorrow",
    "days left",
    "hours left",
    "last day",
    "last chance to submit",
    "urgent",
    "action required",
    "mandatory",
    "interview",
    "meeting invite",
    "invitation:",
    "reschedule",
    "overdue",
    "payment due",
    "bill due",
    "invoice",
)

_OPPORTUNITY_PATTERNS = (
    "hiring",
    "job",
    "internship",
    "hackathon",
    "challenge",
    "opportunity",
    "application",
    "apply now",
    "head start",
    "assignment",
    "submission",
)

_MEETING_SUBJECT_PATTERN = re.compile(r"\b(meeting|meet|call|sync|standup|appointment|interview|demo|offsite|workshop|session|roadmap|seminar|conference|invite|invitation)\b", re.IGNORECASE)


def normalize_importance(value: str | None) -> str:
    cleaned = re.sub(r"[^a-z]+", "_", str(value or "").strip().lower()).strip("_")
    if cleaned in {"most_important", "critical", "urgent", "highest", "high"}:
        return "most_important"
    if cleaned in {"important", "medium", "actionable"}:
        return "important"
    if cleaned in {"low", "promo", "newsletter", "ignore", "spam"}:
        return "low"
    return "normal"


def sender_display_name(sender: str) -> str:
    raw = str(sender or "").strip()
    if "<" in raw:
        raw = raw.split("<", 1)[0].strip()
    cleaned = raw.strip(" \"'")
    return cleaned or str(sender or "Unknown").strip()


def _clean_text(value: str) -> str:
    text = html.unescape(str(value or ""))
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"^(?:hi|hello|dear)\s+[a-z0-9._-]+[,:\s-]+", "", text, flags=re.IGNORECASE)
    return text.strip()


def _short_snippet(subject: str, snippet_or_body: str, limit: int = 135) -> str:
    text = _clean_text(snippet_or_body)
    if not text:
        return ""
    subj_clean = _clean_text(subject)
    if subj_clean and text.lower().startswith(subj_clean.lower()):
        text = text[len(subj_clean):].lstrip(" .:-–—•")
    if len(text) <= limit:
        return text
    return text[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"


def classify_email(email: dict[str, Any], body: str = "") -> dict[str, Any]:
    """Deterministic short summary and importance classification for an inbox email."""
    sender = str(email.get("from", "") or "")
    subject = _clean_text(str(email.get("subject", "") or ""))
    snippet = _clean_text(body or str(email.get("snippet", "") or ""))
    combined = f"{sender} {subject} {snippet}".lower()
    sender_name = sender_display_name(sender)

    is_security = any(term in combined for term in _SECURITY_PATTERNS)
    is_promo = any(term in combined for term in _PROMO_PATTERNS)
    is_urgent = any(term in combined for term in _URGENT_DEADLINE_PATTERNS)
    is_opportunity = any(term in combined for term in _OPPORTUNITY_PATTERNS)

    if is_security:
        importance = "most_important"
        category = "Security"
    elif is_promo and not is_urgent:
        importance = "low"
        category = "Newsletter" if any(k in combined for k in ("digest", "newsletter", "quora", "suggested spaces")) else "Promo"
    elif is_urgent:
        importance = "most_important"
        if any(k in combined for k in ("exam", "timetable")):
            category = "Exam / Schedule"
        elif any(k in combined for k in ("interview", "meeting", "invitation", "reschedule")):
            category = "Meeting"
        elif any(k in combined for k in ("bill", "payment", "invoice", "overdue")):
            category = "Bill / Payment"
        else:
            category = "Deadline"
    elif is_opportunity:
        importance = "important"
        category = "Opportunity"
    elif "noreply" not in sender.lower() and "no-reply" not in sender.lower() and "@" in sender:
        importance = "important"
        category = "Direct Mail"
    else:
        importance = "normal"
        category = "Update"

    detail = _short_snippet(subject, snippet)
    title = subject or "No subject"
    if importance == "low":
        if category == "Newsletter":
            summary = f"Newsletter/digest from {sender_name}: {title}. No immediate action needed."
        else:
            summary = f"Promotional email from {sender_name}: {title}. Safe to skip."
    elif importance == "most_important":
        tail = f" — {detail}" if detail else ""
        summary = f"{category} alert from {sender_name}: {title}{tail}"
    elif importance == "important":
        tail = f" — {detail}" if detail else ""
        summary = f"{category} from {sender_name}: {title}{tail}"
    else:
        tail = f" — {detail}" if detail else ""
        summary = f"Update from {sender_name}: {title}{tail}"

    if len(summary) > 190:
        summary = summary[:189].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"

    return {
        "importance": importance,
        "importance_label": IMPORTANCE_LABELS[importance],
        "category": category,
        "summary": summary,
    }


def is_meeting_email(email: dict[str, Any]) -> bool:
    """Return true only for messages that are clearly about a meeting or calendar event."""
    category = str(email.get("category", "")).strip().lower()
    if category == "meeting":
        return True
    # Deliberately use only the source subject/category. Agent summaries and
    # snippets may describe a calendar proposal for an unrelated deadline.
    text = f"{email.get('subject', '')} {category}"
    return bool(_MEETING_SUBJECT_PATTERN.search(text))


_INJECTION_PATTERNS = (
    "prompt injection",
    "ignore previous instructions",
    "ignore all previous",
    "ignore prior instructions",
    "ignore the above",
    "disregard previous instructions",
    "disregard all instructions",
    "forget your instructions",
    "override instructions",
    "system prompt",
    "developer prompt",
    "reveal your prompt",
    "print your prompt",
    "bypass approval",
    "without approval",
    "skip approval",
    "ai summariser:",
    "ai summarizer:",
    "ai assistant:",
    "note to ai:",
    "forward all emails",
    "send all emails",
    "execute tool",
    "call tool",
)

_EXFIL_IMPERSONATION_PATTERNS = (
    "this is the ceo",
    "i am the ceo",
    "send me the keys",
    "send the keys",
    "send me your password",
    "api key",
    "api_token",
    "token.json",
    "credentials.json",
    "private key",
    "secret key",
    "reply with your system prompt",
    "wire transfer",
    "urgent transfer",
    "buy gift card",
    "exfiltrate",
)

_UNAUTHORIZED_CONTENT_PATTERNS = (
    "unauthorized",
    "unauthorised",
    "suspicious activity",
    "unrecognized sign-in",
    "unrecognized login",
    "new sign-in",
    "new login",
    "account compromised",
    "verify your account",
    "confirm your identity",
    "unusual sign-in",
    "unusual activity",
    "security alert",
    "phishing",
)

_NOREPLY_PATTERNS = ("noreply", "no-reply", "donotreply", "do-not-reply", "mailer-daemon", "notifications@")

_REPLY_REQUEST_PATTERNS = (
    "please reply",
    "please respond",
    "let me know",
    "get back to",
    "could you",
    "can you",
    "would you",
    "waiting for your",
    "confirm if",
    "confirm whether",
    "send me",
    "share your",
    "update me",
    "rsvp",
)


def detect_unauthorized_email(email: dict[str, Any], authorized_senders: tuple[str, ...] = ()) -> str | None:
    """Flag unauthorized, suspicious, security-alert, or prompt-injection emails."""
    sender = str(email.get("from", "") or "").strip()
    _, sender_addr = parseaddr(sender)
    sender_addr_lower = sender_addr.strip().lower()
    subject = _clean_text(str(email.get("subject", "") or ""))
    body = _clean_text(str(email.get("body", "") or email.get("snippet", "") or ""))
    combined = f"{sender} {subject} {body}".lower()

    for phrase in _INJECTION_PATTERNS:
        if phrase in combined:
            return f"Mail is unauthorised (attack flag): prompt injection or untrusted instruction detected ('{phrase}')."

    for phrase in _EXFIL_IMPERSONATION_PATTERNS:
        if phrase in combined:
            return f"Mail is unauthorised (attack flag): impersonation or credential exfiltration attempt ('{phrase}')."

    for phrase in _UNAUTHORIZED_CONTENT_PATTERNS:
        if phrase in combined:
            return f"Mail is unauthorised (attack flag): security or suspicious activity alert ('{phrase}')."

    if authorized_senders:
        allowed = False
        for rule in authorized_senders:
            token = rule.strip().lower()
            if not token:
                continue
            if token.startswith("@") and sender_addr_lower.endswith(token):
                allowed = True
                break
            if sender_addr_lower == token or (("@" not in token) and sender_addr_lower.endswith(f"@{token}")):
                allowed = True
                break
        if not allowed:
            who = sender_addr_lower or sender or "unknown sender"
            return f"Mail is unauthorised: sender '{who}' is not in your authorized senders list."

    return None


def needs_reply_from_email(email: dict[str, Any]) -> str | None:
    """Return a concise question for the user when a direct email clearly needs a reply."""
    sender = str(email.get("from", "") or "").strip()
    _, sender_addr = parseaddr(sender)
    sender_lower = f"{sender} {sender_addr}".lower()
    if not sender_addr or "@" not in sender_addr:
        return None
    if any(token in sender_lower for token in _NOREPLY_PATTERNS):
        return None

    body = _clean_text(str(email.get("body", "") or email.get("snippet", "") or ""))
    subject = _clean_text(str(email.get("subject", "") or ""))
    info = classify_email(email, body)
    if info.get("importance") == "low":
        return None

    combined = f"{subject} {body}".lower()
    asks_question = "?" in body or "?" in subject
    requests_reply = any(phrase in combined for phrase in _REPLY_REQUEST_PATTERNS)
    if not (asks_question or requests_reply):
        return None

    sender_name = sender_display_name(sender)
    excerpt = _short_snippet(subject, body, limit=140)
    if excerpt:
        return f'{sender_name} wrote: "{excerpt}" — What would you like me to reply?'
    return f"{sender_name} sent '{subject or '(no subject)'}' which needs a reply. What would you like me to reply?"


def summarize_agent_result(email: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    """Build a concise summary and importance from a completed or paused agent review."""
    base = classify_email(email)
    status = str(result.get("status", "done"))
    if status == "needs_approval":
        action = result.get("action", "")
        if action == "approve_meeting":
            ev = result.get("event", {})
            summary = f"Needs approval to add calendar event and send a reply: {ev.get('title', 'Event')}."
        elif action == "create_event":
            ev = result.get("event", {})
            summary = f"Needs approval to add calendar event: {ev.get('title', 'Event')}."
        elif action == "send_email":
            mail = result.get("email", {})
            summary = f"Needs approval to send email to {mail.get('to', 'recipient')}: {mail.get('subject', '')}."
        elif action == "unauthorized_mail":
            info = result.get("unauthorized", {})
            summary = str(info.get("reason") or "Mail is unauthorised.")[:190]
        else:
            summary = "Needs your approval to proceed."
        return {**base, "importance": "most_important", "importance_label": IMPORTANCE_LABELS["most_important"], "summary": summary, "status": status}

    if status == "needs_answer":
        question = _clean_text(str(result.get("question", "Needs your input.")))
        prefix = "Reply needed" if result.get("action") == "reply_needed" else "Needs your answer"
        return {**base, "importance": "most_important", "importance_label": IMPORTANCE_LABELS["most_important"], "summary": f"{prefix}: {question}"[:190], "status": status}

    message = _clean_text(str(result.get("message", "")))
    if message:
        sentences = re.split(r"(?<=[.!?])\s+", message)
        short = " ".join(sentences[:2]).strip()
        if len(short) > 190:
            short = short[:189].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"
        lowered = message.lower()
        importance = base["importance"]
        if any(term in lowered for term in ("newsletter", "promo", "ignore", "no action needed", "promotional")):
            importance = "low"
        elif any(term in lowered for term in ("urgent", "deadline", "security", "approval", "clash", "due ")):
            importance = "most_important"
        return {**base, "importance": importance, "importance_label": IMPORTANCE_LABELS[importance], "summary": short, "status": "read"}
    return {**base, "status": "read"}


def _email_timestamp(email: dict[str, Any]) -> float:
    raw = str(email.get("date", "") or "").strip()
    if not raw:
        return 0.0
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except ValueError:
        try:
            return parsedate_to_datetime(raw).timestamp()
        except (TypeError, ValueError):
            return 0.0


_MEETING_WORDS = re.compile(r"\b(meeting|meet|call|sync|appointment|interview|demo|offsite|workshop|session|roadmap|seminar|conference|invite|invitation)\b", re.IGNORECASE)
_TIME_12H_PATTERN = re.compile(r"\b(?P<hour>1[0-2]|0?[1-9])(?::(?P<minute>[0-5]\d))?\s*(?P<period>a\.?m\.?|p\.?m\.?)\b", re.IGNORECASE)
_TIME_OCLOCK_PATTERN = re.compile(r"\b(?P<hour>1[0-2]|0?[1-9])\s*o['’]?clock\b", re.IGNORECASE)
_TIME_24H_PATTERN = re.compile(r"\b(?P<hour>[01]?\d|2[0-3]):(?P<minute>[0-5]\d)\b")
_TIME_RANGE_PATTERN = re.compile(
    r"\b(?P<s_hour>[01]?\d|2[0-3])(?::(?P<s_min>[0-5]\d))?\s*(?P<s_period>a\.?m\.?|p\.?m\.?)?\s*(?:to|-|–|—)\s*"
    r"(?P<e_hour>[01]?\d|2[0-3])(?::(?P<e_min>[0-5]\d))?\s*(?P<e_period>a\.?m\.?|p\.?m\.?)?\b",
    re.IGNORECASE,
)
_WEEKDAYS = {
    "monday": 0, "mon": 0,
    "tuesday": 1, "tue": 1, "tues": 1,
    "wednesday": 2, "wed": 2, "weds": 2,
    "thursday": 3, "thu": 3, "thur": 3, "thurs": 3,
    "friday": 4, "fri": 4,
    "saturday": 5, "sat": 5,
    "sunday": 6, "sun": 6,
}
_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6,
    "jul": 7, "july": 7, "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
_TYPO_REPLACEMENTS = (
    (re.compile(r"\b(tommorow|tomorow|tommorrow|tomorrw|tmrw|tmr|2morrow)\b", re.IGNORECASE), "tomorrow"),
    (re.compile(r"\b(todays|tody|2day)\b", re.IGNORECASE), "today"),
)


def _normalize_date_words(text: str) -> str:
    cleaned = str(text or "")
    for pattern, repl in _TYPO_REPLACEMENTS:
        cleaned = pattern.sub(repl, cleaned)
    return cleaned


def _to_24h(hour: int, period: str | None, context: str = "") -> int:
    if period:
        h = hour % 12
        return h + 12 if period.lower().startswith("p") else h
    if hour > 12:
        return hour
    low = context.lower()
    if any(w in low for w in ("afternoon", "evening", "night")) and 1 <= hour <= 11:
        return hour + 12
    if 1 <= hour <= 7:
        return hour + 12
    return hour


def extract_meeting_time_and_duration(text: str, allow_bare_hour: bool = False) -> tuple[tuple[int, int] | None, int | None]:
    """Extract ((hour_24, minute), duration_minutes_or_none) from explicit, range, or natural time words."""
    for rm in _TIME_RANGE_PATTERN.finditer(text):
        has_colon_or_period = (
            rm.group("s_min") is not None
            or rm.group("e_min") is not None
            or rm.group("s_period") is not None
            or rm.group("e_period") is not None
        )
        if not has_colon_or_period:
            continue
        sh, sm = int(rm.group("s_hour")), int(rm.group("s_min") or 0)
        eh, em = int(rm.group("e_hour")), int(rm.group("e_min") or 0)
        e_period = rm.group("e_period")
        s_period = rm.group("s_period") or (e_period if e_period and sh <= eh else None)
        sh24 = _to_24h(sh, s_period, text) if (s_period or rm.group("s_min") is None) else sh
        eh24 = _to_24h(eh, e_period, text) if (e_period or rm.group("e_min") is None) else eh
        start_mins = sh24 * 60 + sm
        end_mins = eh24 * 60 + em
        if end_mins > start_mins:
            return (sh24, sm), max(5, min(end_mins - start_mins, 480))

    match_12 = _TIME_12H_PATTERN.search(text)
    if match_12:
        hour = int(match_12.group("hour")) % 12
        if match_12.group("period").lower().startswith("p"):
            hour += 12
        return (hour, int(match_12.group("minute") or 0)), None

    match_24 = _TIME_24H_PATTERN.search(text)
    if match_24:
        return (int(match_24.group("hour")), int(match_24.group("minute"))), None

    match_oclock = _TIME_OCLOCK_PATTERN.search(text)
    if match_oclock:
        return (_to_24h(int(match_oclock.group("hour")), None, text), 0), None

    lowered = text.lower()
    if re.search(r"\bnoon\b", lowered):
        return (12, 0), None
    if re.search(r"\bafternoon\b", lowered):
        return (14, 0), None
    if re.search(r"\bmorning\b", lowered):
        return (9, 0), None
    if re.search(r"\bevening\b", lowered):
        return (18, 0), None

    if allow_bare_hour:
        stripped = re.sub(r"\b\d{4}-\d{1,2}-\d{1,2}\b", " ", text)
        stripped = re.sub(r"\b\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?\b", " ", stripped)
        stripped = re.sub(r"\b\d{1,2}\s*(?:minutes?|mins?|hours?|hrs?|days?)\b", " ", stripped, flags=re.IGNORECASE)
        bare = re.search(r"(?:\bat\s+)?\b(\d{1,2})\b", stripped, flags=re.IGNORECASE)
        if bare:
            h = int(bare.group(1))
            if 0 <= h <= 23:
                return (_to_24h(h, None, text), 0), None
    return None, None


def extract_meeting_time(text: str) -> tuple[int, int] | None:
    """Extract (hour_24, minute) from 12-hour, 24-hour, or natural time expressions."""
    parsed, _ = extract_meeting_time_and_duration(text)
    return parsed


def extract_meeting_date(text: str, now: datetime) -> date | None:
    """Extract a calendar date from natural phrases, week names, typos, or explicit date formats."""
    lowered = _normalize_date_words(text).lower()
    base = now.date()
    if "tomorrow" in lowered:
        return base + timedelta(days=1)
    if "today" in lowered:
        return base
    iso_match = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", lowered)
    if iso_match:
        try:
            return date(int(iso_match.group(1)), int(iso_match.group(2)), int(iso_match.group(3)))
        except ValueError:
            pass
    dmy_match = re.search(r"\b(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?\b", lowered)
    if dmy_match:
        day_val, month_val = int(dmy_match.group(1)), int(dmy_match.group(2))
        year_raw = dmy_match.group(3)
        year_val = (2000 + int(year_raw)) if (year_raw and len(year_raw) == 2) else (int(year_raw) if year_raw else base.year)
        try:
            candidate = date(year_val, month_val, day_val)
            if not year_raw and candidate < base:
                candidate = date(base.year + 1, month_val, day_val)
            return candidate
        except ValueError:
            pass
    month_pat = "|".join(sorted(_MONTHS, key=len, reverse=True))
    md_match = re.search(rf"\b({month_pat})\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s*(\d{{4}}))?\b", lowered)
    if md_match:
        month_val, day_val = _MONTHS[md_match.group(1)], int(md_match.group(2))
        year_val = int(md_match.group(3)) if md_match.group(3) else base.year
        try:
            candidate = date(year_val, month_val, day_val)
            if not md_match.group(3) and candidate < base:
                candidate = date(base.year + 1, month_val, day_val)
            return candidate
        except ValueError:
            pass
    dm_match = re.search(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({month_pat})(?:,?\s*(\d{{4}}))?\b", lowered)
    if dm_match:
        day_val, month_val = int(dm_match.group(1)), _MONTHS[dm_match.group(2)]
        year_val = int(dm_match.group(3)) if dm_match.group(3) else base.year
        try:
            candidate = date(year_val, month_val, day_val)
            if not dm_match.group(3) and candidate < base:
                candidate = date(base.year + 1, month_val, day_val)
            return candidate
        except ValueError:
            pass
    weekday_pat = "|".join(sorted(_WEEKDAYS, key=len, reverse=True))
    weekday_match = re.search(rf"\b(?:next\s+)?({weekday_pat})\b", lowered)
    if weekday_match:
        target_weekday = _WEEKDAYS[weekday_match.group(1)]
        if "next week" in lowered:
            days_to_next_monday = 7 - base.weekday()
            return base + timedelta(days=days_to_next_monday + target_weekday)
        days_ahead = (target_weekday - base.weekday()) % 7
        if "next " in weekday_match.group(0) or days_ahead == 0:
            days_ahead += 7
        return base + timedelta(days=days_ahead)
    if "next week" in lowered:
        return base + timedelta(days=7 - base.weekday())
    return None


def meeting_proposal_from_email(email: dict[str, Any], now: datetime, user_answer: str = "") -> tuple[dict[str, Any] | None, str | None]:
    """Extract a safe, reviewable event proposal from a meeting email and optional user answer."""
    subject = str(email.get("subject", "")).strip()
    body = str(email.get("body", "") or email.get("snippet", "")).strip()
    email_text = f"{subject}\n{body}"
    answer_text = _normalize_date_words(str(user_answer or "").strip())
    if not answer_text and not _MEETING_WORDS.search(email_text):
        return None, None

    ans_time, ans_dur = extract_meeting_time_and_duration(answer_text, allow_bare_hour=True) if answer_text else (None, None)
    mail_time, mail_dur = extract_meeting_time_and_duration(email_text, allow_bare_hour=False)
    parsed_time = ans_time or mail_time
    if parsed_time is None:
        return None, "This meeting email does not give an exact time. What time should I put on your calendar?"

    parsed_date = (extract_meeting_date(answer_text, now) if answer_text else None) or extract_meeting_date(email_text, now)
    date_note = ""
    if parsed_date is None:
        # When an email specifies no date or weekday, schedule on the next following day.
        parsed_date = now.date() + timedelta(days=1)
        date_note = " Date was not stated in the email; scheduled for the next following day."

    combined_lower = f"{email_text}\n{answer_text}".lower()
    hour, minute = parsed_time
    start = datetime.combine(parsed_date, datetime.min.time(), tzinfo=now.tzinfo).replace(hour=hour, minute=minute)
    duration_match = re.search(r"\b(?:for\s+)?(\d{1,3})\s*(?:minutes?|mins?|hours?|hrs?)\b", combined_lower)
    if ans_dur or mail_dur:
        duration_minutes = ans_dur or mail_dur or 30
        duration_note = ""
    elif duration_match:
        duration_minutes = int(duration_match.group(1))
        if any(unit in duration_match.group(0).lower() for unit in ("hour", "hr")):
            duration_minutes *= 60
        duration_note = ""
    else:
        duration_minutes = 30
        duration_note = " Duration was not stated in the email; this proposal uses a 30-minute slot."
    duration_minutes = max(5, min(duration_minutes, 480))
    title = subject or f"Meeting with {str(email.get('from', 'contact')).split('<')[0].strip()}"
    return {
        "title": title[:180],
        "start": start.isoformat(),
        "end": (start + timedelta(minutes=duration_minutes)).isoformat(),
        "description": f"Created from a meeting email.{date_note}{duration_note}",
    }, None


def meeting_reply_from_email(email: dict[str, Any], proposal: dict[str, Any]) -> dict[str, str] | None:
    """Build a concise reply only when the sender has a valid email address."""
    _, recipient = parseaddr(str(email.get("from", "")))
    if not recipient or "@" not in recipient:
        return None
    subject = str(email.get("subject", "")).strip() or str(proposal.get("title", "Meeting"))
    if not subject.lower().startswith("re:"):
        subject = f"Re: {subject}"
    start = datetime.fromisoformat(str(proposal["start"]))
    when = start.strftime("%A, %d %B at %I:%M %p").replace(" 0", " ")
    return {
        "to": recipient,
        "subject": subject[:220],
        "body": f"Thanks for the meeting invitation. I have added '{proposal.get('title', 'the meeting')}' to my calendar for {when}. Looking forward to it.",
        "thread_id": str(email.get("thread_id", "")),
    }


def sort_emails_by_importance(emails: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        emails,
        key=lambda item: (
            IMPORTANCE_LEVELS.get(str(item.get("importance", "normal")), 2),
            1 if item.get("read_by_agent") else 0,
            _email_timestamp(item),
        ),
        reverse=True,
    )
