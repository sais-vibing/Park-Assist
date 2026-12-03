"""SQLite storage for Park Assist: plain parameterized `sqlite3`, no ORM.

Reading order for a newcomer: SCHEMA (the 10 tables) -> connect/write
(the safety settings) -> init_db (seed data) -> the two things workers can
do: `record_gate_event` and `apply_slot_heartbeat`.
"""

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from app import rules

SLOT_STATES = ("available", "occupied", "unknown")
CAMERA_ROLES = ("cam_entrance", "cam_slots", "cam_exit")
# Two facing rows: A on the left, B on the right, 5 bays each.
SLOT_CODES = [f"{row}{n}" for row in "AB" for n in range(1, 6)]

SCHEMA = """
CREATE TABLE IF NOT EXISTS facilities (
    id                    INTEGER PRIMARY KEY,
    name                  TEXT NOT NULL,
    timezone              TEXT NOT NULL DEFAULT 'Asia/Kolkata',
    created_at            TEXT NOT NULL,
    slot_config_version   INTEGER NOT NULL DEFAULT 0   -- +1 every time the layout is saved
);
CREATE TABLE IF NOT EXISTS cameras (
    id                 INTEGER PRIMARY KEY,
    facility_id        INTEGER NOT NULL REFERENCES facilities(id),
    role               TEXT NOT NULL UNIQUE
                       CHECK (role IN ('cam_entrance','cam_slots','cam_exit')),
    last_heartbeat_at  TEXT             -- UTC ISO-8601; NULL = never heard from it
);
CREATE TABLE IF NOT EXISTS slots (
    id           INTEGER PRIMARY KEY,
    facility_id  INTEGER NOT NULL REFERENCES facilities(id),
    code         TEXT NOT NULL UNIQUE,  -- A1..A5, B1..B5
    side         TEXT NOT NULL CHECK (side IN ('left','right')),
    position     INTEGER NOT NULL,      -- 1..5, top to bottom
    polygon_json TEXT                   -- bay outline from /calibrate: [[x, y], ...] in 0..1
);
CREATE TABLE IF NOT EXISTS slot_current (
    slot_id     INTEGER PRIMARY KEY REFERENCES slots(id),
    state       TEXT NOT NULL CHECK (state IN ('available','occupied','unknown')),
    updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS slot_history (
    id          INTEGER PRIMARY KEY,
    slot_id     INTEGER NOT NULL REFERENCES slots(id),
    state       TEXT NOT NULL,
    changed_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS parking_sessions (
    id                INTEGER PRIMARY KEY,
    facility_id       INTEGER NOT NULL REFERENCES facilities(id),
    plate_raw         TEXT NOT NULL,     -- exactly what the camera read
    plate_normalized  TEXT NOT NULL,     -- cleaned, used for matching
    entry_at          TEXT NOT NULL,
    exit_at           TEXT,
    duration_seconds  INTEGER,
    status            TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','closed'))
);
-- Safety net: even if the code has a bug, the database refuses two active
-- sessions for the same plate.
CREATE UNIQUE INDEX IF NOT EXISTS one_active_session_per_plate
    ON parking_sessions(plate_normalized) WHERE status = 'active';
CREATE TABLE IF NOT EXISTS gate_events (
    id                INTEGER PRIMARY KEY,
    event_uuid        TEXT NOT NULL UNIQUE,  -- makes retries harmless (idempotent)
    direction         TEXT NOT NULL CHECK (direction IN ('entry','exit')),
    plate_raw         TEXT NOT NULL,
    plate_normalized  TEXT NOT NULL,
    confidence        REAL,
    occurred_at       TEXT NOT NULL,
    received_at       TEXT NOT NULL,
    outcome           TEXT NOT NULL,         -- entry_recorded | exit_recorded | review
    review_reason     TEXT,
    session_id        INTEGER REFERENCES parking_sessions(id)
);
CREATE TABLE IF NOT EXISTS review_items (
    id             INTEGER PRIMARY KEY,
    gate_event_id  INTEGER NOT NULL REFERENCES gate_events(id),
    reason         TEXT NOT NULL,   -- invalid_plate | duplicate_active_session | ...
    created_at     TEXT NOT NULL,
    resolved_at    TEXT,
    resolution     TEXT
);
CREATE TABLE IF NOT EXISTS staff_users (
    id             INTEGER PRIMARY KEY,
    username       TEXT NOT NULL UNIQUE,
    password_hash  TEXT NOT NULL,
    role           TEXT NOT NULL DEFAULT 'staff',
    created_at     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log (
    id      INTEGER PRIMARY KEY,
    at      TEXT NOT NULL,
    actor   TEXT NOT NULL,
    action  TEXT NOT NULL,
    detail  TEXT
);
"""


