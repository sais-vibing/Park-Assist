"""Park Assist web server.

Two public pages, one public JSON endpoint, and a few token-protected
endpoints for the camera phone and the (Pass 2) AI workers.
No AI runs inside any route here: workers do the thinking and report results.
"""

import hmac
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import AwareDatetime, BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from app import database, rules
from app.camera_buffer import ROLES, CameraBuffer

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
MAX_FRAME_BYTES = 2_000_000  # a phone JPEG is ~100-400 KB; 2 MB is a generous cap


class Settings(BaseSettings):
    """Read from environment variables or the git-ignored `.env` file."""

    model_config = SettingsConfigDict(
        env_prefix="PARK_ASSIST_", env_file=ROOT / ".env", extra="ignore"
    )

    db_path: Path = ROOT / "data" / "park_assist.db"
    # Dev default so tests and first runs work. `run.py` writes a random one to .env.
    worker_token: str = "dev-worker-token"


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.settings = Settings()
    app.state.frames = CameraBuffer()
    database.init_db(app.state.settings.db_path)
    yield


app = FastAPI(title="Park Assist", lifespan=lifespan, docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=WEB / "static"), name="static")


@contextmanager
def db(request: Request):
    """One short-lived database connection per request."""
    conn = database.connect(request.app.state.settings.db_path)
    try:
        yield conn
    finally:
        conn.close()


def require_worker_token(
    request: Request,
    x_worker_token: str | None = Header(default=None),
    token: str | None = Query(default=None),
) -> None:
    """Protect worker/camera endpoints. Accepts a header or `?token=`."""
    supplied = x_worker_token or token or ""
    expected = request.app.state.settings.worker_token
    # compare_digest: constant-time comparison, so the token can't be guessed by timing
    if not hmac.compare_digest(supplied.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="bad or missing worker token")


# ---------------------------------------------------------------- pages ----
@app.get("/", include_in_schema=False)
def driver_map() -> FileResponse:
    return FileResponse(WEB / "index.html")


@app.get("/camera", include_in_schema=False)
def phone_camera() -> FileResponse:
    return FileResponse(WEB / "camera.html")


# ------------------------------------------------------------ public API ----
@app.get("/api/v1/public/slots")
def public_slots(request: Request, response: Response) -> dict:
    """What the QR driver map shows: bay states and counts. No plates, ever."""
    response.headers["Cache-Control"] = "no-store"  # drivers must never see an old answer
    now = rules.utc_now()
    with db(request) as conn:
        data = database.public_slots(conn, now)
    return {"server_time": rules.to_utc_iso(now), **data}


# ----------------------------------------------------- worker-only API ----
class GateEvent(BaseModel):
    event_uuid: str = Field(min_length=8, max_length=64)  # same UUID on retry = no duplicate
    direction: Literal["entry", "exit"]
    plate_raw: str = Field(max_length=32)  # exactly what the camera read
    occurred_at: AwareDatetime  # must include a timezone
    confidence: float | None = Field(default=None, ge=0, le=1)


@app.post("/api/v1/internal/gate-events", dependencies=[Depends(require_worker_token)])
def gate_event(event: GateEvent, request: Request) -> dict:
    with db(request) as conn:
        return database.record_gate_event(
            conn,
            event_uuid=event.event_uuid,
            direction=event.direction,
            plate_raw=event.plate_raw,
            occurred_at=event.occurred_at,
            confidence=event.confidence,
            now=rules.utc_now(),
        )


class SlotHeartbeat(BaseModel):
    slots: dict[str, Literal["available", "occupied", "unknown"]]  # e.g. {"A1": "occupied"}


@app.post("/api/v1/internal/slots/heartbeat", dependencies=[Depends(require_worker_token)])
def slots_heartbeat(body: SlotHeartbeat, request: Request) -> dict:
    with db(request) as conn:
        unknown = set(body.slots) - database.slot_codes(conn)
        if unknown:
            raise HTTPException(status_code=422, detail=f"unknown slot codes: {sorted(unknown)}")
        database.apply_slot_heartbeat(conn, body.slots, rules.utc_now())
    return {"ok": True}


@app.post("/api/v1/camera/frame/{role}", dependencies=[Depends(require_worker_token)])
async def upload_frame(role: str, request: Request) -> dict:
    """The phone posts raw JPEG bytes here, several times a second."""
    if role not in ROLES:
        raise HTTPException(status_code=404, detail=f"role must be one of {ROLES}")
    if int(request.headers.get("content-length") or 0) > MAX_FRAME_BYTES:
        raise HTTPException(status_code=413, detail="frame too large")
    jpeg = await request.body()
    if len(jpeg) > MAX_FRAME_BYTES:
        raise HTTPException(status_code=413, detail="frame too large")
    if not jpeg.startswith(b"\xff\xd8"):  # every JPEG starts with these two bytes
        raise HTTPException(status_code=415, detail="body is not a JPEG")
    request.app.state.frames.put(role, jpeg)
    return {"ok": True, "bytes": len(jpeg)}


@app.get("/api/v1/camera/frame/{role}", dependencies=[Depends(require_worker_token)])
def latest_frame(role: str, request: Request) -> Response:
    """AI workers fetch the newest frame here."""
    if role not in ROLES:
        raise HTTPException(status_code=404, detail=f"role must be one of {ROLES}")
    latest = request.app.state.frames.latest(role)
    if latest is None:
        raise HTTPException(status_code=404, detail="no frame received yet")
    jpeg, received_at = latest
    return Response(
        jpeg,
        media_type="image/jpeg",
        headers={"Cache-Control": "no-store", "X-Frame-Received-At": f"{received_at:.3f}"},
    )
