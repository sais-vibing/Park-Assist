"""Gate worker: reads number plates at the entrance or the exit.

    python -m workers.gate_worker --role entrance --source buffer:entrance

Per picture:  motion gate (sleep when nothing moves) -> brighten if dark -> ALPR
              -> PlateVoter (needs 3 agreeing reads) -> save crop -> save event to disk
              -> POST to the server (retried until it works, same UUID every time).
"""

import argparse
import json
import os
import time
import uuid
from collections import Counter
from pathlib import Path
from typing import NamedTuple

import httpx

from app import rules
from workers.sources import FrameSource, get_worker_token

ROOT = Path(__file__).resolve().parent.parent
MODELS = ROOT / "models"
PENDING = ROOT / "data" / "pending_events"
CROPS = ROOT / "data" / "crops"


# ------------------------------------------------------------ the voter ----
class PlateEvent(NamedTuple):
    plate_raw: str  # what the camera read (may be junk if not readable)
    readable: bool  # False = "a car is here but I cannot read it": goes to the Review Queue
    confidence: float


class PlateVoter:
    """Decides when a plate is really read. Pure: no camera, no clock.

    Feed it ONE reading per picture: the OCR text, or None if no plate was seen.
      * 3 readings of the SAME valid plate within 2.0 s  -> confirmed (event returned once).
      * After that it is locked: the same parked car cannot fire again. The lock opens
        only after 2.5 s with no plate seen (the car has left).
      * Only junk readings for 3.0 s (>= 5 of them) -> an "unreadable" event, so a person
        looks at it. We never guess a plate.
    """

    def __init__(self, agree=3, window=2.0, clear_after=2.5, unreadable_after=3.0, unreadable_min=5):
        self.agree, self.window, self.clear_after = agree, window, clear_after
        self.unreadable_after, self.unreadable_min = unreadable_after, unreadable_min
        self._reset()

    def _reset(self) -> None:
        self.locked = False
        self.last_seen = None
        self._good: list[tuple] = []  # (time, normalized plate, raw text, confidence)
        self._bad: list[tuple] = []  # (time, raw text) of readings that are not valid plates

    def update(self, raw: str | None, now: float, confidence: float = 1.0) -> PlateEvent | None:
        gap = None if self.last_seen is None else now - self.last_seen
        if raw is None:
            if gap is not None and gap >= self.clear_after:
                self._reset()  # nothing there for a while: ready for the next car
            return None
        self.last_seen = now
        if self.locked:
            return None  # same car still at the gate

        plate = rules.normalize_plate(raw)
        if rules.is_valid_plate(plate):
            self._bad.clear()
            self._good = [g for g in self._good if now - g[0] <= self.window]
            self._good.append((now, plate, raw, confidence))
            agreeing = [g for g in self._good if g[1] == plate]
            if len(agreeing) >= self.agree:
                self.locked = True
                return PlateEvent(agreeing[-1][2], True, sum(g[3] for g in agreeing) / len(agreeing))
            return None

        self._bad.append((now, raw))
        if len(self._bad) >= self.unreadable_min and now - self._bad[0][0] >= self.unreadable_after:
            self.locked = True
            text = Counter(r for _, r in self._bad).most_common(1)[0][0]
            return PlateEvent(text, False, 0.0)
        return None


# ------------------------------------------------ never lose an event ----
def save_pending(event: dict, folder: Path = PENDING) -> Path:
    """Write the event to disk BEFORE sending it, so a crash or outage loses nothing."""
    folder.mkdir(parents=True, exist_ok=True)
    temp = folder / f"{event['event_uuid']}.tmp"
    temp.write_text(json.dumps(event))
    final = temp.with_suffix(".json")
    os.replace(temp, final)  # atomic: a half-written file can never be picked up
    return final


def flush_pending(deliver, folder: Path = PENDING) -> int:
    """Send saved events oldest-first. `deliver(event)` says 'ok', 'retry' or 'reject'.

    ok -> file deleted.   retry -> stop and try again later (server down).
    reject -> server will never accept it; set aside as *.rejected for a human to look at.
    """
    sent = 0
    for path in sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime):
        verdict = deliver(json.loads(path.read_text()))
        if verdict == "retry":
            break
        if verdict == "reject":
            path.replace(path.with_suffix(".rejected"))
        else:
            path.unlink()
            sent += 1
    return sent


def make_deliver(api: httpx.Client):
    def deliver(event: dict) -> str:
        try:
            status = api.post("/api/v1/internal/gate-events", json=event).status_code
        except httpx.HTTPError:
            return "retry"  # server unreachable
        if status == 200:
            return "ok"
        if status >= 500 or status in (401, 408, 429):
            return "retry"
        return "reject"

    return deliver


