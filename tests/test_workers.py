"""Worker tests. They need NO AI models (and no OpenCV), so they run fast in CI."""

import json
import os
import sqlite3
import uuid

import httpx
import pytest
from fastapi.testclient import TestClient

from app import rules
from app.main import app
from workers.gate_worker import PlateVoter, flush_pending, make_deliver, save_pending
from workers.slot_worker import SlotDebouncer, vehicle_point
from workers.sources import FrameSource

TOKEN = {"X-Worker-Token": "test-token"}

# ------------------------------------------------------- SlotDebouncer ----


def feed(deb, code, answers, start=0.0, step=0.5):
    """Feed a list of True/False sightings, one every `step` seconds. Return the last state."""
    state = None
    for i, answer in enumerate(answers):
        state = deb.update({code: answer}, start + i * step)[code]
    return state


def test_bay_is_unknown_until_there_is_evidence():
    assert feed(SlotDebouncer(), "A1", [True, True]) == "unknown"


def test_three_occupied_frames_over_one_second_commit_occupied():
    deb = SlotDebouncer()
    assert feed(deb, "A1", [True, True]) == "unknown"  # 2 frames: not yet
    assert deb.update({"A1": True}, 1.0)["A1"] == "occupied"  # 3rd frame at t=1.0 s


def test_three_occupied_frames_squeezed_into_less_than_a_second_do_not_commit():
    assert feed(SlotDebouncer(), "A1", [True, True, True], step=0.2) == "unknown"


def test_five_empty_frames_over_two_seconds_commit_available():
    deb = SlotDebouncer()
    assert feed(deb, "A1", [False] * 4) == "unknown"
    assert deb.update({"A1": False}, 2.0)["A1"] == "available"


def test_five_empty_frames_squeezed_into_less_than_two_seconds_do_not_commit():
    assert feed(SlotDebouncer(), "A1", [False] * 5, step=0.3) == "unknown"


def test_pedestrian_flicker_cannot_free_an_occupied_bay():
    deb = SlotDebouncer()
    feed(deb, "A1", [True] * 3)  # committed: occupied
    # a person blocks the camera / the car is missed for 4 frames, then it is back
    assert feed(deb, "A1", [False] * 4, start=1.5) == "occupied"
    assert feed(deb, "A1", [True], start=3.5) == "occupied"
    # ...and the empty streak had to start over, so 4 more empties still do nothing
    assert feed(deb, "A1", [False] * 4, start=4.0) == "occupied"


def test_pedestrian_walking_through_a_free_bay_cannot_occupy_it():
    deb = SlotDebouncer()
    feed(deb, "A1", [False] * 5)  # committed: available
    assert feed(deb, "A1", [True, True], start=2.5) == "available"  # only 2 frames
    assert feed(deb, "A1", [False], start=3.5) == "available"


def test_car_leaving_takes_five_empty_frames():
    deb = SlotDebouncer()
    feed(deb, "A1", [True] * 3)
    assert feed(deb, "A1", [False] * 5, start=1.5) == "available"


def test_bays_are_tracked_independently():
    deb = SlotDebouncer()
    for i in range(3):
        states = deb.update({"A1": True, "A2": False}, i * 0.5)
    assert states == {"A1": "occupied", "A2": "unknown"}


def test_reset_forgets_everything():
    deb = SlotDebouncer()
    feed(deb, "A1", [True] * 3)
    deb.reset()
    assert deb.update({"A1": True}, 10.0)["A1"] == "unknown"


def test_vehicle_point_is_centred_and_a_little_below_the_middle():
    x, y = vehicle_point([100, 200, 300, 400])
    assert x == 200 and 300 < y < 340  # below the middle (300) but above the bottom (400)


def test_vehicle_inside_polygon_with_real_cv2():
    pytest.importorskip("cv2")  # skipped in CI (no OpenCV there)
    from workers.slot_worker import occupied_bays

    layout = rules.default_slot_layout()
    seen = occupied_bays(layout, [[150, 180, 350, 280]], 1280, 720)  # a car in bay A2
    assert [code for code, inside in seen.items() if inside] == ["A2"]


# ----------------------------------------------------------- PlateVoter ----


def read_times(voter, plate, times, confidence=0.9):
    """Feed the same plate reading at each time; return the first event (or None)."""
    for t in times:
        event = voter.update(plate, t, confidence)
        if event:
            return event
    return None


def test_three_agreeing_reads_within_two_seconds_confirm():
    voter = PlateVoter()
    assert voter.update("KA01AB1234", 0.0) is None
    assert voter.update("KA01AB1234", 0.8) is None
    event = voter.update("KA01AB1234", 1.6)
    assert event.plate_raw == "KA01AB1234" and event.readable is True


