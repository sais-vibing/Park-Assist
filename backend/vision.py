"""Cameras and AI: where frames come from, which bays are taken, which plate is at the gate.

    FrameSource            the newest frame: 'mobile' (phone, direct or via Supabase) or a local camera index
    load_* / detect_*      the YOLO models and what they see in one frame
    SlotDetector           frame -> bay states, steadied by rules.SlotDebouncer
    detect_slot_polygons   frame -> the 10 bay polygons (Auto-Detect Slots)
    PlateReader            frame -> plate text
    run_slots / run_gate   the worker loops started by run.py (one thread each)

The parts without shared state live in their own files and stay importable from here:
    frames.py            local webcam, pushed phone frames, JPEG helpers
    occupancy.py         vehicle footprints against bay polygons (pure geometry)
    overhead_finder.py   painted bays seen from straight above; bay_finder.py: from any other angle
    plates.py            PaddleOCR and choosing the plate text

Heavy libraries (cv2, ultralytics, paddleocr) are imported inside functions so that
`rules.py` and its tests never need them.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

import plates
import rules
from frames import ROLES as ROLES
from frames import DirectFrames, decode_jpeg
from frames import LocalCamera as _LocalCamera
from frames import PushedFrame as PushedFrame
from frames import encode_jpeg as encode_jpeg
from occupancy import OBB_IMGSZ, assign_bays, describe_timings, describe_vehicles, merge_vehicles, overhead_imgsz
from occupancy import _depth_in_frame as _depth_in_frame
from occupancy import bay_overlaps as bay_overlaps
from occupancy import footprint as footprint
from plates import GateWatch, plate_region
from plates import choose_plate as choose_plate
from plates import crop_boxes as crop_boxes
from plates import enhance_low_light as enhance_low_light

ROOT = Path(__file__).resolve().parent.parent
MODELS = ROOT / "models"  # git-ignored; YOLO weights live here, never in backend/
VEHICLE_CLASSES = [2, 3, 5, 7]  # COCO: car, motorcycle, bus, truck
HEARTBEAT_EVERY = 2.0  # seconds; customers treat a camera as stale after 10 s
NO_FRAME_RESET = 5.0  # no fresh frame for this long -> forget the debounce evidence
PHONE_IDLE = 0.05  # seconds a worker rests when there is no new phone frame (a push wakes it earlier)

# What /health reports. Each worker thread updates its own entry.
STATUS: dict[str, dict] = {}
MODEL_INFO: dict[str, str] = {}


def log(role: str, message: str) -> None:
    """One terminal line, local time first: '10:42:07 [entrance] ...'."""
    print(f"{time.strftime('%H:%M:%S')} [{role}] {message}", flush=True)


def source_spec(role: str) -> str:
    """'mobile' or a camera index, from backend/.env: SLOTS_SOURCE, ENTRANCE_SOURCE, EXIT_SOURCE."""
    return (os.environ.get(f"{role.upper()}_SOURCE") or "mobile").strip().lower()


def _env_int(name: str, default: int) -> int:
    """A whole number >= 1 from backend/.env, or the default when it is missing or not a number."""
    try:
        return max(1, int(os.environ.get(name) or default))
    except ValueError:
        log("config", f"{name} is not a whole number, using {default}")
        return default


# ================================================================ frames ====
DIRECT = DirectFrames()  # frames pushed by the phone, shared by the API (main.py) and the workers


class FrameSource:
    """`read()` returns the newest NEW frame (BGR numpy array) or None. Never a backlog, never a repeat.

    'mobile': a frame pushed straight to this backend if there is one (see DirectFrames); otherwise the JPEG
              the phone overwrites in live-frames/<facility>/<role>.jpg. While the phone's heartbeat is fresh
              (<= 10 s) we ask Storage "anything newer than this ETag?" every LOOK_EVERY seconds: one small
              round trip that already carries the new picture when there is one. Downloading a picture that was
              just overwritten takes about 1 s, so the next look starts before the last one is back.
    '0', '1': a local webcam (0 = laptop camera, 1 = USB webcam).
    """

    HEARTBEAT_POLL = 1.0  # seconds between heartbeat lookups while no phone is live
    LOOK_EVERY = 0.3  # seconds from the start of one Storage look to the next
    MAX_LOOKS = 3  # ...and never more than this many at once
    QUIET = 3.0  # a live phone without a new frame for this long: look at its heartbeat again

    def __init__(self, role: str, spec: str, store=None):
        self.role, self.spec, self.store = role, spec, store
        self.is_mobile = spec == "mobile"
        self._last_hash = None
        self._last_seq = 0
        self._pushed = 0  # number of the last pushed frame we used
        self._live = False
        self._hb_due = 0.0  # time.monotonic() of the next heartbeat lookup
        self._was_live = False  # a sign of life since the start, or since the last went_offline() was handled
        self._beat: dict | None = None  # the heartbeat row last read; None when the lookup failed
        self._frame_at = 0.0  # time.monotonic() of the last local frame
        self._etag = None  # of the Storage frame we already have
        self._looks: list[Future] = []  # Storage requests under way, oldest first
        self._look_due = 0.0
        self.via = ""  # 'direct' or 'storage': how the last phone frame came
        self._phone_state = ""  # 'live' / 'waiting' / 'error': logged only when it changes
        self.last_frame_bytes = 0
        if self.is_mobile:
            if store is None:
                raise ValueError("mobile source needs a Supabase store")
            self.source_type = "phone"
            self.camera = None
            self.path = f"live-frames/{store.facility_id}/{role}.jpg"
            self._pool = ThreadPoolExecutor(self.MAX_LOOKS, thread_name_prefix=f"look-{role}")
        else:
            if not spec.isdigit():
                raise ValueError(f"{role.upper()}_SOURCE must be 'mobile' or a camera number, not {spec!r}")
            index = int(spec)
            self.source_type = "webcam" if index == 0 else "usb"
            self.camera = _LocalCamera.get(index)
            self.path = f"camera index {index}"

    def read(self):
        return self._read_mobile() if self.is_mobile else self._read_local()

    def _read_local(self):
        frame, seq = self.camera.latest()
        if frame is None or seq == self._last_seq:
            return None
        self._last_seq = seq
        self._was_live, self._frame_at = True, time.monotonic()
        return frame.copy()

    def _phone(self, state: str, detail: str) -> None:
        if state != self._phone_state:
            self._phone_state = state
            log(self.role, detail)

    def _read_mobile(self):
        pushed = DIRECT.newest(self.role)
        if pushed is not None:
            self._was_live, self._beat = True, None  # pushes prove life; an older heartbeat row does not count
            if pushed.number == self._pushed:
                return None
            self._pushed = pushed.number
            self._phone("direct", "phone live: frames pushed straight to this backend (no Storage hop)")
            return self._new_picture(pushed.jpeg, "direct")
        if not self._phone_is_live():
            self._looks.clear()
            return None
        look = self._newest_finished_look()
        if look is None:
            return None
        try:
            data, self._etag, age = look.result()
        except Exception as err:  # noqa: BLE001 - e.g. no frame uploaded yet
            self._phone("error", f"phone heartbeat is live but {self.path} cannot be downloaded: {err}")
            return None
        if data is None:
            return None  # no new upload since the frame we already have
        if age > rules.HEARTBEAT_MAX_AGE_SECONDS:
            # Why: the heartbeat proves that a phone is alive, not that THIS file is new. After a restart or a
            # spell of direct pushes the file can be minutes old, and old bays must never be shown as live.
            self._phone("old", f"ignoring {self.path}: it was uploaded {age:.0f} s ago")
            return None
        self._phone("live", f"phone live: reading {self.path}")
        self._hb_due = time.monotonic() + self.QUIET  # a new upload is the best proof of life
        return self._new_picture(data, "storage")

    def _newest_finished_look(self) -> Future | None:
        """Start the next Storage look when it is due; return the newest answer that has arrived.

        A look that started later saw the same or a newer picture, so once it is back every earlier one is
        dropped unread: a slow old answer can never replace a newer picture.
        """
        now = time.monotonic()
        if now >= self._look_due and len(self._looks) < self.MAX_LOOKS:
            self._look_due = now + self.LOOK_EVERY
            self._looks.append(self._pool.submit(self.store.fetch_live_frame, self.role, self._etag))
        for i in range(len(self._looks) - 1, -1, -1):
            if self._looks[i].done():
                look = self._looks[i]
                del self._looks[:i + 1]
                return look
        return None

    def _phone_is_live(self) -> bool:
        """The 10 s heartbeat rule, without a round trip for every frame."""
        now = time.monotonic()
        if now < self._hb_due:
            return self._live
        try:
            beat = self.store.camera_heartbeat(self.role)
        except Exception as err:  # noqa: BLE001 - network hiccup: treat as "not live"
            self._live, self._beat, self._hb_due = False, None, now + self.HEARTBEAT_POLL
            self._phone("error", f"cannot read camera_heartbeats: {err}")
            return False
        self._live, self._beat = rules.heartbeat_is_fresh(beat), beat
        self._was_live = self._was_live or self._live
        self._hb_due = now + (self.QUIET if self._live else self.HEARTBEAT_POLL)
        if not self._live:
            beat = beat or {}
            self._phone("waiting", f"waiting for phone: open the admin dashboard, pick this mode, press "
                                   f"Start streaming (heartbeat active={bool(beat.get('is_active'))}, "
                                   f"last seen {beat.get('last_seen_at') or 'never'})")
        return self._live

    def went_offline(self) -> dict | None:
        """The heartbeat row of a camera that WAS live and is now stopped or silent for over 10 s, else None.

        A failed lookup proves nothing, so it gives None. Keeps answering until offline_handled(), but for a
        phone only once per heartbeat lookup, so a failing database is not asked in a tight loop.
        """
        if not self._was_live:
            return None
        if self.is_mobile:
            if self._live:
                return None
            beat, self._beat = self._beat, None
            return beat
        if time.monotonic() - self._frame_at <= rules.HEARTBEAT_MAX_AGE_SECONDS:
            return None
        beat = self.store.camera_heartbeat(self.role)
        return None if rules.heartbeat_is_fresh(beat) else beat

    def offline_handled(self) -> None:
        self._was_live = False

    def _new_picture(self, data: bytes, via: str):
        digest = hashlib.md5(data).hexdigest()  # noqa: S324 - change detection, not security
        if digest == self._last_hash:
            # Why: counting ONE image twice would fake the debounce and the 3-read vote.
            return None
        self._last_hash, self.via, self.last_frame_bytes = digest, via, len(data)
        return decode_jpeg(data)

    def own_frame(self):
        """The newest picture this worker already has, for bay auto-detect. None: look in Storage instead."""
        if self.is_mobile:
            pushed = DIRECT.newest(self.role)
            return decode_jpeg(pushed.jpeg) if pushed else None
        frame = self.camera.latest()[0]
        return None if frame is None else frame.copy()

    def pause(self, stop: threading.Event, started: float, period: float) -> None:
        """Wait before the next read(): a webcam keeps to `period`; a phone frame should be picked up at once."""
        if not self.is_mobile:
            stop.wait(max(0.0, period - (time.time() - started)))
        elif not stop.is_set():
            DIRECT.wake[self.role].wait(PHONE_IDLE)
            DIRECT.wake[self.role].clear()

    def close(self) -> None:
        if self.camera is not None:
            self.camera.release()
        else:
            self._pool.shutdown(wait=False, cancel_futures=True)


# ================================================================== YOLO ====
_yolo = None
_yolo_lock = threading.Lock()  # one Ultralytics model is not safe to call from two threads at once


def load_yolo():
    """yolo26n.pt from models/ (the repo's weights); falls back to yolov8n.pt (downloaded into models/)."""
    global _yolo
    if _yolo is not None:
        return _yolo
    with _yolo_lock:
        if _yolo is None:
            from ultralytics import YOLO

            MODELS.mkdir(exist_ok=True)
            for name in ("yolo26n.pt", "yolov8n.pt"):
                try:
                    _yolo = YOLO(str(MODELS / name))
                    MODEL_INFO["detector"] = name
                    break
                except Exception as err:  # noqa: BLE001 - try the backup model
                    log("vision", f"could not load {name}: {err}")
            if _yolo is None:
                raise RuntimeError("no YOLO model could be loaded")
            _warm_up(lambda img: _yolo.predict(img, imgsz=640, device="cpu", verbose=False))
        return _yolo


_slot_yolo = None


def load_slot_yolo():
    """The street-level model for the SLOT camera only: yolo26n.pt unless SLOT_WEIGHTS names another file.

    SLOT_WEIGHTS=slot_mall_exp.pt (in backend/.env) opts in to an experimental models/*.pt trained with
    scripts/train_slot_detector.py. Off by default; the gate cameras never use it. A wrong name stops the
    slots worker with a clear error instead of quietly running a different model.
    """
    global _slot_yolo
    name = Path((os.environ.get("SLOT_WEIGHTS") or "").strip()).name
    if not name:
        return load_yolo()
    with _yolo_lock:
        if _slot_yolo is None:
            if not (MODELS / name).is_file():
                raise RuntimeError(f"SLOT_WEIGHTS={name} was not found in {MODELS}")
            from ultralytics import YOLO

            model = YOLO(str(MODELS / name))
            _warm_up(lambda img: model.predict(img, imgsz=640, device="cpu", verbose=False))
            _slot_yolo = model
            MODEL_INFO["slot_detector"] = f"{name} (SLOT_WEIGHTS, experimental)"
        return _slot_yolo


def _warm_up(predict) -> None:
    """Run a model once on a blank picture while loading.

    Why: the first real call is several seconds slower; on a phone stream that delay pushed
    the first read out of the 3-read voting window.
    """
    import numpy as np

    predict(np.full((320, 320, 3), 255, np.uint8))


def detect_vehicles(frame, conf: float = 0.25) -> list[list[float]]:
    """Pixel boxes [x1, y1, x2, y2] of every car / motorcycle / bus / truck (COCO model)."""
    return [v["box"] for v in detect_coco_vehicles(frame, conf)]


def detect_coco_vehicles(frame, conf: float = 0.25, model=None) -> list[dict]:
    """COCO yolo26n: good for angled CCTV / gate cameras (side and front views of cars)."""
    model = model or load_yolo()
    with _yolo_lock:
        result = model.predict(frame, classes=VEHICLE_CLASSES, conf=conf, imgsz=640, device="cpu", verbose=False)[0]
    out = []
    for (x1, y1, x2, y2), score, cls in zip(result.boxes.xyxy.cpu().numpy().tolist(),
                                            result.boxes.conf.cpu().numpy().tolist(),
                                            result.boxes.cls.cpu().numpy().tolist()):
        out.append({"model": "coco", "label": model.names[int(cls)], "conf": float(score),
                    "box": [x1, y1, x2, y2], "corners": [[x1, y1], [x2, y1], [x2, y2], [x1, y2]]})
    return out


# ============================================================ overhead (OBB) ====
OBB_WEIGHTS = "yolo26n-obb.pt"  # Ultralytics YOLO26n-OBB, trained on DOTAv1 aerial images
OBB_VEHICLES = ("small vehicle", "large vehicle")
_obb = None
_obb_lock = threading.Lock()


def load_obb():
    """models/yolo26n-obb.pt (downloaded into models/ on first use, git-ignored like every weight).

    Why a second model: COCO is trained on street-level photos and misses cars seen from straight
    above (a 90-degree slot camera returned no vehicles at all); DOTA is trained on aerial views.
    """
    global _obb
    if _obb is not None:
        return _obb
    with _obb_lock:
        if _obb is None:
            from ultralytics import YOLO

            MODELS.mkdir(exist_ok=True)
            model = YOLO(str(MODELS / OBB_WEIGHTS))
            if model.task != "obb":
                raise RuntimeError(f"{OBB_WEIGHTS} is not an oriented-box model")
            _warm_up(lambda img: model.predict(img, imgsz=OBB_IMGSZ, device="cpu", verbose=False))
            _obb = model
            MODEL_INFO["overhead"] = f"{OBB_WEIGHTS} (DOTAv1)"
        return _obb


def detect_overhead_vehicles(frame, conf: float = 0.25, imgsz: int = OBB_IMGSZ) -> list[dict]:
    """DOTA 'small vehicle' / 'large vehicle' as rotated boxes: the car's real footprint from above."""
    model = load_obb()
    wanted = [i for i, name in model.names.items() if name in OBB_VEHICLES]
    with _obb_lock:
        result = model.predict(frame, classes=wanted, conf=conf, imgsz=imgsz, device="cpu", verbose=False)[0]
    obb = result.obb
    if obb is None or len(obb) == 0:
        return []
    out = []
    for corners, score, cls in zip(obb.xyxyxyxy.cpu().numpy().tolist(), obb.conf.cpu().numpy().tolist(),
                                   obb.cls.cpu().numpy().tolist()):
        xs, ys = [p[0] for p in corners], [p[1] for p in corners]
        out.append({"model": "obb", "label": model.names[int(cls)], "conf": float(score),
                    "box": [min(xs), min(ys), max(xs), max(ys)], "corners": corners})
    return out


_obb_unavailable = False  # set once if the overhead weights cannot be loaded (e.g. offline first start)


def overhead_available() -> bool:
    """Load the overhead model once; on failure carry on with COCO only (logged, shown on /health)."""
    global _obb_unavailable
    if _obb is not None:
        return True
    if _obb_unavailable:
        return False
    try:
        load_obb()
        return True
    except Exception as err:  # noqa: BLE001 - COCO alone still works for angled cameras
        _obb_unavailable = True
        MODEL_INFO["overhead"] = f"unavailable: {err}"
        log("slots", f"overhead model {OBB_WEIGHTS} unavailable, using COCO only: {err}")
        return False


def detect_slot_vehicles(frame, polygons: dict[str, list] | None = None) -> tuple[list[dict], dict[str, float]]:
    """Both models on one frame. Returns (vehicles, CPU time in ms per model)."""
    height, width = frame.shape[:2]
    timings = {}
    model = load_slot_yolo()
    started = time.perf_counter()
    coco = detect_coco_vehicles(frame, model=model)
    timings["coco_ms"] = (time.perf_counter() - started) * 1000
    overhead = []
    if overhead_available():
        imgsz = overhead_imgsz(polygons or {}, width, height)
        started = time.perf_counter()
        overhead = detect_overhead_vehicles(frame, imgsz=imgsz)
        timings["obb_ms"] = (time.perf_counter() - started) * 1000
        timings["obb_imgsz"] = imgsz
    return merge_vehicles(coco, overhead), timings


# ================================================================= slots ====
class SlotDetector:
    """Per frame: which bay polygons hold a vehicle, smoothed by rules.SlotDebouncer.

    Vehicles come from BOTH models (COCO for angled cameras, DOTA-OBB for straight-down ones),
    and a bay counts as taken when a vehicle's footprint overlaps it (see assign_bays).
    """

    def __init__(self, polygons: dict[str, list]):
        self.polygons = polygons
        self.debouncer = rules.SlotDebouncer(_env_int("SLOT_OCCUPY_FRAMES", 2), _env_int("SLOT_VACATE_FRAMES", 3))
        self._lock = threading.Lock()  # polygons can be replaced by the housekeeping thread
        self.last_vehicles: list[dict] = []
        self.last_timings: dict[str, float] = {}

    def set_polygons(self, polygons: dict[str, list]) -> None:
        with self._lock:
            if polygons != self.polygons:
                self.polygons = polygons
                self.debouncer.reset()  # new layout: old evidence is meaningless

    def raw_occupancy(self, frame, vehicles: list[dict] | None = None) -> dict[str, bool]:
        if vehicles is None:
            vehicles, self.last_timings = detect_slot_vehicles(frame, self.polygons)
        self.last_vehicles = vehicles
        height, width = frame.shape[:2]
        return assign_bays(vehicles, self.polygons, width, height)

    def update(self, frame, now: float) -> tuple[dict[str, bool], dict[str, str]]:
        """(what this one frame shows, the steady state) per bay, both judged on one and the same layout."""
        with self._lock:
            seen = self.raw_occupancy(frame)
            return seen, self.debouncer.update(seen, now)


# ======================================================= slot auto-detect ====
DETECT_FAIL_REASON = "Could not detect clear bay lines — use manual grid or drag corners"


def _fail() -> dict:
    return {"ok": False, "reason": DETECT_FAIL_REASON}


def detect_slot_polygons(frame_bgr) -> dict:
    """Find the 10 bays (A1-A5 left, B1-B5 right, 1 at the far end) from painted lines, from any camera angle.

    A straight-down view takes the fast path in overhead_finder.py; everything else (garage, oblique pole camera,
    rotated or tilted view) goes through the perspective search in bay_finder.py.

    Returns {"ok": True, "polygons": {"A1": [[x, y] x4], ...}} with corners TL, TR, BR, BL in 0..1
    frame coordinates (the same shape as the admin "Auto-Place 2x5 Grid"), or
    {"ok": False, "reason": ...}. Why so strict: a wrong polygon silently marks the wrong bay as
    taken, so anything short of a clean 2 x 5 layout is refused and the operator places it by hand.
    """
    shape = getattr(frame_bgr, "shape", ())
    if len(shape) != 3 or shape[2] != 3 or min(shape[:2]) < 64:
        return _fail()
    import bay_finder
    import overhead_finder

    upright = overhead_finder.find_bays(frame_bgr)
    if upright and overhead_finder.follows_paint(frame_bgr, upright):
        return {"ok": True, "polygons": upright}
    bays = bay_finder.find_bays(frame_bgr, _vehicle_outlines)
    if bays is None:
        return _fail()  # also when the fast path had an answer: it did not follow the paint
    return {"ok": True, "polygons": {k: [[round(float(v), 4) for v in corner] for corner in bay]
                                     for k, bay in bays.items()}}


def _vehicle_outlines(frame) -> list[list[list[float]]]:
    """Corner polygons of parked vehicles, so that their shiny edges are not read as paint. Never fails."""
    if _yolo is None and not (MODELS / "yolo26n.pt").is_file():
        return []  # do not start a download just for this
    try:
        return [v["corners"] for v in detect_slot_vehicles(frame)[0]]
    except Exception as err:  # noqa: BLE001 - the bays of an empty lot can be found without the models
        log("slots", f"AUTO-DETECT continues without vehicle detection: {err}")
        return []


DETECT_POLL = 1.0  # seconds between checks for the admin's detect_slots_request.json


def handle_detect_request(store, detector: SlotDetector, own_frame, state: dict) -> dict | None:
    """Run one pending admin "Auto-Detect Slots" request, if there is one. Returns the result or None.

    The request file is deleted BEFORE detecting, so a crash can never re-run it every second, and
    its hash is remembered, so a delete that failed does not re-run it either. Polygons are saved
    only when detection is clean; on failure nothing changes and the admin keeps the manual tools.
    `own_frame()` gives the worker's own newest webcam or pushed frame (None: use the one in Storage): the
    bays must be found in the SAME camera that later decides occupancy.
    """
    raw = store.detect_request()
    if raw is None:
        return None
    digest = hashlib.md5(raw).hexdigest()  # noqa: S324 - change detection, not security
    if digest == state.get("last_request"):
        return None
    state["last_request"] = digest
    try:
        store.clear_detect_request()
    except Exception as err:  # noqa: BLE001 - the operator is waiting: answer now, the file only stays behind
        log("slots", f"AUTO-DETECT could not delete the request file: {err}")
    try:
        request = json.loads(raw)
    except ValueError:
        request = None
    if not isinstance(request, dict):
        log("slots", f"AUTO-DETECT ignored a malformed {store.facility_id}/detect_slots_request.json")
        return {"ok": False, "reason": "malformed detect_slots_request.json"}

    frame = own_frame()
    if frame is not None:
        label = "local camera"
    else:
        label = f"live-frames/{store.facility_id}/slots.jpg"
        try:
            frame = decode_jpeg(store.download_live_frame("slots"))
        except Exception as err:  # noqa: BLE001 - no frame uploaded yet
            log("slots", f"AUTO-DETECT failed: cannot download {label}: {err}")
            return {"ok": False, "reason": f"cannot download {label}", "frame": label}
    log("slots", f"AUTO-DETECT requested at {request.get('requested_at', '?')}: analysing {label}")
    result = {**detect_slot_polygons(frame), "frame": label}
    if result["ok"]:
        store.set_slot_polygons(result["polygons"])
        detector.set_polygons(result["polygons"])
        bays = " ".join(f"{k}({v[0][0]:.2f},{v[0][1]:.2f})" for k, v in sorted(result["polygons"].items()))
        log("slots", f"AUTO-DETECT ok: saved {len(result['polygons'])} bay polygons to slots.polygon | {bays}")
    else:
        log("slots", f"AUTO-DETECT failed: {result['reason']} (polygons unchanged)")
    return result


# ================================================================= plates ====
def load_ocr():
    """PaddleOCR (see plates.py), named on /health from the moment it is loaded."""
    ocr = plates.load_ocr()
    MODEL_INFO["ocr"] = plates.OCR_NAME
    return ocr


class PlateReader:
    """One frame -> (plate_raw, confidence, crop_jpeg) or None."""

    def __init__(self):
        self.saw_vehicle = False

    def read(self, frame, need_vehicle: bool = False):
        """`need_vehicle`: stop after the fast vehicle check when no vehicle is in the picture."""
        boxes = detect_vehicles(frame)
        self.saw_vehicle = bool(boxes)
        if need_vehicle and not boxes:
            return None
        region, _ = plate_region(frame, boxes)
        found = self._read_region(region)
        if found is None and region.size < 0.6 * frame.size:
            # Somebody holds a plate up while another car stands behind them. Only a VALID plate counts here:
            # signs elsewhere in the picture must not start a vote.
            whole = self._read_region(frame)
            if whole and rules.is_valid_plate(rules.normalize_plate(whole[0])):
                return whole
        return found

    def _read_region(self, region):
        load_ocr()
        return plates.read_region(region)


# =============================================================== workers ====
def _status(role: str, **fields) -> None:
    STATUS.setdefault(role, {}).update(fields)


_last_error: dict[str, tuple[str, float]] = {}


def _report_error(role: str, err: Exception | str) -> None:
    """Show a loop error on /health AND in the terminal (the same message at most every 10 s)."""
    text = str(err)
    _status(role, error=text)
    last = _last_error.get(role)
    if last is None or last[0] != text or time.time() - last[1] >= 10:
        _last_error[role] = (text, time.time())
        log(role, f"ERROR {text}")


def _frame_label(frame, source: FrameSource) -> str:
    height, width = frame.shape[:2]
    size = f" {source.last_frame_bytes // 1024} KB" if source.is_mobile else ""
    return f"frame {width}x{height}{size}"


def _start_failed(role: str, store, source: FrameSource | None, err: Exception) -> None:
    """A worker could not start: report it on /health instead of dying silently, and release the camera."""
    _status(role, state="error", error=str(err))
    log(role, f"FAILED to start: {err}")
    _shutdown_source(store, role, source)


class Heartbeats:
    """A LOCAL camera's heartbeat, written in the background so that it never delays the next frame."""

    def __init__(self, store, source: FrameSource):
        self.store, self.source = store, source
        self._pool = ThreadPoolExecutor(1, thread_name_prefix=f"beat-{source.role}")
        self._running, self._due = None, 0.0

    def frame_seen(self) -> None:
        if self.source.is_mobile or time.monotonic() < self._due or (self._running and not self._running.done()):
            return
        self._due = time.monotonic() + HEARTBEAT_EVERY
        self._running = self._pool.submit(self._write)

    def _write(self) -> None:
        try:
            self.store.heartbeat(self.source.role, self.source.source_type, True)
        except Exception as err:  # noqa: BLE001 - the next one is 2 s away
            _report_error(self.source.role, f"heartbeat not saved: {err}")

    def close(self) -> None:
        self._pool.shutdown(wait=True)  # or a late "alive" could overwrite the final "off"


def run_slots(store, stop: threading.Event, period: float = 0.35) -> None:
    """Slot worker: frame -> YOLO -> polygons -> debounce -> write only changed bays.

    Startup failures (camera will not open, model will not load) end the worker. Errors inside
    the loop (a Supabase timeout, a bad frame) are shown on /health and the loop carries on.
    """
    spec = source_spec("slots")
    _status("slots", source=spec, state="starting", frames=0, last_frame_at=None, error=None)
    source = None
    try:
        source = FrameSource("slots", spec, store)
        log("slots", f"loading YOLO + overhead YOLO-OBB ... (source: {spec}, {source.path})")
        load_slot_yolo()
        overhead_available()  # loads and warms up yolo26n-obb.pt; COCO-only if it cannot
        detector = SlotDetector(store.slot_polygons())
    except Exception as err:
        _start_failed("slots", store, source, err)
        raise
    written: dict[str, str] = {}  # what Supabase holds now, so only changes are written
    clock = {"frame": time.time()}
    beats = Heartbeats(store, source)
    _drop_stale_detect_request(store)
    _status("slots", state="running")
    street_model = MODEL_INFO.get("slot_detector") or MODEL_INFO.get("detector")
    log("slots", f"ready: {len(detector.polygons)} bay polygons, {street_model} + {MODEL_INFO.get('overhead')}")
    chores = threading.Thread(target=_slot_chores, args=(store, source, detector, written, stop), name="slots-chores")
    chores.start()
    while not stop.is_set():
        started = time.time()
        try:
            _slots_step(store, source, detector, beats, written, clock, started)
        except Exception as err:  # noqa: BLE001 - e.g. network blip: retry on the next frame
            _report_error("slots", err)
        source.pause(stop, started, period)
    chores.join(timeout=NETWORK_GRACE)
    beats.close()
    _shutdown_source(store, "slots", source)


POLYGON_POLL = 10.0  # seconds between looks for polygons re-saved in the admin editor
UNKNOWN_POLL = 3.0  # seconds between looks for bays that were reset to 'unknown' behind our back
NETWORK_GRACE = 8.0  # seconds a last request may still take when the backend stops


def _slot_chores(store, source: FrameSource, detector: SlotDetector, written: dict, stop: threading.Event) -> None:
    """Slow, rare lookups on their own thread. In the frame loop they cost every second frame ~0.3 s."""
    state: dict = {}
    polygons_due = time.monotonic() + POLYGON_POLL
    unknown_due, unknown = 0.0, set()
    while not stop.wait(DETECT_POLL):
        try:
            handle_detect_request(store, detector, source.own_frame, state)
            if time.monotonic() >= polygons_due:
                polygons_due = time.monotonic() + POLYGON_POLL
                detector.set_polygons(store.slot_polygons())
            if time.monotonic() >= unknown_due:
                unknown_due = time.monotonic() + UNKNOWN_POLL
                unknown = _rewrite_unknown(store, written, unknown)
        except Exception as err:  # noqa: BLE001 - network blip: next round
            _report_error("slots", err)


def _rewrite_unknown(store, written: dict, before: set[str]) -> set[str]:
    """Stop and Start within a few seconds: the dashboard reset the bays, but we never saw the camera go.

    Forgetting what we wrote makes the next frame write those bays again. Only bays that were 'unknown' in two
    looks in a row: right after a Stop one last frame may still be on its way and must not undo the reset.
    """
    unknown = store.unknown_slots() if written else set()
    for bay in unknown & before:
        written.pop(bay, None)
    return unknown


def _drop_stale_detect_request(store) -> None:
    """A request left over from before this start (backend was off) is deleted, not run.

    Why: hours later it would silently overwrite polygons the operator has tuned by hand since.
    """
    try:
        if store.detect_request() is not None:
            store.clear_detect_request()
            log("slots", "AUTO-DETECT dropped a request left from before this start (press the button again)")
    except Exception as err:  # noqa: BLE001 - not worth stopping the worker for
        log("slots", f"could not check for an old auto-detect request: {err}")


def _slots_step(store, source: FrameSource, detector: SlotDetector, beats: Heartbeats, written: dict, clock: dict,
                now: float) -> None:
    frame = source.read()
    if frame is None:
        if now - clock["frame"] > NO_FRAME_RESET:
            detector.debouncer.reset()  # camera quiet: old evidence may be stale
            written.clear()
        beat = source.went_offline()
        if beat is not None:
            _slot_camera_gone(store, source, detector, beat, written)
        return
    clock["frame"] = now
    beats.frame_seen()
    seen, committed = detector.update(frame, now)
    vehicles, timings = detector.last_vehicles, detector.last_timings
    STATUS["slots"]["frames"] += 1
    _status("slots", last_frame_at=rules.to_utc_iso(rules.utc_now()), bays=committed, via=source.via)
    changes = {k: state for k, state in committed.items() if state != "unknown" and written.get(k) != state}
    if changes:
        store.set_slot_statuses(changes)
        written.update(changes)  # only after a successful write, so a failed one is retried
    changed = [f"{k}->{state}" for k, state in changes.items()]
    if source.is_mobile or changed:  # a phone sends ~1 frame/s; a webcam logs only changes
        inside = " ".join(sorted(b for b, yes in seen.items() if yes)) or "none"
        log("slots", f"{_frame_label(frame, source)} | {len(vehicles)} vehicles ({describe_vehicles(vehicles)})"
                     f" | in bays: {inside} | {describe_timings(timings)} | saved: {' '.join(changed) or 'no change'}")
    _status("slots", error=None)


def _slot_camera_gone(store, source: FrameSource, detector: SlotDetector, beat: dict, written: dict) -> None:
    """Live -> offline: the stored bays are old news, so set them to 'unknown', once (retried if it fails)."""
    detector.debouncer.reset()
    written.clear()
    bays = store.reset_slots(beat)
    source.offline_handled()
    why = "silent for over 10 s" if beat.get("is_active") else "stopped"
    log("slots", f"camera {why}: {' '.join(bays) or 'no bay'} -> unknown")


def run_gate(role: str, store, stop: threading.Event, period: float = 0.25) -> None:
    """Entrance / exit worker: frame -> plate read -> 3-read vote (15 s cooldown) -> session or review."""
    spec = source_spec(role)
    _status(role, source=spec, state="starting", frames=0, events=0, last_frame_at=None, last_event=None, error=None)
    source = None
    try:
        source = FrameSource(role, spec, store)
        log(role, f"loading YOLO + PaddleOCR ... (source: {spec}, {source.path})")
        load_yolo()
        load_ocr()
    except Exception as err:
        _start_failed(role, store, source, err)
        raise
    reader, watch, voter = PlateReader(), GateWatch(), rules.PlateVoter(agree=_env_int("PLATE_AGREE", 3))
    beats = Heartbeats(store, source)
    handle = store.process_entry if role == "entrance" else store.process_exit
    crops: dict[str, bytes] = {}  # newest crop per normalized plate, for the review picture
    _status(role, state="running")
    log(role, f"ready: {MODEL_INFO.get('detector')} + {MODEL_INFO.get('ocr')}")
    while not stop.is_set():
        started = time.time()
        try:
            frame = source.read()
            if frame is not None:
                beats.frame_seen()
                STATUS[role]["frames"] += 1
                _status(role, last_frame_at=rules.to_utc_iso(rules.utc_now()), via=source.via)
                looked, found = watch.read(reader, frame, voter.pending(started), started)
                # Not looked at: same picture as before and no vote in progress, so nothing new to learn.
                vote = _count_read(role, _frame_label(frame, source), found, voter, crops, started) if looked else None
                if vote:
                    _deliver(role, handle, vote, crops.get(rules.normalize_plate(vote.plate_raw)), stop)
                else:
                    _status(role, error=None)  # this frame went well: an old network error is over
        except Exception as err:  # noqa: BLE001 - e.g. network blip: keep watching
            _report_error(role, err)
        source.pause(stop, started, period)
    beats.close()
    _shutdown_source(store, role, source)


def _count_read(role: str, label: str, found: tuple | None, voter: rules.PlateVoter, crops: dict[str, bytes],
                now: float) -> rules.PlateVote | None:
    """Add what PlateReader found in one frame to the vote, and log it."""
    if not found:
        voter.update(None, 0.0, now)
        if source_spec(role) == "mobile":  # a webcam logs only frames with text, to keep it readable
            log(role, f"{label} | OCR: no plate text")
        return None
    text, conf, crop = found
    key = rules.normalize_plate(text)
    crops.pop(key, None)  # so that the newest crop is also the last one to be dropped
    crops[key] = crop
    while len(crops) > 20:
        crops.pop(next(iter(crops)))
    vote = voter.update(text, conf, now)
    check = rules.check_plate(text, conf)
    verdict = "valid" if check.valid else (
        "low confidence" if rules.is_valid_plate(check.plate_normalized) else "invalid format")
    log(role, f"{label} | OCR {text!r} {conf:.2f} -> {check.plate_normalized} ({verdict}) | vote {voter.last_status}")
    return vote


def _deliver(role: str, handle, vote: rules.PlateVote, crop: bytes | None, stop: threading.Event) -> None:
    """Hand a confirmed read to the session logic, retrying a few times on network errors.

    The event time is fixed once, so every retry has the same event_uuid: a retry after a
    half-finished attempt can never open a second session.
    """
    occurred_at = rules.utc_now()
    for attempt in range(4):
        try:
            result = handle(vote.plate_raw, vote.confidence, crop, occurred_at=occurred_at)
        except Exception as err:  # noqa: BLE001
            _report_error(role, f"event not saved yet (attempt {attempt + 1}/4): {err}")
            if stop.wait(2.0 * (attempt + 1)):
                break
            continue
        STATUS[role]["events"] += 1
        _status(role, last_event=result, error=None)
        reason = f" | reason {result['reason']}" if result.get("reason") else ""
        log(role, f"EVENT {result['action']} | plate {result.get('plate')}{reason} | event {result['event_uuid'][:8]}")
        return
    log(role, f"LOST {vote.plate_raw!r} at {rules.to_utc_iso(occurred_at)}: Supabase unreachable after 4 tries")


def _shutdown_source(store, role: str, source: FrameSource | None) -> None:
    """Release the camera and, for a local one, tell customers it is offline right away."""
    if source is not None:
        source.close()
    if source is not None and not source.is_mobile:
        with contextlib.suppress(Exception):  # shutting down anyway
            store.heartbeat(role, source.source_type, False)
    if STATUS.get(role, {}).get("state") != "error":
        _status(role, state="stopped")
