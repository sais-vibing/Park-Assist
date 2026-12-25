"""Tests for the PDR invariants. No camera, no AI model and no real Supabase needed."""

from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import rules
from db import ParkingStore

IST = timezone(timedelta(hours=5, minutes=30))


# ------------------------------------------------------------------ plates ----
@pytest.mark.parametrize("raw, expected", [
    ("KA 05 MN 1234", "KA05MN1234"),   # state plate with spaces
    ("dl-1c-ab-1234", "DL1CAB1234"),    # lowercase + hyphens
    ("MH12AB1234", "MH12AB1234"),
    ("22 BH 1234 AA", "22BH1234AA"),    # Bharat series
])
def test_valid_indian_plates(raw, expected):
    check = rules.check_plate(raw, 0.9)
    assert check.plate_normalized == expected
    assert check.valid
    assert check.plate_raw == raw  # raw text is never edited


def test_ind_prefix_stripped_only_when_rest_is_valid():
    assert rules.normalize_plate("IND KA05MN1234") == "KA05MN1234"
    assert rules.normalize_plate("IND22BH1234AA") == "22BH1234AA"
    # Remainder is not a plate -> keep the text as read (and the gate rejects it).
    assert rules.normalize_plate("INDXYZ") == "INDXYZ"
    assert not rules.check_plate("INDXYZ", 0.99).valid


@pytest.mark.parametrize("raw", [
    "KAO5MN1234",   # letter O where the district digit belongs
    "KA05MN12O4",   # letter O inside the 4-digit number
    "KA05MNI234",   # letter I inside the 4-digit number
    "KA05IO1234",   # I and O are never used as series letters
    "22BH1234IO",   # same rule for BH series letters
])
def test_ambiguous_o_and_i_are_rejected_never_coerced(raw):
    check = rules.check_plate(raw, 0.99)
    assert not check.valid
    assert check.plate_normalized == raw  # no silent O->0 / I->1 "fix"


def test_low_confidence_fails_the_quality_gate():
    assert rules.check_plate("KA05MN1234", 0.75).valid
    assert not rules.check_plate("KA05MN1234", 0.7499).valid


# -------------------------------------------------------------------- time ----
def test_duration_across_midnight_ist():
    entry = datetime(2026, 12, 6, 23, 50, 0, tzinfo=IST)
    exit_ = datetime(2026, 12, 7, 0, 10, 30, tzinfo=IST)
    assert rules.duration_seconds(entry, exit_) == 20 * 60 + 30


def test_duration_accepts_utc_iso_strings_and_is_never_negative():
    assert rules.duration_seconds("2026-12-06T18:25:00+00:00", "2026-12-06T18:35:00Z") == 600
    assert rules.duration_seconds("2026-12-06T18:35:00+00:00", "2026-12-06T18:25:00+00:00") == 0


def test_times_are_stored_as_utc_and_naive_times_refused():
    assert rules.to_utc_iso(datetime(2026, 12, 7, 0, 0, tzinfo=IST)) == "2026-12-06T18:30:00+00:00"
    assert rules.format_ist("2026-12-06T18:30:00+00:00").startswith("07 Dec 2026, 12:00:00 AM")
    with pytest.raises(ValueError):
        rules.to_utc_iso(datetime(2026, 12, 7, 0, 0))


def test_heartbeat_freshness():
    now = datetime(2026, 12, 6, 10, 0, 10, tzinfo=UTC)
    assert rules.heartbeat_is_fresh({"is_active": True, "last_seen_at": "2026-12-06T10:00:00+00:00"}, now)
    assert not rules.heartbeat_is_fresh({"is_active": True, "last_seen_at": "2026-12-06T09:59:59+00:00"}, now)
    assert not rules.heartbeat_is_fresh({"is_active": False, "last_seen_at": "2026-12-06T10:00:09+00:00"}, now)
    assert not rules.heartbeat_is_fresh(None, now)