# ----------------------------------------------------------- connection ----
def connect(path: str | Path) -> sqlite3.Connection:
    """Open a connection with every safety setting switched on.

    These PRAGMAs are per-connection, so they live here and nowhere else.
    `isolation_level=None` means Python does not secretly open transactions;
    we open them ourselves in `write()`.
    """
    conn = sqlite3.connect(path, isolation_level=None, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")      # readers never block the writer
    conn.execute("PRAGMA synchronous=NORMAL")    # fast, still safe with WAL
    conn.execute("PRAGMA busy_timeout=5000")     # wait up to 5 s instead of failing
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def write(conn: sqlite3.Connection):
    """All-or-nothing write transaction.

    BEGIN IMMEDIATE grabs the write lock up front. Two workers writing at the
    same moment then queue politely instead of failing halfway through.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def init_db(path: str | Path) -> None:
    """Create tables, seed the facility/cameras/10 bays, reset heartbeats."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = connect(path)
    try:
        conn.executescript(SCHEMA)
        _add_column_if_missing(conn, "slots", "polygon_json", "TEXT")  # databases from Pass 1
        _add_column_if_missing(
            conn, "facilities", "slot_config_version", "INTEGER NOT NULL DEFAULT 0"
        )
        now = rules.to_utc_iso(rules.utc_now())
        with write(conn):
            if conn.execute("SELECT COUNT(*) FROM facilities").fetchone()[0] == 0:
                conn.execute(
                    "INSERT INTO facilities (id, name, created_at) VALUES (1, ?, ?)",
                    ("Park Assist Demo Lot", now),
                )
                for role in CAMERA_ROLES:
                    conn.execute(
                        "INSERT INTO cameras (facility_id, role) VALUES (1, ?)", (role,)
                    )
                for code in SLOT_CODES:
                    side = "left" if code[0] == "A" else "right"
                    cur = conn.execute(
                        "INSERT INTO slots (facility_id, code, side, position) VALUES (1, ?, ?, ?)",
                        (code, side, int(code[1])),
                    )
                    conn.execute(
                        "INSERT INTO slot_current (slot_id, state, updated_at)"
                        " VALUES (?, 'unknown', ?)",
                        (cur.lastrowid, now),
                    )
            # Why: a restarted server has not heard from any camera yet, so
            # every bay must read 'unknown' until a fresh heartbeat arrives.
            conn.execute("UPDATE cameras SET last_heartbeat_at = NULL")
    finally:
        conn.close()


def _add_column_if_missing(conn: sqlite3.Connection, table: str, column: str, kind: str) -> None:
    """Tiny migration: older database files lack columns added in later passes."""
    if column not in {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")


# ------------------------------------------------------- slot layout ----
def get_slot_config(conn: sqlite3.Connection) -> dict:
    """The saved bay outlines + a version number that changes on every save."""
    version = conn.execute("SELECT slot_config_version FROM facilities WHERE id = 1").fetchone()[0]
    rows = conn.execute("SELECT code, polygon_json FROM slots ORDER BY code").fetchall()
    slots = {r["code"]: json.loads(r["polygon_json"]) if r["polygon_json"] else None for r in rows}
    return {"config_version": version, "slots": slots}


def save_slot_config(conn: sqlite3.Connection, named: dict[str, list], now: datetime) -> dict:
    """Replace the whole layout and bump config_version (workers reload when it changes)."""
    with write(conn):
        for code in SLOT_CODES:
            poly = named.get(code)
            conn.execute(
                "UPDATE slots SET polygon_json = ? WHERE code = ?",
                (json.dumps(poly) if poly else None, code),
            )
        conn.execute("UPDATE facilities SET slot_config_version = slot_config_version + 1")
        conn.execute(
            "INSERT INTO audit_log (at, actor, action, detail) VALUES (?, 'calibrator', ?, ?)",
            (rules.to_utc_iso(now), "slot_layout_saved", f"{len(named)} bays"),
        )
    return get_slot_config(conn)


# ---------------------------------------------------------- public view ----
def public_slots(conn: sqlite3.Connection, now: datetime) -> dict:
    """Everything a driver may see. Deliberately contains NO plate data."""
    cam = conn.execute(
        "SELECT last_heartbeat_at FROM cameras WHERE role = 'cam_slots'"
    ).fetchone()
    fresh = rules.heartbeat_is_fresh(cam["last_heartbeat_at"] if cam else None, now)
    rows = conn.execute(
        "SELECT s.code, s.side, s.position, c.state, c.updated_at FROM slots s"
        " JOIN slot_current c ON c.slot_id = s.id ORDER BY s.code"
    ).fetchall()
    # Why per-bay freshness too: a heartbeat may report only some bays. A bay the
    # worker has stopped reporting must not keep showing an old 'available'.
    slots = [
        {
            "code": r["code"],
            "side": r["side"],
            "position": r["position"],
            "state": rules.public_slot_state(
                r["state"], fresh and rules.heartbeat_is_fresh(r["updated_at"], now)
            ),
        }
        for r in rows
    ]
    counts = {state: sum(s["state"] == state for s in slots) for state in SLOT_STATES}
    return {"slots": slots, "counts": counts, "stale": not fresh}


# --------------------------------------------------------- worker writes ----
def apply_slot_heartbeat(conn: sqlite3.Connection, states: dict[str, str], now: datetime) -> None:
    """Save slot states from the AI worker and mark cam_slots as alive."""
    stamp = rules.to_utc_iso(now)
    with write(conn):
        for code, state in states.items():
            row = conn.execute(
                "SELECT s.id, c.state FROM slots s JOIN slot_current c ON c.slot_id = s.id"
                " WHERE s.code = ?",
                (code,),
            ).fetchone()
            if row["state"] != state:  # keep history small: only record changes
                conn.execute(
                    "INSERT INTO slot_history (slot_id, state, changed_at) VALUES (?, ?, ?)",
                    (row["id"], state, stamp),
                )
            conn.execute(
                "UPDATE slot_current SET state = ?, updated_at = ? WHERE slot_id = ?",
                (state, stamp, row["id"]),
            )
        conn.execute("UPDATE cameras SET last_heartbeat_at = ? WHERE role = 'cam_slots'", (stamp,))


def slot_codes(conn: sqlite3.Connection) -> set[str]:
    return {r["code"] for r in conn.execute("SELECT code FROM slots")}


def record_gate_event(
    conn: sqlite3.Connection,
    *,
    event_uuid: str,
    direction: str,
    plate_raw: str,
    occurred_at: datetime,
    confidence: float | None,
    now: datetime,
) -> dict:
    """Handle one entrance/exit camera event. The whole thing is one transaction.

    Outcomes: `entry_recorded`, `exit_recorded`, or `review` (a human decides).
    We never guess: anything odd goes to the Review Queue.
    """
    with write(conn):
        # 1. Retried event? Return the original answer, change nothing.
        old = conn.execute(
            "SELECT id, outcome, review_reason, session_id FROM gate_events WHERE event_uuid = ?",
            (event_uuid,),
        ).fetchone()
        if old:
            return _result(old["outcome"], old["review_reason"], old["session_id"], True)

        plate = rules.normalize_plate(plate_raw)
        when = rules.to_utc_iso(occurred_at)
        outcome, reason, session_id = _decide(conn, direction, plate, plate_raw, when)

        event = conn.execute(
            "INSERT INTO gate_events (event_uuid, direction, plate_raw, plate_normalized,"
            " confidence, occurred_at, received_at, outcome, review_reason, session_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (event_uuid, direction, plate_raw, plate, confidence, when,
             rules.to_utc_iso(now), outcome, reason, session_id),
        )
        if outcome == "review":
            conn.execute(
                "INSERT INTO review_items (gate_event_id, reason, created_at) VALUES (?, ?, ?)",
                (event.lastrowid, reason, rules.to_utc_iso(now)),
            )
        conn.execute(
            "INSERT INTO audit_log (at, actor, action, detail) VALUES (?, 'worker', ?, ?)",
            (rules.to_utc_iso(now), f"gate_{direction}", outcome),
        )
        return _result(outcome, reason, session_id, False)


def _decide(conn, direction: str, plate: str, plate_raw: str, when: str):
    """The decision table. Returns (outcome, review_reason, session_id)."""
    if not rules.is_valid_plate(plate):
        return "review", "invalid_plate", None

    active = conn.execute(
        "SELECT id, entry_at FROM parking_sessions"
        " WHERE plate_normalized = ? AND status = 'active'",
        (plate,),
    ).fetchone()

    if direction == "entry":
        if active:  # same car is already inside: never open a second session
            return "review", "duplicate_active_session", active["id"]
        cur = conn.execute(
            "INSERT INTO parking_sessions (facility_id, plate_raw, plate_normalized, entry_at)"
            " VALUES (1, ?, ?, ?)",
            (plate_raw, plate, when),
        )
        return "entry_recorded", None, cur.lastrowid

    if not active:  # exit for a car we never saw enter
        return "review", "unmatched_exit", None
    try:
        seconds = rules.duration_seconds(active["entry_at"], when)
    except ValueError:  # exit earlier than entry
        return "review", "exit_before_entry", active["id"]
    conn.execute(
        "UPDATE parking_sessions SET exit_at = ?, duration_seconds = ?, status = 'closed'"
        " WHERE id = ?",
        (when, seconds, active["id"]),
    )
    return "exit_recorded", None, active["id"]


def _result(outcome: str, reason: str | None, session_id: int | None, duplicate: bool) -> dict:
    return {
        "ok": True,
        "duplicate": duplicate,
        "outcome": outcome,
        "review_reason": reason,
        "session_id": session_id,
    }