def test_reads_spread_over_more_than_two_seconds_do_not_confirm():
    voter = PlateVoter()
    assert read_times(voter, "KA01AB1234", [0.0, 1.5, 3.0]) is None


def test_disagreeing_valid_plates_do_not_confirm():
    voter = PlateVoter()
    results = [voter.update(p, t) for t, p in enumerate(["KA01AB1234", "KA01AB1235", "KA01AB1236"])]
    assert results == [None, None, None]


def test_spaces_hyphens_and_ind_prefix_count_as_the_same_plate():
    voter = PlateVoter()
    voter.update("KA 01 AB 1234", 0.0)
    voter.update("IND KA01AB1234", 0.5)
    assert voter.update("ka-01-ab-1234", 1.0).readable


def test_confirmed_plate_fires_once_while_the_car_stays():
    voter = PlateVoter()
    assert read_times(voter, "KA01AB1234", [0.0, 0.5, 1.0])
    # the car sits at the gate for 20 more seconds, plate still visible: no repeat events
    assert all(voter.update("KA01AB1234", 2 + t * 0.5) is None for t in range(40))


def test_lock_is_kept_through_short_gaps_and_released_after_2_5_seconds_of_nothing():
    voter = PlateVoter()
    read_times(voter, "KA01AB1234", [0.0, 0.5, 1.0])
    voter.update(None, 2.0)  # 1 s without a plate: still locked
    assert read_times(voter, "KA01AB1234", [2.5, 3.0, 3.5]) is None
    voter.update(None, 4.0)  # now 0.5 s after the last sighting...
    voter.update(None, 6.6)  # ...and 3.1 s later the car is gone
    assert read_times(voter, "KA05MH9988", [7.0, 7.5, 8.0]).plate_raw == "KA05MH9988"


def test_same_plate_can_fire_again_after_the_car_left_and_came_back():
    voter = PlateVoter()
    read_times(voter, "KA01AB1234", [0.0, 0.5, 1.0])
    voter.update(None, 5.0)
    assert read_times(voter, "KA01AB1234", [10.0, 10.5, 11.0])


def test_unreadable_junk_for_three_seconds_gives_an_unreadable_event():
    voter = PlateVoter()
    event = read_times(voter, "KA01A81Z34", [0.0, 0.6, 1.2, 1.8, 2.4, 3.0, 3.6])
    assert event is not None and event.readable is False and event.confidence == 0.0
    assert event.plate_raw == "KA01A81Z34"  # kept as read: a human looks at it with the crop


def test_empty_ocr_text_also_counts_as_unreadable():
    voter = PlateVoter()
    event = read_times(voter, "", [0.0, 0.6, 1.2, 1.8, 2.4, 3.0])
    assert event is not None and event.readable is False


def test_a_few_junk_reads_do_not_fire_an_unreadable_event():
    voter = PlateVoter()
    assert read_times(voter, "???", [0.0, 0.5, 1.0, 1.5]) is None


def test_unreadable_event_fires_once_per_car():
    voter = PlateVoter()
    assert read_times(voter, "???", [0.0, 0.6, 1.2, 1.8, 2.4, 3.0])
    assert all(voter.update("???", 3.6 + i * 0.5) is None for i in range(20))


def test_good_read_after_some_junk_confirms_normally_and_never_fires_unreadable():
    voter = PlateVoter()
    for t in (0.0, 0.3, 0.6):
        assert voter.update("KA0?AB12", t) is None
    event = read_times(voter, "KA01AB1234", [0.9, 1.2, 1.5])
    assert event.readable is True


def test_confidence_is_the_average_of_the_agreeing_reads():
    voter = PlateVoter()
    voter.update("KA01AB1234", 0.0, 0.6)
    voter.update("KA01AB1234", 0.5, 0.8)
    assert voter.update("KA01AB1234", 1.0, 1.0).confidence == pytest.approx(0.8)


# ------------------------------------------------- offline retry queue ----


def an_event(direction="entry", plate="KA01AB1234"):
    return {
        "event_uuid": str(uuid.uuid4()),
        "direction": direction,
        "plate_raw": plate,
        "occurred_at": "2026-12-02T10:00:00+00:00",
        "confidence": 0.9,
    }


def test_offline_event_is_kept_then_replayed_with_the_same_uuid_and_cleaned_up(tmp_path):
    event = an_event()
    path = save_pending(event, tmp_path)
    assert json.loads(path.read_text()) == event
    assert list(tmp_path.glob("*.tmp")) == []  # never a half-written file

    assert flush_pending(lambda e: "retry", tmp_path) == 0  # server down: file stays
    assert path.exists()

    delivered = []
    assert flush_pending(lambda e: delivered.append(e) or "ok", tmp_path) == 1
    assert delivered == [event]  # same UUID as originally saved
    assert not path.exists()  # cleaned up
    assert flush_pending(lambda e: "ok", tmp_path) == 0  # nothing left to send