def test_event_uuid_is_deterministic_per_event():
    at = datetime(2026, 12, 6, 10, 0, tzinfo=UTC)
    a = rules.make_event_uuid("epcet", "entrance", "KA05MN1234", at)
    assert a == rules.make_event_uuid("epcet", "entrance", "KA05MN1234", at)
    assert a != rules.make_event_uuid("epcet", "exit", "KA05MN1234", at)
    assert a != rules.make_event_uuid("epcet", "entrance", "KA05MN1234", at + timedelta(seconds=1))


# ---------------------------------------------------------- slot debounce ----
def flip(debouncer, slot, sightings, start=0.0, every=0.35):
    """Feed one bay a list of sightings, one frame every `every` seconds; return the state after each."""
    return [debouncer.update({slot: seen}, start + i * every)[slot] for i, seen in enumerate(sightings)]


def test_debounce_needs_2_occupied_frames():
    assert flip(rules.SlotDebouncer(), "A1", [True, True], every=0.45) == ["unknown", "occupied"]


def test_debounce_needs_3_empty_frames_to_free_a_bay():
    d = rules.SlotDebouncer()
    flip(d, "A1", [True, True, True])
    assert flip(d, "A1", [False, False, False], start=2.0) == ["occupied", "occupied", "available"]


def test_debounce_single_wrong_frame_never_flips_a_bay():
    d = rules.SlotDebouncer()
    flip(d, "B2", [False] * 4)
    assert flip(d, "B2", [True, False, True, False, False], start=5.0) == ["available"] * 5
    assert flip(d, "B2", [True, True, True], start=10.0)[-1] == "occupied"
    assert flip(d, "B2", [False, False, True, False, False, True], start=20.0) == ["occupied"] * 6


def test_debounce_two_frames_of_the_same_instant_are_not_enough():
    d = rules.SlotDebouncer()
    assert flip(d, "A1", [True, True, True], every=0.1) == ["unknown"] * 3  # 0.2 s of evidence
    assert d.update({"A1": True}, 0.45) == {"A1": "occupied"}


def test_debounce_thresholds_can_be_changed():
    d = rules.SlotDebouncer(occupy_frames=3, vacate_frames=5)
    assert flip(d, "A1", [True] * 3) == ["unknown", "unknown", "occupied"]
    assert flip(d, "A1", [False] * 5, start=5.0) == ["occupied"] * 4 + ["available"]


# ------------------------------------------------------------ plate voting ----
def test_voter_needs_3_agreeing_reads_then_cools_down_15s():
    v = rules.PlateVoter()
    assert v.update("KA05MN1234", 0.9, 0.0) is None
    assert v.update("KA 05 MN 1234", 0.8, 0.5) is None
    vote = v.update("KA05MN1234", 1.0, 1.0)
    assert vote and vote.confidence == pytest.approx(0.9)
    for t in (2.0, 2.5, 3.0, 14.9):  # car paused at the gate: no repeat events
        assert v.update("KA05MN1234", 0.9, t) is None
    assert v.update("KA05MN1234", 0.9, 16.1) is None
    assert v.update("KA05MN1234", 0.9, 16.2) is None
    assert v.update("KA05MN1234", 0.9, 16.3) is not None


def test_voter_reports_progress_for_the_live_log():
    v = rules.PlateVoter()
    statuses = []
    for t, raw in ((0.0, "AP04 AK 3850"), (1.0, "AP04AK3850"), (2.0, "AP04-AK-3850"), (3.0, "AP04AK3850")):
        v.update(raw, 0.95, t)
        statuses.append(v.last_status)
    assert statuses == ["1/3", "2/3", "3/3", "cooldown"]
    v.update(None, 0.0, 4.0)
    assert v.last_status == "no text"


def test_voter_ignores_misreads_of_a_cooling_plate():
    v = rules.PlateVoter()
    assert [v.update("KA05MN1234", 0.9, t) for t in (0.0, 1.0, 2.0)][-1] is not None
    # Same car still at the gate, read with one wrong digit: must not open a phantom session.
    assert [v.update("KA05MN1284", 0.9, t) for t in (3.0, 4.0, 5.0, 6.0, 7.0, 8.0)] == [None] * 6
    # A clearly different car is still read during that cooldown.
    assert [v.update("MH12AB9876", 0.9, t) for t in (9.0, 10.0, 11.0)][-1] is not None


