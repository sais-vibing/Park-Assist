"""Park Assist backend API (FastAPI).

    GET  /health                       workers, loaded models, Supabase reachability
    POST /api/v1/test-frame/{role}     run one image file through the slots / entrance / exit pipeline

Started by run.py together with the camera workers. Listens on 127.0.0.1 only: this API is
for the operator's own machine and is never exposed to customers.
"""

from __future__ import annotations

from fastapi import FastAPI, File, HTTPException, UploadFile

import rules
import vision
from db import ParkingStore

app = FastAPI(title="Park Assist backend", version="3.0")
_store: ParkingStore | None = None


def set_store(store: ParkingStore) -> None:
    """run.py shares its Supabase store with the API, so both use one client."""
    global _store
    _store = store


def get_store() -> ParkingStore:
    global _store
    if _store is None:
        _store = ParkingStore()
    return _store


@app.get("/health")
def health() -> dict:
    try:
        supabase_ok = get_store().ping()
    except Exception:  # noqa: BLE001 - missing .env or no network
        supabase_ok = False
    workers = {role: dict(info) for role, info in vision.STATUS.items()}
    healthy = supabase_ok and all(w.get("state") == "running" for w in workers.values())
    return {
        "status": "ok" if healthy else "degraded",
        "supabase": supabase_ok,
        "models": dict(vision.MODEL_INFO),
        "workers": workers,
        "time_utc": rules.to_utc_iso(rules.utc_now()),
    }


@app.post("/api/v1/test-frame/{role}")
async def test_frame(role: str, file: UploadFile = File(...), commit: bool = False) -> dict:
    """Run one picture through the pipeline for `role`.

    Dry run by default: shows what WOULD happen and writes nothing. With ?commit=true an
    entrance/exit read is handed to the real session logic (a single frame skips the
    3-read vote, so use it for testing only). Slot results are never written from here.
    """
    if role not in ("slots", "entrance", "exit"):
        raise HTTPException(404, "role must be slots, entrance or exit")
    frame = vision.decode_jpeg(await file.read())
    if frame is None:
        raise HTTPException(400, "not a readable image (JPEG or PNG)")

    if role == "slots":
        boxes = vision.detect_vehicles(frame)
        detector = vision.SlotDetector(get_store().slot_polygons())
        return {"role": role, "vehicles": [[round(v, 1) for v in b] for b in boxes],
                "occupied": detector.raw_occupancy(frame, boxes),
                "note": "single frame: the live worker needs 3 occupied / 5 empty frames in a row"}

    found = vision.PlateReader().read(frame)
    if found is None:
        return {"role": role, "plate": None, "decision": None, "note": "no plate-like text found"}
    text, confidence, crop = found
    check = rules.check_plate(text, confidence)
    store = get_store()
    if commit:
        handle = store.process_entry if role == "entrance" else store.process_exit
        return {"role": role, "plate": check.__dict__, "committed": True, "result": handle(text, confidence, crop)}

    active = store.active_session(check.plate_normalized) if check.valid else None
    if role == "entrance":
        decision = rules.decide_entry(check, active is not None)
    else:
        decision = rules.decide_exit(check, active["entry_at"] if active else None, rules.utc_now())
    return {"role": role, "plate": check.__dict__, "committed": False, "decision": decision.__dict__}
