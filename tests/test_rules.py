"""Tests for the pure business rules in app/rules.py."""

from datetime import UTC, datetime, timedelta

import pytest

from app import rules

# ------------------------------------------------------------- plates ----


def test_normalize_uppercases_and_strips_spaces_and_hyphens():
    assert rules.normalize_plate(" mh 12-ab 1234 ") == "MH12AB1234"


def test_leading_ind_is_stripped_when_the_rest_is_a_valid_plate():
    assert rules.normalize_plate("IND MH12AB1234") == "MH12AB1234"
    assert rules.normalize_plate("IND-22BH1234AA") == "22BH1234AA"


def test_leading_ind_is_kept_when_the_rest_is_not_a_valid_plate():
    assert rules.normalize_plate("INDXYZ") == "INDXYZ"


def test_o_and_zero_are_never_swapped():
    # "O" where a digit belongs must stay "O" -> invalid -> Review Queue.
    assert rules.normalize_plate("MH12AB123O") == "MH12AB123O"
    assert not rules.is_valid_plate(rules.normalize_plate("MH12AB123O"))
    # ...and a real zero must stay a zero.
    assert rules.normalize_plate("MH12AB1230") == "MH12AB1230"


def test_i_and_one_are_never_swapped():
    assert rules.normalize_plate("MH12AB123I") == "MH12AB123I"
    assert not rules.is_valid_plate("MH12AB123I")


def test_plate_raw_is_left_alone_by_normalizing():
    raw = " mh 12-ab 1234 "
    rules.normalize_plate(raw)
    assert raw == " mh 12-ab 1234 "  # strings are immutable; the caller keeps the original


@pytest.mark.parametrize("plate", ["MH12AB1234", "DL1CAB1234", "KA051234", "22BH1234AA", "22BH1234A"])
def test_valid_plates(plate):
    assert rules.is_valid_plate(plate)


@pytest.mark.parametrize(
    "plate",
    ["", "MH12AB123", "MH12ABCD1234", "22BH1234AI", "22BH1234AO", "1234", "ABCDEFGH", "MH12AB1234\n"],
)
def test_invalid_plates(plate):
    assert not rules.is_valid_plate(plate)


def test_empty_and_none_normalize_to_empty_string():
    assert rules.normalize_plate(None) == ""
    assert rules.normalize_plate("  - ") == ""


# ----------------------------------------------------------- duration ----


def test_duration_same_day():
    assert rules.duration_seconds("2026-12-01T10:00:00+00:00", "2026-12-01T11:30:15+00:00") == 5415


def test_duration_across_midnight_in_ist():
    # 23:50 IST on 1 Dec -> 00:10 IST on 2 Dec = 20 minutes
    assert rules.duration_seconds("2026-12-01T23:50:00+05:30", "2026-12-02T00:10:00+05:30") == 1200


def test_duration_across_midnight_in_utc():
    assert rules.duration_seconds("2026-12-01T23:50:00Z", "2026-12-02T00:10:00Z") == 1200


def test_duration_zero_is_allowed():
    assert rules.duration_seconds("2026-12-01T10:00:00Z", "2026-12-01T10:00:00Z") == 0


def test_exit_before_entry_is_refused():
    with pytest.raises(ValueError):
        rules.duration_seconds("2026-12-01T10:00:00Z", "2026-12-01T09:59:59Z")


def test_naive_timestamps_are_refused():
    with pytest.raises(ValueError):
        rules.parse_utc("2026-12-01T10:00:00")


# --------------------------------------------------------------- time ----


def test_format_ist_shows_india_time():
    assert rules.format_ist("2026-12-01T18:30:00+00:00") == "02 Dec 2026, 12:00:00 AM IST"


def test_to_utc_iso_converts_and_drops_microseconds():
    ist = datetime(2026, 12, 2, 5, 30, 0, 999, tzinfo=rules.IST)
    assert rules.to_utc_iso(ist) == "2026-12-02T00:00:00+00:00"


# ---------------------------------------------------------- heartbeat ----
NOW = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)


def test_heartbeat_never_seen_is_not_fresh():
    assert not rules.heartbeat_is_fresh(None, NOW)


def test_heartbeat_exactly_10_seconds_old_is_still_fresh():
    assert rules.heartbeat_is_fresh(rules.to_utc_iso(NOW - timedelta(seconds=10)), NOW)


def test_heartbeat_11_seconds_old_is_stale():
    assert not rules.heartbeat_is_fresh(rules.to_utc_iso(NOW - timedelta(seconds=11)), NOW)


def test_stale_camera_turns_every_state_into_unknown():
    assert rules.public_slot_state("available", camera_is_fresh=False) == "unknown"
    assert rules.public_slot_state("occupied", camera_is_fresh=False) == "unknown"
    assert rules.public_slot_state("occupied", camera_is_fresh=True) == "occupied"