def test_voter_never_makes_a_new_car_wait_for_the_last_one():
    v = rules.PlateVoter()
    assert [v.update("KA05MN1234", 0.9, t) for t in (0.0, 0.4, 0.8)][-1] is not None
    assert [v.update("MH12AB9876", 0.9, t) for t in (1.0, 1.4, 1.8)][-1] is not None  # 1 s later, no cooldown
    assert v.update("KA05MN1234", 0.9, 2.2) is None  # the first car is still silenced


def test_voter_knows_when_a_vote_is_in_progress():
    v = rules.PlateVoter()
    assert not v.pending(0.0)
    v.update("KA05MN1234", 0.9, 0.0)
    assert v.pending(1.0) and not v.pending(9.0)  # reads older than the window no longer count
    for t in (10.0, 10.5, 11.0):
        v.update("KA05MN1234", 0.9, t)
    assert not v.pending(11.1)  # decided


def test_voter_routes_endless_disagreement_to_review():
    v = rules.PlateVoter()
    reads = ["KA05MN1234", "KA05MN1284", "KA0SMN1234", "KA05MN1284", "KA05MN12B4"]
    results = [v.update(r, 0.6, float(i)) for i, r in enumerate(reads)]  # phone pace: 1 read/s
    assert results[:4] == [None, None, None, None]
    assert results[4] == rules.PlateVote("KA05MN1284", 0.0)  # confidence 0 -> quality gate fails
    more = [v.update(r, 0.6, 5.0 + i) for i, r in enumerate(reads)]
    assert more == [None] * 5  # unreadable events are rate-limited by the cooldown too


def test_voter_reaches_review_at_slow_phone_pace():
    v = rules.PlateVoter()
    reads = ["APO4.AK3850", "APO4AK385O", "AP04.AK3B50", "APO4AK3B50", "AP0AAK3850"]
    results = [v.update(r, 0.9, i * 1.6) for i, r in enumerate(reads)]  # ~1.6 s per processed frame
    assert results[:4] == [None] * 4
    assert results[4] is not None and results[4].confidence == 0.0


def test_voter_agrees_at_phone_pace():
    v = rules.PlateVoter()
    assert [v.update("22BH1234AA", 0.9, t) for t in (0.0, 1.1, 2.3)][-1] == rules.PlateVote("22BH1234AA", 0.9)


# --------------------------------------------- entry / exit routing (pure) ----
def test_decide_entry_and_exit():
    good = rules.check_plate("KA05MN1234", 0.9)
    bad = rules.check_plate("KAO5MN1234", 0.9)
    now = datetime(2026, 12, 6, 10, 0, tzinfo=UTC)
    assert rules.decide_entry(good, False).action == "open_session"
    assert rules.decide_entry(good, True) == rules.Decision("review", "duplicate_active_session")
    assert rules.decide_entry(bad, False) == rules.Decision("review", "low_confidence_or_invalid_plate")
    assert rules.decide_exit(good, None, now) == rules.Decision("review", "unmatched_exit")
    assert rules.decide_exit(bad, now, now) == rules.Decision("review", "low_confidence_or_invalid_plate")
    assert rules.decide_exit(good, now - timedelta(hours=1), now).action == "close_session"
    assert rules.decide_exit(good, now + timedelta(seconds=1), now).reason == "exit_before_entry"


# ------------------------------------- state machine against a fake Supabase ----
class UniqueViolation(Exception):
    """Mimics postgrest's APIError for a unique-index violation."""
    code = "23505"


