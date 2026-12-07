"""Supabase access and the parking-session state machine.

Every decision (valid plate? duplicate? unmatched exit?) is made by the pure functions in
rules.py; this file only carries them out against Supabase. Uses the secret key from
backend/.env, which never leaves this machine.
"""

from __future__ import annotations

import os
import threading
from collections import OrderedDict
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

import rules

ENV_FILE = Path(__file__).resolve().parent / ".env"
PLATE_CROPS = "plate-crops"
LIVE_FRAMES = "live-frames"
DETECT_REQUEST = "detect_slots_request.json"
UNIQUE_VIOLATION = "23505"  # Postgres error code: a unique index refused the row


def load_settings() -> dict[str, str]:
    """Read backend/.env by path (works from any working directory). Values are stripped."""
    load_dotenv(ENV_FILE)
    get = lambda name, default="": (os.environ.get(name) or default).strip()  # noqa: E731
    return {
        "url": get("SUPABASE_URL"),
        "key": get("SUPABASE_SECRET_KEY"),
        "facility_id": get("FACILITY_ID", "epcet"),
    }


def connect():
    """A Supabase client using the backend secret key (bypasses RLS, so never ship it to a browser)."""
    from supabase import create_client

    settings = load_settings()
    if not settings["url"] or not settings["key"]:
        raise RuntimeError(f"SUPABASE_URL and SUPABASE_SECRET_KEY must be set in {ENV_FILE}")
    return create_client(settings["url"], settings["key"])


def _is_unique_violation(err: Exception) -> bool:
    return getattr(err, "code", None) == UNIQUE_VIOLATION or UNIQUE_VIOLATION in str(err)


