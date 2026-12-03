"""End-to-end tests: real FastAPI app, real SQLite file (in a temp folder)."""

import sqlite3
import uuid

import pytest
from fastapi.testclient import TestClient

from app import database
from app.main import app

TOKEN = {"X-Worker-Token": "test-token"}
JPEG = b"\xff\xd8\xff\xe0fake-jpeg-bytes"


@pytest.fixture
def client(tmp_path, monkeypatch):
    """A fresh app + fresh database file for every test."""
    monkeypatch.setenv("PARK_ASSIST_DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("PARK_ASSIST_WORKER_TOKEN", "test-token")
    with TestClient(app) as c:  # `with` runs startup (creates the DB)
        c.db_path = tmp_path / "test.db"
        yield c


def sql(client, query, args=()):
    conn = sqlite3.connect(client.db_path)
    try:
        return conn.execute(query, args).fetchall()
    finally:
        conn.close()


def gate(client, direction, plate, when, event_uuid=None):
    return client.post(
        "/api/v1/internal/gate-events",
        headers=TOKEN,
        json={
            "event_uuid": event_uuid or str(uuid.uuid4()),
            "direction": direction,
            "plate_raw": plate,
            "occurred_at": when,
        },
    )


def reviews(client):
    return [r[0] for r in sql(client, "SELECT reason FROM review_items ORDER BY id")]


# ------------------------------------------------------------ database ----


def test_wal_and_safety_pragmas(client):
    conn = database.connect(client.db_path)
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 1  # NORMAL
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    finally:
        conn.close()


def test_all_ten_tables_exist(client):
    names = {r[0] for r in sql(client, "SELECT name FROM sqlite_master WHERE type='table'")}
    expected = {"facilities", "cameras", "slots", "slot_current", "slot_history",
                "parking_sessions", "gate_events", "review_items", "staff_users", "audit_log"}
    assert expected <= names


def test_seeded_bays_cameras_and_facing_sides(client):
    slots = sql(client, "SELECT code, side FROM slots ORDER BY code")
    assert [c for c, _ in slots] == ["A1", "A2", "A3", "A4", "A5", "B1", "B2", "B3", "B4", "B5"]
    assert {s for c, s in slots if c[0] == "A"} == {"left"}
    assert {s for c, s in slots if c[0] == "B"} == {"right"}
    roles = {r[0] for r in sql(client, "SELECT role FROM cameras")}
    assert roles == {"cam_entrance", "cam_slots", "cam_exit"}


def test_restarting_does_not_duplicate_the_seed(client):
    database.init_db(client.db_path)
    assert sql(client, "SELECT COUNT(*) FROM slots")[0][0] == 10


def test_restart_clears_camera_heartbeats(client):
    client.post("/api/v1/internal/slots/heartbeat", headers=TOKEN, json={"slots": {"A1": "occupied"}})
    assert client.get("/api/v1/public/slots").json()["stale"] is False
    database.init_db(client.db_path)  # what happens on server restart
    assert client.get("/api/v1/public/slots").json()["stale"] is True


# ---------------------------------------------------------- public API ----


def test_public_slots_before_any_heartbeat_is_all_unknown_and_stale(client):
    r = client.get("/api/v1/public/slots")
    body = r.json()
    assert body["stale"] is True
    assert body["counts"] == {"available": 0, "occupied": 0, "unknown": 10}
    assert {s["state"] for s in body["slots"]} == {"unknown"}


def test_public_slots_after_heartbeat_and_counts_sum_to_ten(client):
    hb = {"slots": {"A1": "occupied", "A2": "available", "B5": "occupied"}}
    assert client.post("/api/v1/internal/slots/heartbeat", headers=TOKEN, json=hb).status_code == 200
    body = client.get("/api/v1/public/slots").json()
    states = {s["code"]: s["state"] for s in body["slots"]}
    assert states["A1"] == "occupied" and states["A2"] == "available" and states["B5"] == "occupied"
    assert states["A3"] == "unknown"  # never reported
    assert body["counts"] == {"available": 1, "occupied": 2, "unknown": 7}
    assert sum(body["counts"].values()) == 10
    assert body["stale"] is False


def test_stale_heartbeat_turns_bays_unknown(client):
    client.post("/api/v1/internal/slots/heartbeat", headers=TOKEN, json={"slots": {"A1": "occupied"}})
    sql_conn = sqlite3.connect(client.db_path)
    sql_conn.execute("UPDATE cameras SET last_heartbeat_at = '2000-01-01T00:00:00+00:00'")
    sql_conn.commit()
    sql_conn.close()
    body = client.get("/api/v1/public/slots").json()
    assert body["stale"] is True
    assert body["counts"]["unknown"] == 10


def test_bay_not_reported_recently_goes_unknown_even_if_camera_is_alive(client):
    full = {"slots": {"A3": "available", "A1": "occupied"}}
    client.post("/api/v1/internal/slots/heartbeat", headers=TOKEN, json=full)
    conn = sqlite3.connect(client.db_path)  # A3 was last reported long ago
    conn.execute(
        "UPDATE slot_current SET updated_at = '2000-01-01T00:00:00+00:00'"
        " WHERE slot_id = (SELECT id FROM slots WHERE code = 'A3')"
    )
    conn.commit()
    conn.close()
    client.post("/api/v1/internal/slots/heartbeat", headers=TOKEN, json={"slots": {"A1": "occupied"}})
    body = client.get("/api/v1/public/slots").json()
    states = {s["code"]: s["state"] for s in body["slots"]}
    assert states["A3"] == "unknown"  # never show an old 'available'
    assert states["A1"] == "occupied"
    assert body["stale"] is False  # the camera itself is still alive


def test_public_endpoint_is_private_by_design(client):
    gate(client, "entry", "MH12AB1234", "2026-12-01T10:00:00+00:00")
    r = client.get("/api/v1/public/slots")
    assert r.headers["cache-control"] == "no-store"
    assert "server_time" in r.json() and r.json()["server_time"].endswith("+00:00")
    text = r.text
    for secret in ("MH12AB1234", "plate", "camera", "token", "staff", "http"):
        assert secret not in text.lower().replace("unknown", "")  # no leaks of any kind
    assert set(r.json()) == {"server_time", "slots", "counts", "stale"}
    assert set(r.json()["slots"][0]) == {"code", "side", "position", "state"}


def test_pages_are_served(client):
    assert "Find a free bay" in client.get("/").text
    assert "Entrance Camera" in client.get("/camera").text


# ------------------------------------------------------------- security ----


def test_worker_endpoints_require_the_token(client):
    body = {"slots": {"A1": "occupied"}}
    assert client.post("/api/v1/internal/slots/heartbeat", json=body).status_code == 401
    assert client.post("/api/v1/internal/slots/heartbeat", headers={"X-Worker-Token": "x"}, json=body).status_code == 401
    assert client.post("/api/v1/camera/frame/slots", content=JPEG).status_code == 401
    assert client.get("/api/v1/camera/frame/slots").status_code == 401


def test_token_can_also_be_a_query_parameter(client):
    r = client.post("/api/v1/camera/frame/slots?token=test-token", content=JPEG)
    assert r.status_code == 200


# --------------------------------------------------------- gate events ----


def test_entry_then_exit_records_duration(client):
    a = gate(client, "entry", "MH12AB1234", "2026-12-01T10:00:00+00:00").json()
    assert a["outcome"] == "entry_recorded" and a["duplicate"] is False
    b = gate(client, "exit", "MH 12 AB 1234", "2026-12-01T11:30:15+00:00").json()
    assert b["outcome"] == "exit_recorded" and b["session_id"] == a["session_id"]
    row = sql(client, "SELECT status, duration_seconds, plate_raw FROM parking_sessions")[0]
    assert row == ("closed", 5415, "MH12AB1234")
    assert reviews(client) == []


def test_cross_midnight_exit_duration(client):
    gate(client, "entry", "DL1CAB1234", "2026-12-01T23:50:00+05:30")
    gate(client, "exit", "DL1CAB1234", "2026-12-02T00:10:00+05:30")
    assert sql(client, "SELECT duration_seconds FROM parking_sessions")[0][0] == 1200


def test_same_event_uuid_is_idempotent(client):
    uid = str(uuid.uuid4())
    first = gate(client, "entry", "MH12AB1234", "2026-12-01T10:00:00+00:00", uid).json()
    again = gate(client, "entry", "MH12AB1234", "2026-12-01T10:00:00+00:00", uid).json()
    assert again["duplicate"] is True and again["session_id"] == first["session_id"]
    assert sql(client, "SELECT COUNT(*) FROM parking_sessions")[0][0] == 1
    assert sql(client, "SELECT COUNT(*) FROM gate_events")[0][0] == 1
    assert reviews(client) == []  # a retry is not a "duplicate session" problem


def test_second_entry_for_active_plate_goes_to_review(client):
    gate(client, "entry", "MH12AB1234", "2026-12-01T10:00:00+00:00")
    r = gate(client, "entry", "MH12AB1234", "2026-12-01T10:05:00+00:00").json()
    assert r["outcome"] == "review" and r["review_reason"] == "duplicate_active_session"
    assert sql(client, "SELECT COUNT(*) FROM parking_sessions")[0][0] == 1
    assert reviews(client) == ["duplicate_active_session"]


def test_unmatched_exit_goes_to_review(client):
    r = gate(client, "exit", "MH12AB1234", "2026-12-01T10:00:00+00:00").json()
    assert r["outcome"] == "review" and r["review_reason"] == "unmatched_exit"
    assert reviews(client) == ["unmatched_exit"]


@pytest.mark.parametrize("plate", ["MH12AB123O", "???", "", "ABC"])
def test_invalid_plates_go_to_review_and_never_open_a_session(client, plate):
    r = gate(client, "entry", plate, "2026-12-01T10:00:00+00:00").json()
    assert r["outcome"] == "review" and r["review_reason"] == "invalid_plate"
    assert sql(client, "SELECT COUNT(*) FROM parking_sessions")[0][0] == 0
    # the original reading is kept exactly as received
    assert sql(client, "SELECT plate_raw FROM gate_events")[0][0] == plate


def test_exit_earlier_than_entry_goes_to_review_and_session_stays_open(client):
    gate(client, "entry", "MH12AB1234", "2026-12-01T10:00:00+00:00")
    r = gate(client, "exit", "MH12AB1234", "2026-12-01T09:00:00+00:00").json()
    assert r["outcome"] == "review" and r["review_reason"] == "exit_before_entry"
    assert sql(client, "SELECT status FROM parking_sessions")[0][0] == "active"


def test_ind_prefix_is_matched_to_the_plain_plate(client):
    gate(client, "entry", "IND MH12AB1234", "2026-12-01T10:00:00+00:00")
    r = gate(client, "exit", "MH12AB1234", "2026-12-01T10:10:00+00:00").json()
    assert r["outcome"] == "exit_recorded"


def test_database_itself_refuses_two_active_sessions_for_one_plate(client):
    gate(client, "entry", "MH12AB1234", "2026-12-01T10:00:00+00:00")
    conn = database.connect(client.db_path)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO parking_sessions (facility_id, plate_raw, plate_normalized, entry_at)"
                " VALUES (1, 'x', 'MH12AB1234', '2026-12-01T10:01:00+00:00')"
            )
    finally:
        conn.close()


