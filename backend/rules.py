"""Park Assist business rules (PDR invariants).

Pure functions and small classes only: no camera, no AI model, no Supabase.
If you want to know "how does Park Assist decide X?", the answer is in this file,
and every rule here is covered by `backend/tests/test_rules.py`.
"""

from __future__ import annotations

import re
import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

# ------------------------------------------------------------------ time ----
# Why: we STORE everything in UTC (one unambiguous clock in the database) and only
# convert to India time when a human reads it. `tzdata` provides Asia/Kolkata on Windows.
IST = ZoneInfo("Asia/Kolkata")


def utc_now() -> datetime:
    return datetime.now(UTC)


def as_utc(moment: datetime | str) -> datetime:
    """Accept an aware datetime or an ISO-8601 string with a timezone; return it in UTC."""
    if isinstance(moment, str):
        moment = datetime.fromisoformat(moment.replace("Z", "+00:00"))
    if moment.tzinfo is None:
        # Why: a naive time could be IST or UTC; guessing would shift a stay by 5.5 hours.
        raise ValueError("naive datetime: a timezone is required")
    return moment.astimezone(UTC)


def to_utc_iso(moment: datetime | str) -> str:
    """UTC ISO-8601 text, the only format we store (e.g. '2026-12-06T18:30:00+00:00')."""
    return as_utc(moment).isoformat()


def format_ist(moment: datetime | str) -> str:
    """Show a stored UTC time to a human in India time."""
    return as_utc(moment).astimezone(IST).strftime("%d %b %Y, %I:%M:%S %p IST")


def duration_seconds(entry_at: datetime | str, exit_at: datetime | str) -> int:
    """Exact whole seconds parked. Correct across midnight because both ends are UTC.

    Never negative: the database also refuses exit_at < entry_at, and the exit handler
    sends such a pair to the Review Queue rather than storing it.
    """
    return max(0, int((as_utc(exit_at) - as_utc(entry_at)).total_seconds()))


HEARTBEAT_MAX_AGE_SECONDS = 10


def heartbeat_is_fresh(row: dict | None, now: datetime | None = None) -> bool:
    """Is a camera alive? Needs is_active AND a last_seen_at no older than 10 s.

    Why: a frame left in storage by a phone that stopped is old news; processing it would
    report stale bays as if they were live.
    """
    if not row or not row.get("is_active") or not row.get("last_seen_at"):
        return False
    age = ((now or utc_now()) - as_utc(row["last_seen_at"])).total_seconds()
    return age <= HEARTBEAT_MAX_AGE_SECONDS


# ---------------------------------------------------------------- plates ----
# Indian state plates: KA05MN1234, DL1CAB1234, MH12AB1234 ... (no I or O in the series letters)
STATE_PLATE = re.compile(r"^[A-Z]{2}[0-9]{1,2}[A-HJ-NP-Z]{0,3}[0-9]{4}$")
# Bharat (BH) series: 22BH1234AA
BH_PLATE = re.compile(r"^[0-9]{2}BH[0-9]{4}[A-HJ-NP-Z]{1,2}$")

MIN_OCR_CONFIDENCE = 0.75


def is_valid_plate(normalized: str) -> bool:
    return bool(STATE_PLATE.match(normalized) or BH_PLATE.match(normalized))


def normalize_plate(raw: str | None) -> str:
    """Uppercase, no whitespace or hyphens. A leading 'IND' (HSRP strip) is removed only
    when what remains is a valid plate.

    Why we NEVER swap O<->0 or I<->1: a "fixed" plate could match a different car and
    bill the wrong driver. An ambiguous read fails the regex and goes to a human instead.
    """
    text = re.sub(r"[\s\-]", "", raw or "").upper()
    if text.startswith("IND") and is_valid_plate(text[3:]):
        text = text[3:]
    return text


@dataclass(frozen=True)
class PlateCheck:
    plate_raw: str  # exactly what OCR read; stored untouched
    plate_normalized: str
    confidence: float
    valid: bool  # False -> Review Queue, never a session


