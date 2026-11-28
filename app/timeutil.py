"""Time helpers.

All persistence uses timezone-aware UTC ISO-8601 strings. Display uses WIB
(Asia/Jakarta, UTC+7, no DST). The submit window is compared as
`start <= t < end` per the official schedule.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .constants import COMPETITION_TIMEZONE, SUBMIT_WINDOW_END, SUBMIT_WINDOW_START

try:  # pragma: no cover - zoneinfo exists on 3.9+ but tzdata may be absent
    from zoneinfo import ZoneInfo

    WIB = ZoneInfo(COMPETITION_TIMEZONE)
except Exception:  # pragma: no cover
    WIB = timezone(timedelta(hours=7), "WIB")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def now_iso() -> str:
    """Current UTC time as an ISO-8601 string with a trailing ``Z``."""
    return utcnow().replace(microsecond=0).isoformat().replace("+00:00", "Z")


def to_iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def to_wib(value: datetime | str | None) -> str:
    """Render an instant in WIB for humans: ``2026-11-28 12:35 WIB``."""
    dt = parse_iso(value) if isinstance(value, str) else value
    if dt is None:
        return "-"
    return dt.astimezone(WIB).strftime("%Y-%m-%d %H:%M WIB")


def submit_window() -> tuple[datetime, datetime]:
    start = parse_iso(SUBMIT_WINDOW_START)
    end = parse_iso(SUBMIT_WINDOW_END)
    assert start is not None and end is not None
    return start, end


def in_submit_window(moment: datetime | None = None) -> bool:
    """Inclusive start, exclusive end."""
    start, end = submit_window()
    moment = moment or utcnow()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return start <= moment < end


def window_state(moment: datetime | None = None) -> str:
    start, end = submit_window()
    moment = moment or utcnow()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    if moment < start:
        return "BEFORE"
    if moment >= end:
        return "AFTER"
    return "OPEN"


def countdown(moment: datetime | None = None) -> str:
    start, end = submit_window()
    moment = moment or utcnow()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    target, label = (start, "sampai submit dibuka") if moment < start else (end, "sampai submit ditutup")
    delta = target - moment
    total = int(delta.total_seconds())
    if total <= 0:
        return "0 detik"
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    parts = []
    if days:
        parts.append(f"{days}h")
    if hours:
        parts.append(f"{hours}j")
    parts.append(f"{minutes}m")
    return f"{' '.join(parts)} {label}"