class ParkingStore:
    """All reads and writes the workers need. `client` is injectable so tests can use a fake."""

    def __init__(self, client=None, facility_id: str | None = None):
        self.client = client if client is not None else connect()
        self.facility_id = facility_id or load_settings()["facility_id"]
        # Why: a retried event must return its first result, not be re-judged against a
        # database the first attempt already changed (e.g. a retried exit is NOT "unmatched").
        self._done: OrderedDict[str, dict] = OrderedDict()
        self._lock = threading.Lock()

    # ---------------------------------------------------------- health ----
    def ping(self) -> bool:
        try:
            self.client.table("facilities").select("id").eq("id", self.facility_id).limit(1).execute()
            return True
        except Exception:  # noqa: BLE001 - any failure means "not reachable"
            return False

    # ------------------------------------------------------------ entry ----
    def process_entry(self, plate_raw: str, confidence: float, crop_jpeg: bytes | None = None,
                      occurred_at: datetime | None = None, event_uuid: str | None = None) -> dict:
        """Open a session, or send the read to the Review Queue. Safe to retry."""
        occurred_at = occurred_at or rules.utc_now()
        event_uuid = event_uuid or rules.make_event_uuid(self.facility_id, "entrance", plate_raw, occurred_at)
        with self._lock:
            if event_uuid in self._done:
                return self._done[event_uuid]
            plate = rules.check_plate(plate_raw, confidence)
            active = self.active_session(plate.plate_normalized) if plate.valid else None
            decision = rules.decide_entry(plate, active is not None)
            if decision.action == "open_session":
                result = self._open_session(event_uuid, plate, occurred_at, crop_jpeg)
            else:
                result = self._review(event_uuid, "entrance", plate, decision.reason, crop_jpeg)
            return self._remember(event_uuid, result)

    def _open_session(self, event_uuid, plate: rules.PlateCheck, occurred_at, crop_jpeg) -> dict:
        row = {
            "facility_id": self.facility_id,
            "event_uuid": event_uuid,
            "plate_raw": plate.plate_raw,
            "plate_normalized": plate.plate_normalized,
            "entry_at": rules.to_utc_iso(occurred_at),
            "status": "active",
        }
        try:
            self.client.table("parking_sessions").insert(row).execute()
        except Exception as err:
            if not _is_unique_violation(err):
                raise
            # Either this exact event was already stored (a retry), or another active session for
            # the plate appeared between our check and the insert (a race). Tell them apart.
            if self._session_by_event(event_uuid):
                return {"event_uuid": event_uuid, "action": "open_session", "plate": plate.plate_normalized}
            return self._review(event_uuid, "entrance", plate, rules.REASON_DUPLICATE, crop_jpeg)
        return {"event_uuid": event_uuid, "action": "open_session", "plate": plate.plate_normalized}

    # ------------------------------------------------------------- exit ----
    def process_exit(self, plate_raw: str, confidence: float, crop_jpeg: bytes | None = None,
                     occurred_at: datetime | None = None, event_uuid: str | None = None) -> dict:
        """Close the plate's active session, or send the read to the Review Queue. Safe to retry."""
        occurred_at = occurred_at or rules.utc_now()
        event_uuid = event_uuid or rules.make_event_uuid(self.facility_id, "exit", plate_raw, occurred_at)
        with self._lock:
            if event_uuid in self._done:
                return self._done[event_uuid]
            plate = rules.check_plate(plate_raw, confidence)
            active = self.active_session(plate.plate_normalized) if plate.valid else None
            decision = rules.decide_exit(plate, active["entry_at"] if active else None, occurred_at)
            if decision.action == "close_session":
                result = self._close_session(event_uuid, plate, active, occurred_at, crop_jpeg)
            else:
                result = self._review(event_uuid, "exit", plate, decision.reason, crop_jpeg)
            return self._remember(event_uuid, result)

    def _close_session(self, event_uuid, plate, active: dict, occurred_at, crop_jpeg) -> dict:
        seconds = rules.duration_seconds(active["entry_at"], occurred_at)
        update = {"status": "closed", "exit_at": rules.to_utc_iso(occurred_at), "duration_seconds": seconds}
        # Conditional on status='active': if something else closed it meanwhile, nothing is overwritten.
        res = (self.client.table("parking_sessions").update(update)
               .eq("id", active["id"]).eq("status", "active").execute())
        if not res.data:
            return self._review(event_uuid, "exit", plate, rules.REASON_UNMATCHED, crop_jpeg)
        return {"event_uuid": event_uuid, "action": "close_session", "plate": plate.plate_normalized,
                "session_id": active["id"], "duration_seconds": seconds}

    # ----------------------------------------------------------- review ----
    def _review(self, event_uuid, role: str, plate: rules.PlateCheck, reason: str, crop_jpeg) -> dict:
        row = {
            "facility_id": self.facility_id,
            "event_uuid": event_uuid,
            "role": role,
            "plate_raw": plate.plate_raw or None,
            "reason": reason,
            "crop_url": self.upload_crop(event_uuid, crop_jpeg),  # storage PATH; the admin UI signs it
            "status": "open",
        }
        self.client.table("review_items").upsert(row, on_conflict="event_uuid", ignore_duplicates=True).execute()
        return {"event_uuid": event_uuid, "action": "review", "reason": reason, "plate": plate.plate_normalized}

    def upload_crop(self, event_uuid: str, crop_jpeg: bytes | None) -> str | None:
        if not crop_jpeg:
            return None
        path = f"{self.facility_id}/{event_uuid}.jpg"
        self.client.storage.from_(PLATE_CROPS).upload(
            path, crop_jpeg, {"content-type": "image/jpeg", "upsert": "true"}
        )
        return path

    # ---------------------------------------------------------- lookups ----
    def active_session(self, plate_normalized: str) -> dict | None:
        res = (self.client.table("parking_sessions").select("id, entry_at")
               .eq("facility_id", self.facility_id).eq("plate_normalized", plate_normalized)
               .eq("status", "active").limit(1).execute())
        return res.data[0] if res.data else None

    def _session_by_event(self, event_uuid: str) -> bool:
        res = self.client.table("parking_sessions").select("id").eq("event_uuid", event_uuid).limit(1).execute()
        return bool(res.data)

    def _remember(self, event_uuid: str, result: dict) -> dict:
        self._done[event_uuid] = result
        while len(self._done) > 500:
            self._done.popitem(last=False)
        return result

    # ------------------------------------------------- slots & cameras ----
    def slot_polygons(self) -> dict[str, list]:
        """{slot_id: [[x, y] x4]} in normalized (0..1) frame coordinates."""
        res = self.client.table("slots").select("id, polygon").eq("facility_id", self.facility_id).execute()
        return {r["id"]: r["polygon"] for r in res.data if isinstance(r.get("polygon"), list) and len(r["polygon"]) >= 3}

    def set_slot_polygons(self, polygons: dict[str, list]) -> None:
        """Save auto-detected bay polygons. Each update fires Realtime, so the admin editor snaps to them."""
        for slot_id, polygon in polygons.items():
            self.client.table("slots").update({"polygon": polygon}).eq("id", slot_id).eq(
                "facility_id", self.facility_id).execute()

    def set_slot_status(self, slot_id: str, status: str) -> None:
        # updated_at is stamped by the database trigger (server clock), never by this machine.
        self.client.table("slots").update({"status": status}).eq("id", slot_id).eq(
            "facility_id", self.facility_id).execute()

    def heartbeat(self, role: str, source_type: str, active: bool = True) -> None:
        """Mark a LOCAL camera alive (or off). last_seen_at is stamped by the database trigger.

        Why not for the phone: in 'mobile' mode the phone writes its own heartbeat. If the backend
        also wrote one, a dead phone would look alive and customers could see a stale 'available'.
        """
        row = {"role": role, "facility_id": self.facility_id, "source_type": source_type, "is_active": active}
        if active:
            row["last_seen_at"] = rules.to_utc_iso(rules.utc_now())  # overwritten by the trigger
        self.client.table("camera_heartbeats").upsert(row, on_conflict="role").execute()

    def camera_heartbeat(self, role: str) -> dict | None:
        res = self.client.table("camera_heartbeats").select("*").eq("role", role).limit(1).execute()
        return res.data[0] if res.data else None

    def download_live_frame(self, role: str) -> bytes:
        return self.client.storage.from_(LIVE_FRAMES).download(f"{self.facility_id}/{role}.jpg")

    # ------------------------------------------- auto-detect trigger file ----
    # The admin page asks for slot auto-detection by uploading live-frames/<facility>/detect_slots_request.json
    # (no new tables). The slots worker polls for it, deletes it, and runs the detector.
    def _detect_request_path(self) -> str:
        return f"{self.facility_id}/{DETECT_REQUEST}"

    def detect_request(self) -> bytes | None:
        """The pending request file's bytes, or None when there is none (the normal case)."""
        try:
            return self.client.storage.from_(LIVE_FRAMES).download(self._detect_request_path())
        except Exception as err:
            text = str(err).lower()
            if "not found" in text or "404" in text or "does not exist" in text:
                return None
            raise

    def clear_detect_request(self) -> None:
        self.client.storage.from_(LIVE_FRAMES).remove([self._detect_request_path()])
