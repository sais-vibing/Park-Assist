"""Park Assist backend API (FastAPI).

    GET  /health                       workers, loaded models, Supabase reachability
    POST /api/v1/test-frame/{role}     run one image file through the slots / entrance / exit pipeline
    POST /api/v1/auto-detect-slots     find the 10 bay polygons from painted lines (OpenCV)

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


@app.post("/api/v1/auto-detect-slots")
async def auto_detect_slots(file: UploadFile | None = File(None), commit: bool = False) -> dict:
    """Detect A1-A5 / B1-B5 from an uploaded image, or from the newest live-frames/<facility>/slots.jpg.

    Dry run by default. With ?commit=true a clean result is saved to slots.polygon (the admin
    editor picks it up over Realtime). A failed detection never writes anything.
    """
    if file is not None:
        frame, source = vision.decode_jpeg(await file.read()), f"upload {file.filename}"
    else:
        try:
            data = get_store().download_live_frame("slots")
        except Exception as err:  # nothing uploaded yet, or no backend/.env
            raise HTTPException(404, f"no slots frame in live-frames: {err}") from err
        frame, source = vision.decode_jpeg(data), "live-frames slots.jpg"
    if frame is None:
        raise HTTPException(400, "not a readable image (JPEG or PNG)")
    result = vision.detect_slot_polygons(frame)
    committed = False
    if commit and result["ok"]:
        get_store().set_slot_polygons(result["polygons"])
        committed = True
    vision.log("slots", f"AUTO-DETECT via API ({source}): {'ok' if result['ok'] else 'failed'}"
                        f"{', saved' if committed else ''}")
    return {**result, "committed": committed, "source": source}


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
        detector = vision.SlotDetector(get_store().slot_polygons())
        occupied = detector.raw_occupancy(frame)
        vehicles = [{"model": v["model"], "label": v["label"], "conf": round(v["conf"], 3),
                     "box": [round(c, 1) for c in v["box"]], "bays": v.get("bays", {})}
                    for v in detector.last_vehicles]
        return {"role": role, "vehicles": vehicles, "occupied": occupied,
                "cpu_ms": {k: round(v, 1) for k, v in detector.last_timings.items()},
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