def check_plate(raw: str | None, confidence: float, min_confidence: float = MIN_OCR_CONFIDENCE) -> PlateCheck:
    """Quality gate: a plate is trusted only if it is a valid Indian format AND OCR is sure."""
    normalized = normalize_plate(raw)
    valid = is_valid_plate(normalized) and confidence >= min_confidence
    return PlateCheck(raw or "", normalized, float(confidence), valid)


# --------------------------------------------------------- event routing ----
# The entry/exit decisions are pure, so they are tested without a database.
# db.py only carries out what these functions decide.
REASON_BAD_PLATE = "low_confidence_or_invalid_plate"
REASON_DUPLICATE = "duplicate_active_session"
REASON_UNMATCHED = "unmatched_exit"
REASON_EXIT_BEFORE_ENTRY = "exit_before_entry"


@dataclass(frozen=True)
class Decision:
    action: str  # 'open_session' | 'close_session' | 'review'
    reason: str | None = None


def decide_entry(plate: PlateCheck, has_active_session: bool) -> Decision:
    if not plate.valid:
        return Decision("review", REASON_BAD_PLATE)
    if has_active_session:
        # Why: one active session per plate. A second entry is a misread or a cloned plate.
        return Decision("review", REASON_DUPLICATE)
    return Decision("open_session")


def decide_exit(plate: PlateCheck, active_entry_at: datetime | str | None, exit_at: datetime | str) -> Decision:
    if not plate.valid:
        return Decision("review", REASON_BAD_PLATE)
    if active_entry_at is None:
        return Decision("review", REASON_UNMATCHED)
    if as_utc(exit_at) < as_utc(active_entry_at):
        # Why: a negative stay means a wrong match or a bad clock; a human decides.
        return Decision("review", REASON_EXIT_BEFORE_ENTRY)
    return Decision("close_session")


# Fixed namespace so the same event always produces the same UUID (safe retries).
EVENT_NAMESPACE = uuid.UUID("6f1c2a3e-5b7d-4e2f-9a10-7c3d8e9f0a11")


def make_event_uuid(facility_id: str, role: str, plate_raw: str, occurred_at: datetime | str) -> str:
    """Deterministic per event: retrying the same read can never create a second row."""
    key = f"{facility_id}|{role}|{plate_raw}|{to_utc_iso(occurred_at)}"
    return str(uuid.uuid5(EVENT_NAMESPACE, key))


# ------------------------------------------------------------ slot debounce ----
class SlotDebouncer:
    """Turns jumpy per-frame sightings into steady bay states.

    available -> occupied needs 2 consecutive 'occupied' frames.
    occupied -> available needs 3 consecutive 'empty' frames.
    Both must also span `min_seconds`: frames can arrive every 0.3 s, and two pictures of the same
    instant prove no more than one. Frames come about 0.3-0.7 s apart, so a bay flips in about 0.5-1.5 s
    and a single wrong frame never flips it.
    Why slower to free a bay: a person walking past a parked car must not flip it to
    'available' and send a driver to a taken bay. A bay is 'unknown' until proven.
    """

    def __init__(self, occupy_frames: int = 2, vacate_frames: int = 3, min_seconds: float = 0.4):
        self.occupy_frames = occupy_frames
        self.vacate_frames = vacate_frames
        self.min_seconds = min_seconds
        self.reset()

    def reset(self) -> None:
        """Forget everything (new layout, or the camera went quiet)."""
        self._state: dict[str, str] = {}
        self._run: dict[str, tuple[bool, int, float]] = {}  # slot -> (what we keep seeing, how many frames, since)

    def update(self, seen: dict[str, bool], now: float) -> dict[str, str]:
        """`seen` = {slot_id: vehicle_inside_this_frame} at time `now` (s). Returns the committed state per slot."""
        for slot_id, occupied in seen.items():
            last, count, since = self._run.get(slot_id, (occupied, 0, now))
            count, since = (count + 1, since) if last == occupied else (1, now)
            self._run[slot_id] = (occupied, count, since)
            needed = self.occupy_frames if occupied else self.vacate_frames
            if count >= needed and now - since >= self.min_seconds:
                self._state[slot_id] = "occupied" if occupied else "available"
        return {slot_id: self._state.get(slot_id, "unknown") for slot_id in seen}