def test_naive_timestamp_is_rejected(client):
    assert gate(client, "entry", "MH12AB1234", "2026-12-01T10:00:00").status_code == 422


def test_unknown_slot_code_is_rejected(client):
    r = client.post("/api/v1/internal/slots/heartbeat", headers=TOKEN, json={"slots": {"C9": "occupied"}})
    assert r.status_code == 422


# -------------------------------------------------------------- frames ----


def test_frame_upload_and_latest_frame_wins(client):
    assert client.get("/api/v1/camera/frame/exit", headers=TOKEN).status_code == 204  # nothing yet
    client.post("/api/v1/camera/frame/exit", headers=TOKEN, content=JPEG + b"1")
    client.post("/api/v1/camera/frame/exit", headers=TOKEN, content=JPEG + b"2")
    r = client.get("/api/v1/camera/frame/exit", headers=TOKEN)
    assert r.content == JPEG + b"2"
    assert r.headers["content-type"] == "image/jpeg"
    assert r.headers["cache-control"] == "no-store"


def test_frame_upload_rejects_bad_input(client):
    assert client.post("/api/v1/camera/frame/roof", headers=TOKEN, content=JPEG).status_code == 404
    assert client.post("/api/v1/camera/frame/exit", headers=TOKEN, content=b"not a jpeg").status_code == 415
    big = JPEG + b"0" * 2_000_001
    assert client.post("/api/v1/camera/frame/exit", headers=TOKEN, content=big).status_code == 413