def test_replay_goes_oldest_first_and_stops_at_the_first_failure(tmp_path):
    first, second = an_event(plate="KA01AB1234"), an_event(plate="KA05MH9988")
    for event, age in ((first, 1000), (second, 2000)):  # `first` is clearly the older file
        os.utime(save_pending(event, tmp_path), (age, age))
    seen = []

    def deliver(event):
        seen.append(event["plate_raw"])
        return "retry"

    flush_pending(deliver, tmp_path)
    assert seen == ["KA01AB1234"]  # tried the oldest, stopped there


def test_event_the_server_will_never_accept_is_set_aside_not_retried_forever(tmp_path):
    save_pending(an_event(), tmp_path)
    assert flush_pending(lambda e: "reject", tmp_path) == 0
    assert list(tmp_path.glob("*.json")) == []
    assert len(list(tmp_path.glob("*.rejected"))) == 1


@pytest.mark.parametrize(
    ("status", "verdict"),
    [(200, "ok"), (500, "retry"), (503, "retry"), (401, "retry"), (429, "retry"), (422, "reject")],
)
def test_deliver_maps_server_answers(status, verdict):
    client = httpx.Client(
        base_url="http://test", transport=httpx.MockTransport(lambda request: httpx.Response(status))
    )
    assert make_deliver(client)(an_event()) == verdict


def test_deliver_treats_an_unreachable_server_as_retry():
    def refuse(request):
        raise httpx.ConnectError("server is down")

    client = httpx.Client(base_url="http://test", transport=httpx.MockTransport(refuse))
    assert make_deliver(client)(an_event()) == "retry"


