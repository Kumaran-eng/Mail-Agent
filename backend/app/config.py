from __future__ import annotations

import importlib.resources
import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")

_COUNTRY_ALIASES = {
    "usa": "US",
    "u.s.": "US",
    "u.s.a.": "US",
    "united states of america": "US",
    "uk": "GB",
    "u.k.": "GB",
    "great britain": "GB",
    "england": "GB",
    "uae": "AE",
    "south korea": "KR",
    "russia": "RU",
    "vietnam": "VN",
    "taiwan": "TW",
}


@lru_cache(maxsize=1)
def _country_timezone_tables() -> tuple[dict[str, str], dict[str, str]]:
    """Load ISO-3166 country names/codes and primary IANA timezones from tzdata."""
    zoneinfo_dir = importlib.resources.files("tzdata").joinpath("zoneinfo")
    name_to_code: dict[str, str] = {}
    for line in zoneinfo_dir.joinpath("iso3166.tab").read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#") or "\t" not in line:
            continue
        code, name = line.split("\t", 1)
        code = code.strip().upper()
        name_to_code[code.lower()] = code
        name_to_code[name.strip().lower()] = code

    code_to_zone: dict[str, str] = {}
    for line in zoneinfo_dir.joinpath("zone1970.tab").read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        codes, zone = parts[0], parts[2].strip()
        for raw_code in codes.split(","):
            code = raw_code.strip().upper()
            code_to_zone.setdefault(code, zone)
    return name_to_code, code_to_zone


def resolve_timezone(country: str = "", timezone_override: str = "") -> str:
    """Resolve an IANA timezone from explicit TIMEZONE or a COUNTRY name/code."""
    tz_override = timezone_override.strip()
    if tz_override:
        try:
            ZoneInfo(tz_override)
        except ZoneInfoNotFoundError as error:
            raise ValueError(f"Unknown TIMEZONE '{tz_override}' in .env.") from error
        return tz_override

    cleaned = " ".join(country.strip().split())
    if not cleaned:
        return "Asia/Kolkata"

    lowered = cleaned.lower()
    name_to_code, code_to_zone = _country_timezone_tables()
    code = _COUNTRY_ALIASES.get(lowered) or name_to_code.get(lowered)
    if not code or code not in code_to_zone:
        raise ValueError(f"Unknown COUNTRY '{country}' in .env. Set a valid country name/code or TIMEZONE.")
    zone = code_to_zone[code]
    ZoneInfo(zone)
    return zone


_COUNTRY = os.getenv("COUNTRY", "India").strip() or "India"
_TIMEZONE = resolve_timezone(_COUNTRY, os.getenv("TIMEZONE", ""))


@dataclass(frozen=True)
class Settings:
    api_token: str = os.getenv("API_TOKEN", "")
    # Local dashboard requests are frequent (digest, approvals, calendar, tasks).
    # Keep the default high enough for normal use while still limiting runaway clients.
    api_rate_limit_per_minute: int = max(60, int(os.getenv("API_RATE_LIMIT_PER_MINUTE", "600")))
    llm_provider: str = os.getenv("LLM_PROVIDER", "groq").strip().lower() or "groq"
    groq_api_key: str = os.getenv("GROQ_API_KEY", "").strip()
    groq_base_url: str = os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/")
    groq_model: str = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b").strip() or "openai/gpt-oss-120b"
    groq_timeout_seconds: float = float(os.getenv("GROQ_TIMEOUT_SECONDS", "60"))
    groq_max_tokens: int = max(256, int(os.getenv("GROQ_MAX_TOKENS", "2048")))
    groq_reasoning_effort: str = (
        os.getenv("GROQ_REASONING_EFFORT", "low").strip().lower()
        if os.getenv("GROQ_REASONING_EFFORT", "low").strip().lower() in {"low", "medium", "high"}
        else "low"
    )
    ollama_base_url: str = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
    ollama_model: str = os.getenv("OLLAMA_MODEL", "qwen3:4b")
    ollama_timeout_seconds: float = float(os.getenv("OLLAMA_TIMEOUT_SECONDS", "120"))
    ollama_max_tokens: int = max(64, int(os.getenv("OLLAMA_MAX_TOKENS", "384")))
    country: str = _COUNTRY
    timezone: str = _TIMEZONE
    use_google_provider: bool = os.getenv("GOOGLE_PROVIDER", "true").lower() == "true"
    auto_inbox_triage: bool = os.getenv("AUTO_INBOX_TRIAGE", "false").lower() == "true"
    inbox_poll_seconds: int = max(30, int(os.getenv("INBOX_POLL_SECONDS", "30")))
    inbox_work_per_cycle: int = max(1, min(10, int(os.getenv("INBOX_WORK_PER_CYCLE", "3"))))
    authorized_senders: tuple[str, ...] = tuple(
        item.strip().lower()
        for item in os.getenv("AUTHORIZED_SENDERS", "").split(",")
        if item.strip()
    )


settings = Settings()


def get_zoneinfo(timezone_name: str | None = None) -> ZoneInfo:
    return ZoneInfo(timezone_name or settings.timezone)


def local_now(timezone_name: str | None = None) -> datetime:
    return datetime.now(get_zoneinfo(timezone_name))


def today_bounds(now: datetime | None = None, timezone_name: str | None = None) -> tuple[datetime, datetime]:
    tz = get_zoneinfo(timezone_name)
    current = (now or datetime.now(tz)).astimezone(tz)
    start = current.replace(hour=0, minute=0, second=0, microsecond=0)
    return start, start + timedelta(days=1)


def format_utc_offset(dt: datetime) -> str:
    offset = dt.utcoffset() or timedelta(0)
    total_minutes = int(offset.total_seconds() // 60)
    sign = "+" if total_minutes >= 0 else "-"
    hours, minutes = divmod(abs(total_minutes), 60)
    return f"{sign}{hours:02d}:{minutes:02d}"

