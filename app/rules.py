"""Park Assist business rules.

Pure functions only: no HTTP, no database. Every rule here can be read and
tested on its own. If you want to know "how does Park Assist decide X?",
the answer is in this file.
"""

import re
from datetime import UTC, datetime, timedelta, timezone

# ---------------------------------------------------------------- time ----
# Why: we STORE everything in UTC (no timezone confusion in the database) and
# only convert to India time when showing it to a human.
# India has no daylight saving, so a fixed +05:30 offset is always correct.
# (Using the "Asia/Kolkata" name would need the tzdata package on Windows.)
IST = timezone(timedelta(hours=5, minutes=30), "IST")


def utc_now() -> datetime:
    return datetime.now(UTC)


def to_utc_iso(moment: datetime) -> str:
    """Format a time-zone-aware datetime as UTC ISO-8601 (whole seconds)."""
    if moment.tzinfo is None:
        raise ValueError("naive datetime: a timezone is required")
    return moment.astimezone(UTC).replace(microsecond=0).isoformat()


def parse_utc(text: str) -> datetime:
    """Read an ISO-8601 string (must include a timezone) and return it in UTC."""
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        raise ValueError("naive timestamp: a timezone is required")
    return moment.astimezone(UTC)


def format_ist(text: str) -> str:
    """Show a stored UTC timestamp to a human in India time."""
    return parse_utc(text).astimezone(IST).strftime("%d %b %Y, %I:%M:%S %p IST")


# -------------------------------------------------------------- plates ----
# Plain Indian state plates: MH12AB1234, DL1CAB1234, KA05MN9999 ...
STATE_PLATE = re.compile(r"[A-Z]{2}[0-9]{1,2}[A-HJ-NP-Z]{0,3}[0-9]{4}")
# Bharat (BH) series: 22BH1234AA
BH_PLATE = re.compile(r"[0-9]{2}BH[0-9]{4}[A-HJ-NP-Z]{1,2}")


def is_valid_plate(normalized: str) -> bool:
    """Quality gate: does this look like a real Indian plate?"""
    return bool(STATE_PLATE.fullmatch(normalized) or BH_PLATE.fullmatch(normalized))


def normalize_plate(raw: str | None) -> str:
    """Clean a plate for matching: uppercase, no spaces or hyphens.

    A leading "IND" (printed on HSRP plates) is removed ONLY if what remains
    is a valid plate.

    Why we never swap O/0 or I/1: a wrong guess could match the wrong car
    and charge the wrong driver. If a plate is unreadable it fails
    `is_valid_plate` and goes to the Review Queue for a human.
    """
    text = re.sub(r"[\s\-]", "", raw or "").upper()
    if text.startswith("IND") and is_valid_plate(text[3:]):
        text = text[3:]
    return text


# ------------------------------------------------------------ duration ----
def duration_seconds(entry_at: str, exit_at: str) -> int:
    """Whole seconds parked. Works across midnight because both times are UTC.

    Why we refuse exit < entry: it means a wrong match or a bad clock.
    The caller sends it to the Review Queue instead of storing a negative stay.
    """
    seconds = (parse_utc(exit_at) - parse_utc(entry_at)).total_seconds()
    if seconds < 0:
        raise ValueError("exit_at is earlier than entry_at")
    return int(seconds)


# ----------------------------------------------------------- heartbeat ----
HEARTBEAT_MAX_AGE_SECONDS = 10


def heartbeat_is_fresh(last_heartbeat_at: str | None, now: datetime) -> bool:
    """Is the camera's last "I'm alive" signal recent enough to trust?

    Never heard from it (None), e.g. right after a server restart -> not fresh.
    Exactly 10 seconds old still counts as fresh; older does not.
    """
    if last_heartbeat_at is None:
        return False
    age = (now - parse_utc(last_heartbeat_at)).total_seconds()
    return age <= HEARTBEAT_MAX_AGE_SECONDS


def public_slot_state(stored_state: str, camera_is_fresh: bool) -> str:
    """What drivers see. A stale camera means we do NOT know, so say 'unknown'.

    Why: showing an old 'available' could send a driver to a taken bay.
    """
    return stored_state if camera_is_fresh else "unknown"