def test_replayed_event_is_idempotent_on_the_real_server(tmp_path, monkeypatch):
    """Send the same saved event twice (as after a lost reply): only one session exists."""
    monkeypatch.setenv("PARK_ASSIST_DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setenv("PARK_ASSIST_WORKER_TOKEN", "test-token")
    with TestClient(app) as server:
        event, pending = an_event(), tmp_path / "pending"

        def deliver(e):
            r = server.post("/api/v1/internal/gate-events", headers=TOKEN, json=e)
            return "ok" if r.status_code == 200 else "retry"

        save_pending(event, pending)
        assert flush_pending(deliver, pending) == 1
        save_pending(event, pending)  # the same event again, as after a lost reply
        assert flush_pending(deliver, pending) == 1
        db = sqlite3.connect(tmp_path / "t.db")
        assert db.execute("SELECT COUNT(*) FROM parking_sessions").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM review_items").fetchone()[0] == 0
        db.close()


# ------------------------------------------------------- FrameSource ----


def test_unknown_source_is_refused():
    with pytest.raises(ValueError):
        FrameSource("telepathy:3")


def buffer_source(handler):
    source = FrameSource("buffer:slots", token="x")
    source._http = httpx.Client(base_url="http://test", transport=httpx.MockTransport(handler))
    return source


def test_buffer_source_returns_nothing_when_no_picture_yet():
    assert buffer_source(lambda r: httpx.Response(404)).read() is None


def test_buffer_source_returns_nothing_when_the_phone_stopped_streaming():
    old = httpx.Response(200, content=b"\xff\xd8x", headers={"X-Frame-Age-Seconds": "7.5"})
    assert buffer_source(lambda r: old).read() is None


def test_buffer_source_returns_nothing_when_the_server_is_down():
    def refuse(request):
        raise httpx.ConnectError("down")

    assert buffer_source(refuse).read() is None


# ------------------------------------------------- layout: pure rules ----


def test_default_layout_has_ten_valid_facing_bays():
    layout = rules.default_slot_layout()
    assert sorted(layout) == ["A1", "A2", "A3", "A4", "A5", "B1", "B2", "B3", "B4", "B5"]
    for poly in layout.values():
        rules.validate_polygon(poly)
    assert max(p[0] for poly in (layout[f"A{i}"] for i in range(1, 6)) for p in poly) < 0.5
    assert min(p[0] for poly in (layout[f"B{i}"] for i in range(1, 6)) for p in poly) > 0.5


def test_auto_namer_names_bays_by_position_whatever_the_order_drawn():
    layout = rules.default_slot_layout()
    shuffled = [layout[c] for c in ["B3", "A5", "B1", "A2", "B5", "A1", "B4", "A3", "B2", "A4"]]
    assert rules.name_slots_by_position(shuffled) == layout


def test_auto_namer_works_on_a_tilted_camera_view():
    # perspective: the left column leans, rows are not level. Names still follow position.
    layout = rules.default_slot_layout()
    tilted = {
        c: [[x * 0.9 + 0.05, y * 0.8 + 0.1 + (0.05 if c[0] == "B" else 0)] for x, y in p]
        for c, p in layout.items()
    }
    assert rules.name_slots_by_position(list(reversed(list(tilted.values())))) == tilted


def test_auto_namer_needs_exactly_ten_bays():
    with pytest.raises(ValueError):
        rules.name_slots_by_position(list(rules.default_slot_layout().values())[:9])


@pytest.mark.parametrize(
    "poly",
    [
        [[0, 0], [1, 1]],  # too few corners
        [[0.1, 0.1], [1.5, 0.1], [0.5, 0.5]],  # outside the picture
        [[0.1, 0.1], [0.2, 0.2], [0.3, 0.3]],  # a flat line, no area
        [[0.1, 0.1, 0.1], [0.5, 0.1, 0], [0.5, 0.5, 0]],  # not [x, y]
    ],
)
def test_bad_outlines_are_refused(poly):
    with pytest.raises(ValueError):
        rules.validate_polygon(poly)


# ------------------------------------------- layout: API + versioning ----


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("PARK_ASSIST_DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("PARK_ASSIST_WORKER_TOKEN", "test-token")
    with TestClient(app) as c:
        yield c


def put_layout(client, polygons):
    return client.put("/api/v1/internal/slots/config", headers=TOKEN, json={"polygons": polygons})


def test_config_starts_empty_at_version_zero(client):
    body = client.get("/api/v1/internal/slots/config", headers=TOKEN).json()
    assert body["config_version"] == 0
    assert len(body["slots"]) == 10 and set(body["slots"].values()) == {None}


def test_default_layout_endpoint_returns_a_starting_grid_without_saving(client):
    body = client.get("/api/v1/internal/slots/config?default=true", headers=TOKEN).json()
    assert body["slots"] == rules.default_slot_layout()
    assert client.get("/api/v1/internal/slots/config", headers=TOKEN).json()["config_version"] == 0


def test_saving_the_layout_increments_config_version_every_time(client):
    layout = list(rules.default_slot_layout().values())
    first = put_layout(client, layout).json()
    second = put_layout(client, layout).json()
    assert (first["config_version"], second["config_version"]) == (1, 2)
    assert client.get("/api/v1/internal/slots/config", headers=TOKEN).json()["config_version"] == 2


def test_saved_layout_is_named_by_position_and_read_back(client):
    layout = rules.default_slot_layout()
    shuffled = [layout[c] for c in ["B2", "A4", "B5", "A1", "B1", "A3", "B4", "A5", "B3", "A2"]]
    saved = put_layout(client, shuffled).json()
    assert saved["slots"] == layout
    assert client.get("/api/v1/internal/slots/config", headers=TOKEN).json()["slots"] == layout


def test_wrong_number_of_bays_is_rejected_and_version_unchanged(client):
    layout = list(rules.default_slot_layout().values())
    assert put_layout(client, layout[:9]).status_code == 422
    assert put_layout(client, [*layout[:9], [[2, 2], [3, 3], [4, 4]]]).status_code == 422
    assert client.get("/api/v1/internal/slots/config", headers=TOKEN).json()["config_version"] == 0


def test_config_endpoints_need_the_token(client):
    layout = list(rules.default_slot_layout().values())
    assert client.get("/api/v1/internal/slots/config").status_code == 401
    assert client.put("/api/v1/internal/slots/config", json={"polygons": layout}).status_code == 401


def test_calibrate_page_is_served_and_public_map_still_has_no_polygons(client):
    assert "Auto-Place 2×5 Facing Grid" in client.get("/calibrate").text
    put_layout(client, list(rules.default_slot_layout().values()))
    assert "polygon" not in client.get("/api/v1/public/slots").text


def test_old_pass1_database_is_upgraded_in_place(tmp_path):
    from app import database

    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)  # a Pass 1 database: these two tables lack the new columns
    conn.executescript(
        "CREATE TABLE facilities (id INTEGER PRIMARY KEY, name TEXT NOT NULL,"
        " timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata', created_at TEXT NOT NULL);"
        "CREATE TABLE slots (id INTEGER PRIMARY KEY, facility_id INTEGER NOT NULL,"
        " code TEXT NOT NULL UNIQUE, side TEXT NOT NULL, position INTEGER NOT NULL);"
    )
    conn.close()
    database.init_db(path)
    db = database.connect(path)
    assert database.get_slot_config(db)["config_version"] == 0
    db.close()