class FakeQuery:
    """Just enough of the supabase-py query builder for ParkingStore."""

    def __init__(self, db, table):
        self.db, self.table, self.filters, self.op, self.payload = db, table, [], "select", None

    def select(self, *_):
        return self

    def limit(self, _):
        return self

    def eq(self, column, value):
        self.filters.append((column, value))
        return self

    def insert(self, row):
        self.op, self.payload = "insert", dict(row)
        return self

    def upsert(self, row, on_conflict=None, ignore_duplicates=False):
        self.op, self.payload, self.key = "upsert", dict(row), on_conflict
        return self

    def update(self, values):
        self.op, self.payload = "update", dict(values)
        return self

    def _match(self, row):
        return all(row.get(c) == v for c, v in self.filters)

    def execute(self):
        rows = self.db.setdefault(self.table, [])
        if self.op == "insert":
            if self.table == "parking_sessions":
                for r in rows:
                    same_event = r["event_uuid"] == self.payload["event_uuid"]
                    same_active = (r["status"] == "active" and self.payload["status"] == "active"
                                   and r["plate_normalized"] == self.payload["plate_normalized"])
                    if same_event or same_active:
                        raise UniqueViolation()
            self.payload.setdefault("id", f"s{len(rows) + 1}")
            rows.append(self.payload)
            return SimpleNamespace(data=[self.payload])
        if self.op == "upsert":
            if not any(r[self.key] == self.payload[self.key] for r in rows):
                rows.append(self.payload)
            return SimpleNamespace(data=[self.payload])
        matched = [r for r in rows if self._match(r)]
        if self.op == "update":
            for r in matched:
                r.update(self.payload)
        return SimpleNamespace(data=matched)


class FakeSupabase:
    def __init__(self):
        self.db, self.uploads = {}, []
        bucket = SimpleNamespace(upload=lambda path, data, opts: self.uploads.append(path))
        self.storage = SimpleNamespace(from_=lambda name: bucket)

    def table(self, name):
        return FakeQuery(self.db, name)


@pytest.fixture
def store():
    return ParkingStore(client=FakeSupabase(), facility_id="epcet")


def at(hour, minute=0):
    return datetime(2026, 12, 6, hour, minute, tzinfo=UTC)


def test_entry_opens_one_session_and_retry_is_idempotent(store):
    first = store.process_entry("KA05MN1234", 0.9, b"jpg", occurred_at=at(10))
    again = store.process_entry("KA05MN1234", 0.9, b"jpg", occurred_at=at(10), event_uuid=first["event_uuid"])
    assert first["action"] == again["action"] == "open_session"
    assert len(store.client.db["parking_sessions"]) == 1


def test_duplicate_active_session_is_blocked_and_reviewed(store):
    store.process_entry("KA05MN1234", 0.9, occurred_at=at(10))
    second = store.process_entry("KA 05 MN 1234", 0.95, b"jpg", occurred_at=at(10, 5))
    assert second == {"event_uuid": second["event_uuid"], "action": "review",
                      "reason": "duplicate_active_session", "plate": "KA05MN1234"}
    assert len(store.client.db["parking_sessions"]) == 1
    review = store.client.db["review_items"][0]
    assert (review["role"], review["reason"]) == ("entrance", "duplicate_active_session")
    assert review["crop_url"] == f"epcet/{second['event_uuid']}.jpg"  # a storage path, not a URL


def test_invalid_entry_goes_to_review_with_crop(store):
    result = store.process_entry("KAO5MN1234", 0.99, b"jpg", occurred_at=at(10))
    assert result["reason"] == "low_confidence_or_invalid_plate"
    assert "parking_sessions" not in store.client.db
    assert store.client.uploads == [f"epcet/{result['event_uuid']}.jpg"]


def test_unmatched_exit_is_reviewed(store):
    result = store.process_exit("KA05MN1234", 0.9, b"jpg", occurred_at=at(11))
    assert result["reason"] == "unmatched_exit"
    review = store.client.db["review_items"][0]
    assert (review["role"], review["reason"], review["plate_raw"]) == ("exit", "unmatched_exit", "KA05MN1234")


def test_exit_closes_session_across_midnight_and_retry_is_not_unmatched(store):
    store.process_entry("MH12AB1234", 0.9, occurred_at=datetime(2026, 12, 6, 23, 50, tzinfo=IST))
    exit_at = datetime(2026, 12, 7, 0, 10, tzinfo=IST)
    closed = store.process_exit("MH12AB1234", 0.9, occurred_at=exit_at)
    retry = store.process_exit("MH12AB1234", 0.9, occurred_at=exit_at, event_uuid=closed["event_uuid"])
    assert closed["action"] == retry["action"] == "close_session"
    session = store.client.db["parking_sessions"][0]
    assert session["status"] == "closed" and session["duration_seconds"] == 1200
    assert "review_items" not in store.client.db
