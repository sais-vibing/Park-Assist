"""Park Assist backend API (FastAPI).

    GET  /health                       workers, loaded models, Supabase reachability
    POST /api/v1/test-frame/{role}     run one image file through the slots / entrance / exit pipeline
    POST /api/v1/auto-detect-slots     find the 10 bay polygons from painted lines (OpenCV)
    POST /api/v1/ingest/{role}         one JPEG pushed straight from the operator's phone (Local Backend URL)

Started by run.py together with the camera workers. Listens on 127.0.0.1 only: this API is
for the operator's own machine and is never exposed to customers. Should a request arrive from anywhere else
(another host name, or forwarded by a proxy), ONLY the ingest endpoint answers, and only to a signed-in operator.
"""

from __future__ import annotations

import os

import httpx
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

import rules
import vision
from db import ParkingStore

app = FastAPI(title="Park Assist backend", version="3.0")
_store: ParkingStore | None = None

INGEST = "/api/v1/ingest/"
MAX_FRAME_BYTES = 2 * 1024 * 1024  # same limit as the live-frames bucket
LOCAL_HOSTS = ("127.0.0.1", "localhost", "[::1]")
# Pages allowed to push frames: any Vercel deployment and localhost, or exactly ADMIN_ORIGIN when it is set (custom
# domain). This is not the lock: every request must also carry an operator's sign-in token.
ADMIN_ORIGINS = r"https://[a-z0-9-]+\.vercel\.app|http://(localhost|127\.0\.0\.1)(:\d+)?"


@app.middleware("http")
async def only_ingest_from_outside(request: Request, call_next):
    """The other endpoints have no sign-in because only this machine can reach them. A proxy must not change that."""
    host = request.headers.get("host", "").rsplit(":", 1)[0] if "]" not in request.headers.get("host", "") else "[::1]"
    forwarded = any(name in request.headers for name in ("cf-connecting-ip", "x-forwarded-for", "forwarded"))
    if (forwarded or host not in LOCAL_HOSTS) and not request.url.path.startswith(INGEST):
        return JSONResponse({"detail": "not found"}, status_code=404)
    return await call_next(request)


def allow_admin_site() -> None:
    """CORS for the admin site. Called by run.py after backend/.env is loaded."""
    own = [origin.strip().rstrip("/") for origin in (os.environ.get("ADMIN_ORIGIN") or "").split(",") if origin.strip()]
    app.add_middleware(CORSMiddleware, allow_origins=own, allow_origin_regex=None if own else ADMIN_ORIGINS,
                       allow_methods=["POST"], allow_headers=["Authorization", "Content-Type"], max_age=3600)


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
    workers = {role: dict(info) for role, info in list(vision.STATUS.items())}  # workers may join now
    healthy = supabase_ok and all(w.get("state") == "running" for w in workers.values())
    return {
        "status": "ok" if healthy else "degraded",
        "supabase": supabase_ok,
        "models": dict(vision.MODEL_INFO),
        "workers": workers,
        "time_utc": rules.to_utc_iso(rules.utc_now()),
    }


def _require_operator(authorization: str) -> None:
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(401, "operator sign-in token missing")
    try:
        allowed = get_store().is_operator(token.strip())
    except (httpx.HTTPError, RuntimeError, ValueError) as err:  # ValueError: the answer was not JSON
        raise HTTPException(503, "cannot check the sign-in right now") from err
    if not allowed:
        raise HTTPException(403, "not a signed-in operator")


async def _small_body(request: Request) -> bytes:
    """The body, refused as soon as it grows past the limit (it is never read in full first)."""
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_FRAME_BYTES:
            raise HTTPException(413, "frame is larger than 2 MB")
    return bytes(body)


@app.post(INGEST + "{role}", status_code=202)
async def ingest(role: str, request: Request) -> dict:
    """The newest camera frame (raw JPEG body), handed to that role's worker without touching Supabase Storage.

    From there on it is the same pipeline as a Storage frame: detection, debounce or vote, database.
    """
    if role not in vision.ROLES:
        raise HTTPException(404, "role must be slots, entrance or exit")
    await run_in_threadpool(_require_operator, request.headers.get("authorization", ""))
    if vision.source_spec(role) != "mobile":
        raise HTTPException(409, f"{role} uses a local camera on this backend, not the phone")
    jpeg = await _small_body(request)
    if not jpeg.startswith(b"\xff\xd8\xff"):
        raise HTTPException(415, "body must be one JPEG image")
    return {"accepted": True, "frame": vision.DIRECT.put(role, jpeg)}


@app.post("/api/v1/auto-detect-slots")
def auto_detect_slots(file: UploadFile | None = File(None), commit: bool = False) -> dict:
    """Detect A1-A5 / B1-B5 from an uploaded image, or from the newest live-frames/<facility>/slots.jpg.

    Dry run by default. With ?commit=true a clean result is saved to slots.polygon (the admin
    editor picks it up over Realtime). A failed detection never writes anything.
    Not `async`: it takes seconds, so FastAPI runs it on a thread and /ingest keeps answering meanwhile.
    """
    if file is not None:
        frame, source = vision.decode_jpeg(file.file.read()), f"upload {file.filename}"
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
def test_frame(role: str, file: UploadFile = File(...), commit: bool = False) -> dict:
    """Run one picture through the pipeline for `role`.

    Dry run by default: shows what WOULD happen and writes nothing. With ?commit=true an
    entrance/exit read is handed to the real session logic (a single frame skips the
    3-read vote, so use it for testing only). Slot results are never written from here.
    Not `async`, for the same reason as auto_detect_slots.
    """
    if role not in vision.ROLES:
        raise HTTPException(404, "role must be slots, entrance or exit")
    frame = vision.decode_jpeg(file.file.read())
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
                "note": "single frame: the live worker needs 2 occupied / 3 empty frames in a row"}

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