# ------------------------------------------------- day + night helpers ----
class MotionGate:
    """Say 'look now' only while the picture is changing (and a few seconds after)."""

    def __init__(self, changed_fraction=0.01, hold_seconds=4.0):
        self.changed_fraction, self.hold = changed_fraction, hold_seconds
        self._previous = None
        self._last_motion = None

    def is_active(self, frame, now: float) -> bool:
        import cv2

        small = cv2.GaussianBlur(cv2.cvtColor(cv2.resize(frame, (160, 90)), cv2.COLOR_BGR2GRAY), (5, 5), 0)
        if self._previous is None:
            self._last_motion = now  # first picture: look once
        elif (cv2.absdiff(self._previous, small) > 25).mean() > self.changed_fraction:
            self._last_motion = now
        self._previous = small
        return now - self._last_motion < self.hold


def enhance_if_dark(frame, dark_below: int = 70):
    """Evening/night: gently lift contrast (CLAHE on brightness only). Daytime: untouched."""
    import cv2

    lightness, a, b = cv2.split(cv2.cvtColor(frame, cv2.COLOR_BGR2LAB))
    if lightness.mean() >= dark_below:
        return frame
    lightness = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(lightness)
    return cv2.cvtColor(cv2.merge((lightness, a, b)), cv2.COLOR_LAB2BGR)


# ------------------------------------------------------------ the ALPR ----
def load_alpr():
    """fast-alpr with its model files kept in models/ (git-ignored), not in ~/.cache."""
    import fast_plate_ocr.inference.hub as ocr_hub
    import open_image_models.detection.core.hub as detector_hub
    from fast_alpr import ALPR

    detector_hub.MODEL_CACHE_DIR = MODELS / "alpr-detector"
    ocr_hub.MODEL_CACHE_DIR = MODELS / "alpr-ocr"
    return ALPR(
        detector_model="yolo-v9-t-384-license-plate-end2end",
        ocr_model="cct-xs-v2-global-model",
    )


def read_best_plate(alpr, frame):
    """(text, confidence, plate_crop) of the most confident plate in the picture, or None."""
    results = alpr.predict(frame)
    if not results:
        return None
    best = max(results, key=lambda r: r.detection.confidence)
    box = best.detection.bounding_box
    height, width = frame.shape[:2]
    pad = int(0.15 * (box.x2 - box.x1))  # a little margin around the plate
    crop = frame[
        max(0, int(box.y1) - pad) : min(height, int(box.y2) + pad),
        max(0, int(box.x1) - pad) : min(width, int(box.x2) + pad),
    ]
    if best.ocr is None:
        return "", 0.0, crop  # a plate was found but nothing could be read from it
    conf = best.ocr.confidence
    conf = sum(conf) / len(conf) if isinstance(conf, list) else conf
    return best.ocr.text.replace("_", ""), float(conf), crop


# ------------------------------------------------------------ main loop ----
def emit(direction: str, plate: PlateEvent, crop, api: httpx.Client) -> dict:
    """Save crop + event to disk, then try to send. Returns the event."""
    import cv2

    event = {
        "event_uuid": str(uuid.uuid4()),  # permanent: reused on every retry
        "direction": direction,
        "plate_raw": plate.plate_raw,
        "occurred_at": rules.to_utc_iso(rules.utc_now()),
        "confidence": round(plate.confidence, 3),
    }
    if crop is not None and crop.size:
        CROPS.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(CROPS / f"{event['event_uuid']}.jpg"), crop)
    save_pending(event)
    flush_pending(make_deliver(api))
    label = plate.plate_raw if plate.readable else f"UNREADABLE ({plate.plate_raw!r})"
    print(f"[{direction}] {label}  uuid={event['event_uuid'][:8]}")
    return event


def run(role: str, source: str, url: str, token: str, fps: float = 6.0) -> None:
    direction = "entry" if role == "entrance" else "exit"
    api = httpx.Client(base_url=url, headers={"X-Worker-Token": token}, timeout=5)
    camera = FrameSource(source, url, token)
    alpr = load_alpr()
    voter, motion = PlateVoter(), MotionGate()
    print(f"[{direction}] watching '{source}'")

    last_flush, last_crop = 0.0, None
    while True:
        started = time.time()
        if started - last_flush >= 2:  # replay anything saved while the server was down
            last_flush = started
            flush_pending(make_deliver(api))

        frame = camera.read()
        if frame is not None and motion.is_active(frame, started):
            found = read_best_plate(alpr, enhance_if_dark(frame))
            if found:
                text, conf, last_crop = found
                event = voter.update(text, started, conf)
            else:
                event = voter.update(None, started)  # we looked, and saw no plate
            if event:
                emit(direction, event, last_crop, api)
        # (when the motion gate sleeps we do NOT tell the voter "no plate": we did not look)
        time.sleep(max(0.0, 1.0 / fps - (time.time() - started)))


def main() -> None:
    parser = argparse.ArgumentParser(description="Park Assist entrance/exit plate worker")
    parser.add_argument("--role", choices=["entrance", "exit"], required=True)
    parser.add_argument("--source", help="default: buffer:<role>")
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--fps", type=float, default=6.0)
    args = parser.parse_args()
    try:
        run(args.role, args.source or f"buffer:{args.role}", args.url, get_worker_token(), args.fps)
    except KeyboardInterrupt:
        print(f"[{args.role}] stopped")


if __name__ == "__main__":
    main()