# ------------------------------------------------------------ plate voting ----
@dataclass(frozen=True)
class PlateVote:
    plate_raw: str
    confidence: float  # mean confidence of the agreeing reads (0 for an unreadable vote)


class PlateVoter:
    """Decides when a plate has really been read at the gate.

    * The same normalized text 3 times within `window` seconds -> one event.
    * After an event that plate is silent for `cooldown` seconds (15 s), so a car
      paused at the barrier does not open a stream of sessions.
    * Reads that keep disagreeing (>= `unreadable_reads` of them spanning >= `unreadable_seconds`)
      -> one event with the most common text and confidence 0, so the quality gate sends it
      to a human. We never guess. Such "unreadable" events also respect the cooldown.
    Only the SAME plate (or a near-miss of it) is silenced; a different car is read straight away.
    Why an 8 s window: on a slow uplink frames can still arrive ~1.5 s apart, so 5 reads span ~6-7 s.
    A shorter window made the "unreadable -> review" path unreachable.
    """

    def __init__(self, agree: int = 3, window: float = 8.0, cooldown: float = 15.0,
                 unreadable_reads: int = 5, unreadable_seconds: float = 4.0):
        self.agree, self.window, self.cooldown = agree, window, cooldown
        self.unreadable_reads, self.unreadable_seconds = unreadable_reads, unreadable_seconds
        self._reads: list[tuple[float, str, str, float]] = []  # (time, normalized, raw, confidence)
        self._last_event: dict[str, float] = {}  # normalized plate (or UNREADABLE) -> time of last event
        self.last_status = ""  # what the last update did, for the live log: '2/3', 'cooldown', ...

    UNREADABLE = "<unreadable>"

    def pending(self, now: float) -> bool:
        """Is a vote in progress? Then every frame must be read, even if the picture barely changed."""
        return any(now - r[0] <= self.window for r in self._reads)

    def _cooling(self, key: str, now: float) -> bool:
        last = self._last_event.get(key)
        return last is not None and now - last < self.cooldown

    def _near_cooling_plate(self, normalized: str, now: float) -> bool:
        """A read 1-2 characters away from a plate we just confirmed is that same car misread.

        Why: while a confirmed car still sits at the barrier, a repeated misread such as
        KA05MN1284 (for KA05MN1234) is a valid format and would open a phantom session.
        This only IGNORES such reads; it never turns them into another plate.
        """
        for plate, at in self._last_event.items():
            if (plate != self.UNREADABLE and now - at < self.cooldown and len(plate) == len(normalized)
                    and sum(a != b for a, b in zip(plate, normalized)) <= 2):
                return True
        return False

    def update(self, raw: str | None, confidence: float, now: float) -> PlateVote | None:
        self.last_status = "no text"
        if not raw:
            return None
        normalized = normalize_plate(raw)
        if not normalized:
            return None
        if self._near_cooling_plate(normalized, now):
            self.last_status = "cooldown"
            return None
        self._reads = [r for r in self._reads if now - r[0] <= self.window]
        self._reads.append((now, normalized, raw, confidence))

        agreeing = [r for r in self._reads if r[1] == normalized]
        self.last_status = f"{min(len(agreeing), self.agree)}/{self.agree}"
        if len(agreeing) >= self.agree:
            self._fire(normalized, now)
            return PlateVote(agreeing[-1][2], sum(r[3] for r in agreeing) / len(agreeing))

        span = now - self._reads[0][0]
        if (len(self._reads) >= self.unreadable_reads and span >= self.unreadable_seconds
                and not self._cooling(self.UNREADABLE, now)):
            text = Counter(r[2] for r in self._reads).most_common(1)[0][0]
            self.last_status = "unreadable"
            self._fire(self.UNREADABLE, now)
            return PlateVote(text, 0.0)
        return None

    def _fire(self, key: str, now: float) -> None:
        self._last_event[key] = now
        self._reads.clear()
        # Forget cooldowns that have expired so the dict never grows forever.
        self._last_event = {k: t for k, t in self._last_event.items() if now - t < self.cooldown}
