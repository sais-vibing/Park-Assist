"""Cameras and AI: where frames come from, which bays are taken, which plate is at the gate.

    FrameSource   'mobile' (phone frames in Supabase live-frames) or a local OpenCV index (0, 1, ...)
    SlotDetector  Ultralytics YOLO vehicles + cv2.pointPolygonTest against each bay polygon
    PlateReader   OpenCV CLAHE + vehicle crop, then PaddleOCR (CPU, no angle/unwarp models)
    run_slots / run_gate   the worker loops started by run.py (one thread each)

Heavy libraries (cv2, ultralytics, paddleocr) are imported inside functions so that
`rules.py` and the tests never need them.
"""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import os
import threading
import time
from pathlib import Path
from typing import ClassVar

import rules

ROOT = Path(__file__).resolve().parent.parent
MODELS = ROOT / "models"  # git-ignored; YOLO weights live here, never in backend/
VEHICLE_CLASSES = [2, 3, 5, 7]  # COCO: car, motorcycle, bus, truck
HEARTBEAT_EVERY = 2.0  # seconds; customers treat a camera as stale after 10 s
NO_FRAME_RESET = 5.0  # no fresh frame for this long -> forget the debounce evidence

# What /health reports. Each worker thread updates its own entry.
STATUS: dict[str, dict] = {}
MODEL_INFO: dict[str, str] = {}


def log(role: str, message: str) -> None:
    """One terminal line, local time first: '10:42:07 [entrance] ...'."""
    print(f"{time.strftime('%H:%M:%S')} [{role}] {message}", flush=True)


def source_spec(role: str) -> str:
    """'mobile' or a camera index, from backend/.env: SLOTS_SOURCE, ENTRANCE_SOURCE, EXIT_SOURCE."""
    return (os.environ.get(f"{role.upper()}_SOURCE") or "mobile").strip().lower()


def decode_jpeg(data: bytes):
    import cv2
    import numpy as np

    return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)


def encode_jpeg(image, quality: int = 85) -> bytes | None:
    import cv2

    if image is None or not image.size:
        return None
    ok, buf = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])
    return buf.tobytes() if ok else None


# ================================================================ frames ====
class _LocalCamera:
    """One OpenCV device read on its own thread, keeping only the newest frame.

    Shared by every role that uses the same index, because Windows lets only one
    VideoCapture open a webcam at a time.
    """

    _open: ClassVar[dict[int, _LocalCamera]] = {}
    _guard = threading.Lock()

    @classmethod
    def get(cls, index: int) -> _LocalCamera:
        with cls._guard:
            cam = cls._open.get(index)
            if cam is None:
                cam = cls._open[index] = _LocalCamera(index)
            cam.users += 1
            return cam

    def __init__(self, index: int):
        import cv2

        self.index, self.users = index, 0
        # CAP_DSHOW opens Windows webcams in about a second instead of ten.
        self.cap = cv2.VideoCapture(index, cv2.CAP_DSHOW if os.name == "nt" else cv2.CAP_ANY)
        if not self.cap.isOpened():
            raise RuntimeError(f"cannot open camera index {index}")
        self.frame, self.seq = None, 0
        self._lock, self._stop = threading.Lock(), threading.Event()
        threading.Thread(target=self._loop, name=f"camera-{index}", daemon=True).start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            ok, frame = self.cap.read()
            if not ok:
                time.sleep(0.1)
                continue
            with self._lock:
                self.frame, self.seq = frame, self.seq + 1

    def latest(self):
        with self._lock:
            return self.frame, self.seq

    def release(self) -> None:
        with _LocalCamera._guard:
            self.users -= 1
            if self.users > 0:
                return
            _LocalCamera._open.pop(self.index, None)
        self._stop.set()
        time.sleep(0.2)
        self.cap.release()


class FrameSource:
    """`read()` returns the newest NEW frame (BGR numpy array) or None. Never a backlog, never a repeat.

    'mobile': the phone uploads live-frames/<facility>/<role>.jpg about once a second, then writes
              its camera_heartbeats row. We poll that small row and download the JPEG only when
              last_seen_at has moved on (a new upload) and is fresh (<= 10 s).
    '0', '1': a local webcam (0 = laptop camera, 1 = USB webcam).
    """

    HEARTBEAT_POLL = 0.3  # seconds between heartbeat lookups in mobile mode

    def __init__(self, role: str, spec: str, store=None):
        self.role, self.spec, self.store = role, spec, store
        self.is_mobile = spec == "mobile"
        self._last_hash = None
        self._last_seq = 0
        self._hb, self._hb_checked = None, 0.0
        self._last_beat_used = None  # last_seen_at of the upload we already downloaded
        self._phone_state = ""  # 'live' / 'waiting' / 'error': logged only when it changes
        self.last_frame_bytes = 0
        if self.is_mobile:
            if store is None:
                raise ValueError("mobile source needs a Supabase store")
            self.source_type = "phone"
            self.camera = None
            self.path = f"live-frames/{store.facility_id}/{role}.jpg"
        else:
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
        return frame.copy()

    def _phone(self, state: str, detail: str) -> None:
        if state != self._phone_state:
            self._phone_state = state
            log(self.role, detail)

    def _read_mobile(self):
        now = time.time()
        if now - self._hb_checked < self.HEARTBEAT_POLL:
            return None
        self._hb_checked = now
        try:
            self._hb = self.store.camera_heartbeat(self.role)
        except Exception as err:  # noqa: BLE001 - network hiccup: treat as "not live"
            self._phone("error", f"cannot read camera_heartbeats: {err}")
            return None
        if not rules.heartbeat_is_fresh(self._hb):
            seen = (self._hb or {}).get("last_seen_at") or "never"
            self._phone("waiting", f"waiting for phone: open the admin dashboard, pick this mode, press "
                                   f"Start streaming (heartbeat active={bool((self._hb or {}).get('is_active'))}, "
                                   f"last seen {seen})")
            return None
        beat = self._hb.get("last_seen_at")
        if beat == self._last_beat_used:
            return None  # no new upload since the frame we already have
        try:
            data = self.store.download_live_frame(self.role)
        except Exception as err:  # noqa: BLE001 - e.g. no frame uploaded yet
            self._phone("error", f"phone heartbeat is live but {self.path} cannot be downloaded: {err}")
            return None
        self._last_beat_used = beat
        self._phone("live", f"phone live: reading {self.path}")
        digest = hashlib.md5(data).hexdigest()  # noqa: S324 - change detection, not security
        if digest == self._last_hash:
            # Why: counting ONE image twice would fake the 3-frame debounce and the 3-read vote.
            return None
        self._last_hash = digest
        self.last_frame_bytes = len(data)
        return decode_jpeg(data)

    def close(self) -> None:
        if self.camera is not None:
            self.camera.release()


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
OBB_IMGSZ = 320  # warm-up / fallback size; the real size comes from overhead_imgsz()
OBB_BAY_PX = 80  # DOTA vehicles are small: scale the frame so one bay is about this long for the model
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


def overhead_imgsz(polygons: dict[str, list], width: int, height: int) -> int:
    """Model input size that shows one bay about OBB_BAY_PX long.

    Why: DOTA aerial cars are only ~20-90 px. A close overhead camera makes a car ~350 px wide, and at
    640-1280 px input the model saw the cars as nothing (and the paint as 'harbor'). Measured on the
    test lot: 192-384 px input found all 3 cars at 0.65-0.85, 448+ found none. The bay size from the
    operator's polygons tells us how big a car is in this camera, so the size follows the camera.
    """
    import math

    sides = []
    for poly in polygons.values():
        pts = [(x * width, y * height) for x, y in poly]
        sides.append(max(math.dist(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts))))
    if not sides:
        return OBB_IMGSZ
    bay = sorted(sides)[len(sides) // 2]
    size = max(width, height) * OBB_BAY_PX / max(bay, 1.0)
    return int(min(1024, max(192, round(size / 32) * 32)))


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


def _iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def _inside(point, box) -> bool:
    return box[0] <= point[0] <= box[2] and box[1] <= point[1] <= box[3]


def merge_vehicles(coco: list[dict], overhead: list[dict]) -> list[dict]:
    """One entry per real vehicle from both models.

    A COCO box and an overhead box are the same car when they overlap (IoU >= 0.3) or the overhead
    box's centre lies inside the COCO box; the more confident one is kept. A COCO box that contains
    the centres of TWO OR MORE overhead cars is a merged blob (seen on straight-down views) and is dropped.
    """
    centres = [((v["box"][0] + v["box"][2]) / 2, (v["box"][1] + v["box"][3]) / 2) for v in overhead]
    kept = list(overhead)
    for car in coco:
        inside = [i for i, c in enumerate(centres) if _inside(c, car["box"])]
        if len(inside) >= 2:
            continue
        twins = [i for i, o in enumerate(overhead) if i in inside or _iou(car["box"], o["box"]) >= 0.3]
        if not twins:
            kept.append(car)
            continue
        best = max(twins, key=lambda i: overhead[i]["conf"])
        if car["conf"] > overhead[best]["conf"] and overhead[best] in kept:
            kept[kept.index(overhead[best])] = car
    return kept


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
# The ground band of an angled-camera COCO box, measured UP from the box bottom in bay depths (see footprint).
FOOT_FAR, FOOT_NEAR = 0.75, 0.20


def footprint(vehicle: dict, bay_depth: float | None = None) -> list[list[float]]:
    """The part of a vehicle that actually stands in its bay, as a convex polygon in pixels.

    Overhead (OBB) box: the rotated box IS the footprint. COCO box from an angled camera: a band near the
    bottom of the box. The roof and windscreen (top of the box) lie over the bay BEHIND the car, and the
    lowest edge can touch the bay IN FRONT.

    Why the band is measured in bay depths and not in box heights: the lower the camera, the flatter the bays
    look and the more of the box is car body standing up from the ground. On the angled lot a box is ~1.2 bays
    tall, in the mall garage 1.4-2.5 bays; a fixed 25-80 % band put the mall cars in 02 and 04 into 03 and 05.
    A box no taller than its bay gets exactly that 25-80 % band.
    """
    if vehicle["model"] == "obb":
        return vehicle["corners"]
    x1, y1, x2, y2 = vehicle["box"]
    depth = min(y2 - y1, bay_depth or y2 - y1)
    top, bottom = y2 - FOOT_FAR * depth, y2 - FOOT_NEAR * depth
    return [[x1, top], [x2, top], [x2, bottom], [x1, bottom]]


def _depth_in_frame(bay) -> float:
    """How tall a bay looks: the length of the vertical line through its middle (right for tilted rows too)."""
    middle = float(bay[:, 0].mean())
    ys = []
    for (xa, ya), (xb, yb) in zip(bay.tolist(), [*bay[1:].tolist(), bay[0].tolist()]):
        if xa != xb and min(xa, xb) <= middle <= max(xa, xb):
            ys.append(ya + (yb - ya) * (middle - xa) / (xb - xa))
    return max(ys) - min(ys) if ys else 0.0


def bay_overlaps(vehicle: dict, polygons: dict[str, list], width: int, height: int) -> dict[str, float]:
    """Fraction of the vehicle's footprint that falls inside each bay (0..1)."""
    import cv2
    import numpy as np

    bays = {k: np.array([[x * width, y * height] for x, y in poly], np.float32) for k, poly in polygons.items()}

    def shares(foot) -> dict[str, float]:
        foot = np.array(foot, np.float32)
        area = float(cv2.contourArea(foot))
        if area <= 0:
            return {}
        inside = {k: float(cv2.intersectConvexConvex(foot, bay)[0]) / area for k, bay in bays.items()}
        return {k: share for k, share in inside.items() if share > 0}

    if vehicle["model"] == "obb":
        return shares(footprint(vehicle))
    # The bay under the lower half of the box tells how deep a bay looks at that distance from the camera.
    x1, y1, x2, y2 = vehicle["box"]
    middle = (y1 + y2) / 2
    near = shares([[x1, middle], [x2, middle], [x2, y2], [x1, y2]])
    depth = _depth_in_frame(bays[max(near, key=near.get)]) if near else None
    return shares(footprint(vehicle, depth))


MIN_BAY_SHARE = 0.25  # a vehicle claims its best bay only with at least this share of its footprint
STRADDLE_SHARE = 0.4  # ...and a second bay too when it really stands half in it (bad parking)


def assign_bays(vehicles: list[dict], polygons: dict[str, list], width: int, height: int) -> dict[str, bool]:
    """Bay -> occupied, by footprint overlap (not a single point), one car normally = one bay."""
    seen = {slot_id: False for slot_id in polygons}
    for vehicle in vehicles:
        shares = bay_overlaps(vehicle, polygons, width, height)
        vehicle["bays"] = {k: round(v, 2) for k, v in sorted(shares.items(), key=lambda kv: -kv[1]) if v >= 0.05}
        if not shares:
            continue
        best = max(shares, key=shares.get)
        if shares[best] >= MIN_BAY_SHARE:
            seen[best] = True
        for slot_id, share in shares.items():
            if share >= STRADDLE_SHARE:
                seen[slot_id] = True
    return seen


def describe_vehicles(vehicles: list[dict]) -> str:
    """'obb 0.83 A2, coco 0.91 B3' for the terminal."""
    return ", ".join(f"{v['model']} {v['conf']:.2f} {next(iter(v.get('bays') or {}), '-')}" for v in vehicles) or "-"


def describe_timings(timings: dict) -> str:
    """'CPU coco 41 ms + obb 17 ms @320 = 58 ms'."""
    parts = [f"coco {timings.get('coco_ms', 0):.0f} ms"]
    if "obb_ms" in timings:
        parts.append(f"obb {timings['obb_ms']:.0f} ms @{timings.get('obb_imgsz')}")
    total = timings.get("coco_ms", 0) + timings.get("obb_ms", 0)
    return f"CPU {' + '.join(parts)} = {total:.0f} ms"


class SlotDetector:
    """Per frame: which bay polygons hold a vehicle, smoothed by rules.SlotDebouncer.

    Vehicles come from BOTH models (COCO for angled cameras, DOTA-OBB for straight-down ones),
    and a bay counts as taken when a vehicle's footprint overlaps it (see assign_bays).
    """

    def __init__(self, polygons: dict[str, list]):
        self.polygons = polygons
        self.debouncer = rules.SlotDebouncer()
        self.last_vehicles: list[dict] = []
        self.last_timings: dict[str, float] = {}

    def set_polygons(self, polygons: dict[str, list]) -> None:
        if polygons != self.polygons:
            self.polygons = polygons
            self.debouncer.reset()  # new layout: old evidence is meaningless

    def raw_occupancy(self, frame, vehicles: list[dict] | None = None) -> dict[str, bool]:
        if vehicles is None:
            vehicles, self.last_timings = detect_slot_vehicles(frame, self.polygons)
        self.last_vehicles = vehicles
        height, width = frame.shape[:2]
        return assign_bays(vehicles, self.polygons, width, height)

    def update(self, frame) -> dict[str, str]:
        return self.debouncer.update(self.raw_occupancy(frame))


# ======================================================= slot auto-detect ====
DETECT_FAIL_REASON = "Could not detect clear bay lines — use manual grid or drag corners"
BAYS_PER_ROW = 5
ROWS = ("A", "B")  # A = left column, B = right column; bay 1 at the top, 5 at the bottom


def _fail() -> dict:
    return {"ok": False, "reason": DETECT_FAIL_REASON}


def _paint_mask(gray):
    """Bright, thin painted lines: white top-hat (removes uneven lighting) + Otsu threshold."""
    import cv2

    h, w = gray.shape
    k = max(15, (min(h, w) // 25) | 1)  # wider than a painted line, narrower than a bay
    tophat = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, cv2.getStructuringElement(cv2.MORPH_RECT, (k, k)))
    if int(tophat.max()) < 40:  # nothing clearly brighter than its surroundings
        return None
    _, mask = cv2.threshold(tophat, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    return mask


def _line_segments(frame_bgr):
    """HoughLinesP on (paint mask AND Canny edges): returns (horizontal, vertical) segment lists."""
    import cv2
    import numpy as np

    h, w = frame_bgr.shape[:2]
    gray = cv2.GaussianBlur(cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY), (5, 5), 0)
    mask = _paint_mask(gray)
    if mask is None:
        return [], []
    edges = cv2.Canny(gray, 50, 150)
    # Why AND: Canny alone also fires on cars, shadows and kerbs; the mask alone on bright glare.
    # A painted line is both bright and edged, so keep edge pixels on (or next to) bright paint.
    lines_img = cv2.bitwise_and(cv2.dilate(edges, np.ones((5, 5), np.uint8)), mask)
    min_len = int(0.06 * min(h, w))
    # Small gap allowance: a divider must not be bridged across the asphalt to white kerb stripes.
    found = cv2.HoughLinesP(lines_img, 1, np.pi / 180, threshold=40, minLineLength=min_len,
                            maxLineGap=max(4, int(0.006 * max(h, w))))
    horizontal, vertical = [], []
    for x1, y1, x2, y2 in (found.reshape(-1, 4).tolist() if found is not None else []):
        angle = abs(np.degrees(np.arctan2(y2 - y1, x2 - x1))) % 180
        if angle <= 20 or angle >= 160:
            horizontal.append((min(x1, x2), y1 if x1 <= x2 else y2, max(x1, x2), y2 if x1 <= x2 else y1))
        elif 70 <= angle <= 110:
            vertical.append((x1, y1, x2, y2))
    return horizontal, vertical


def _split_columns(horizontal, width: int):
    """Split horizontal segments into the left (A) and right (B) bay columns at the widest x gap."""
    centers = sorted(((s[0] + s[2]) / 2, s) for s in horizontal)
    if len(centers) < 2 * (BAYS_PER_ROW + 1):
        return None
    gaps = [(centers[i + 1][0] - centers[i][0], i) for i in range(len(centers) - 1)]
    gap, i = max(gaps)
    if gap < 0.05 * width:  # no clear driving lane between two rows of bays
        return None
    return [s for _, s in centers[: i + 1]], [s for _, s in centers[i + 1:]]


def _column_levels(segments, height: int):
    """Group one column's horizontal segments into divider lines; return 6 fitted lines or None.

    Each line is (slope, intercept) of y = slope * x + intercept, so a slightly tilted camera works.
    """
    import itertools

    import numpy as np

    mid = float(np.median([(s[0] + s[2]) / 2 for s in segments]))
    tol = 0.012 * height  # the two edges of one painted line; small, so a car outline next to it stays apart

    def y_at_mid(s):
        x1, y1, x2, y2 = s
        return y1 if x2 == x1 else y1 + (y2 - y1) * (mid - x1) / (x2 - x1)

    clusters: list[list] = []
    for s in sorted(segments, key=y_at_mid):
        if clusters and abs(y_at_mid(s) - y_at_mid(clusters[-1][0])) <= tol:  # vs the seed: no chaining
            clusters[-1].append(s)
        else:
            clusters.append([s])

    def coverage(c, lo: float, hi: float) -> float:
        """Painted length inside [lo, hi]: worn paint breaks one divider into several segments."""
        covered, end = 0.0, lo
        for x1, _, x2, _ in sorted(c):
            x1, x2 = max(x1, end), min(x2, hi)
            if x2 > x1:
                covered, end = covered + x2 - x1, x2
        return covered

    # Column edges from whole dividers (each cluster's full extent), not single segments: worn paint
    # makes segments short, while trees and kerb stripes beside a row add short segments further out.
    extents = [(min(s[0] for s in c), max(s[2] for s in c)) for c in clusters]
    solid = [e for c, e in zip(clusters, extents) if e[1] > e[0] and coverage(c, *e) >= 0.6 * (e[1] - e[0])]
    if len(solid) < BAYS_PER_ROW + 1:
        return None
    long_span = float(np.percentile([e[1] - e[0] for e in solid], 75))
    full = [e for e in solid if e[1] - e[0] >= 0.7 * long_span]
    x_left = float(np.median([e[0] for e in full]))
    x_right = float(np.median([e[1] for e in full]))
    col_width = x_right - x_left
    if col_width <= 0:
        return None
    # A divider runs from one row edge to the other; a car outline stops short of at least one end.
    reach = 0.1 * col_width
    strong = [c for c, (start, end) in zip(clusters, extents)
              if coverage(c, x_left, x_right) >= 0.6 * col_width
              and start <= x_left + reach and end >= x_right - reach]
    if not BAYS_PER_ROW + 1 <= len(strong) <= 14:
        return None
    lines, starts, ends = [], [], []
    for c in strong:
        px = np.array([x for s in c for x in (s[0], s[2])], float)
        py = np.array([y for s in c for y in (s[1], s[3])], float)
        slope, intercept = np.polyfit(px, py, 1) if np.ptp(px) > 1 else (0.0, float(py.mean()))
        lines.append((float(slope), float(intercept)))
        starts.append(min(s[0] for s in c))
        ends.append(max(s[2] for s in c))
    order = sorted(range(len(lines)), key=lambda i: lines[i][0] * mid + lines[i][1])
    ys = [lines[i][0] * mid + lines[i][1] for i in order]
    # Pick the 6 lines that form the widest, most evenly spaced ladder (extra lines: a kerb, a car roof).
    best_key, best = None, None
    for combo in itertools.combinations(range(len(order)), BAYS_PER_ROW + 1):
        gaps = np.diff([ys[i] for i in combo])
        if gaps.min() < 0.04 * height:  # tiny "bays" are not a real layout
            continue
        cv = float(gaps.std() / gaps.mean())
        if cv > 0.2:  # uneven spacing is not a row of identical bays
            continue
        key = (round((ys[combo[-1]] - ys[combo[0]]) / (0.02 * height)), -cv)
        if best_key is None or key > best_key:
            best_key, best = key, [order[i] for i in combo]
    if best is None:
        return None
    # A painted row is a rectangle: its dividers start and end at the same x. On an angled camera the
    # dividers shift sideways row by row, and an axis-aligned answer would be wrong, so refuse it.
    if np.ptp([starts[i] for i in best]) > 0.15 * col_width or np.ptp([ends[i] for i in best]) > 0.15 * col_width:
        return None
    return [lines[i] for i in best], x_left, x_right


def _snap_x(x: float, vertical, tol: float, min_len: float) -> float:
    """Move a column edge onto a long painted vertical row boundary when one is right there.

    Only long, nearby segments count: trees and kerb stripes beside a row give many short ones.
    """
    xs = [(s[0] + s[2]) / 2 for s in vertical
          if abs(s[3] - s[1]) >= min_len and abs((s[0] + s[2]) / 2 - x) <= tol]
    return float(sorted(xs)[len(xs) // 2]) if len(xs) >= 2 else x


def _is_convex(poly) -> bool:
    import cv2
    import numpy as np

    pts = np.array(poly, np.float32)
    return bool(cv2.isContourConvex(pts)) and cv2.contourArea(pts) > 0


def detect_slot_polygons(frame_bgr) -> dict:
    """Find the 10 bays (A1-A5 left, B1-B5 right) from painted lines in a top-down slot-camera frame.

    Returns {"ok": True, "polygons": {"A1": [[x, y] x4], ...}} with corners TL, TR, BR, BL in 0..1
    frame coordinates (the same shape as the admin "Auto-Place 2x5 Grid"), or
    {"ok": False, "reason": ...}. Why so strict: a wrong polygon silently marks the wrong bay as
    taken, so anything short of a clean 2 x 5 layout is refused and the operator places it by hand.
    """
    if frame_bgr is None or getattr(frame_bgr, "ndim", 0) != 3 or min(frame_bgr.shape[:2]) < 64:
        return _fail()
    h, w = frame_bgr.shape[:2]
    horizontal, vertical = _line_segments(frame_bgr)
    columns = _split_columns(horizontal, w)
    if columns is None:
        return _fail()
    polygons: dict[str, list] = {}
    edges_x = []
    for row, segments in zip(ROWS, columns):
        found = _column_levels(segments, h)
        if found is None:
            return _fail()
        lines, x_left, x_right = found
        x_left = _snap_x(x_left, vertical, 0.01 * w, 0.1 * h)
        x_right = _snap_x(x_right, vertical, 0.01 * w, 0.1 * h)
        if x_right - x_left < 0.1 * w:
            return _fail()
        edges_x.append((x_left, x_right))
        for pos in range(BAYS_PER_ROW):
            (m_top, b_top), (m_bot, b_bot) = lines[pos], lines[pos + 1]
            corners = [(x_left, m_top * x_left + b_top), (x_right, m_top * x_right + b_top),
                       (x_right, m_bot * x_right + b_bot), (x_left, m_bot * x_left + b_bot)]
            poly = [[round(min(1.0, max(0.0, x / w)), 4), round(min(1.0, max(0.0, y / h)), 4)] for x, y in corners]
            if not _is_convex(poly):
                return _fail()
            polygons[f"{row}{pos + 1}"] = poly
    if edges_x[0][1] >= edges_x[1][0]:  # row A must sit entirely left of row B
        return _fail()
    return {"ok": True, "polygons": polygons}


DETECT_POLL = 1.0  # seconds between checks for the admin's detect_slots_request.json


def handle_detect_request(store, detector: SlotDetector, local_frame, state: dict) -> dict | None:
    """Run one pending admin "Auto-Detect Slots" request, if there is one. Returns the result or None.

    The request file is deleted BEFORE detecting, so a crash can never re-run it every second, and
    its hash is remembered, so a delete that failed does not re-run it either. Polygons are saved
    only when detection is clean; on failure nothing changes and the admin keeps the manual tools.
    `local_frame` is the worker's own newest webcam frame (None for the phone): the bays must be
    found in the SAME camera that later decides occupancy.
    """
    import json

    raw = store.detect_request()
    if raw is None:
        return None
    digest = hashlib.md5(raw).hexdigest()  # noqa: S324 - change detection, not security
    if digest == state.get("last_request"):
        return None
    state["last_request"] = digest
    store.clear_detect_request()
    try:
        request = json.loads(raw)
    except ValueError:
        request = None
    if not isinstance(request, dict):
        log("slots", f"AUTO-DETECT ignored a malformed {store.facility_id}/detect_slots_request.json")
        return {"ok": False, "reason": "malformed detect_slots_request.json"}

    if local_frame is not None:
        frame, label = local_frame, "local camera"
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
_ocr = None
_ocr_lock = threading.Lock()


def load_ocr():
    """PaddleOCR 3.x on CPU with the small mobile models.

    Document orientation, unwarping and text-line angle models are OFF: a plate in a gate
    camera is already upright, and skipping them keeps CPU latency low.
    """
    global _ocr
    if _ocr is not None:
        return _ocr
    with _ocr_lock:
        if _ocr is None:
            os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")
            _accept_headless_opencv()
            from paddleocr import PaddleOCR

            _ocr = PaddleOCR(
                text_detection_model_name="PP-OCRv5_mobile_det",
                # English recognizer: plates are A-Z/0-9 only. The default multilingual model read
                # a real 'AP04 AK 3850' as 'APO4.AK3850' (letter O, rivet as '.'); this one reads it
                # correctly at 0.98. We never repair O/0 ourselves, so the model must get it right.
                text_recognition_model_name="en_PP-OCRv5_mobile_rec",
                use_doc_orientation_classify=False,
                use_doc_unwarping=False,
                use_textline_orientation=False,  # the 3.x name for use_angle_cls
                device="cpu",
                # Why off: Paddle 3.x's oneDNN path crashes on Windows CPUs for these models
                # ("ConvertPirAttribute2RuntimeAttribute not support"). Plain CPU kernels work.
                enable_mkldnn=False,
            )
            _warm_up(_ocr.predict)
            MODEL_INFO["ocr"] = "PaddleOCR PP-OCRv5 mobile det + en rec (cpu)"
        return _ocr


def _accept_headless_opencv() -> None:
    """Let PaddleX run on opencv-python-headless.

    PaddleX decides whether cv2 exists by looking up a package literally named
    'opencv-contrib-python' (a GUI build) in the installed-package metadata, at import time,
    in dozens of modules. Its OCR path only uses core cv2 functions. Project rule: headless
    OpenCV only (CLAUDE.md #12), so for that ONE name we report the headless cv2 version.
    Must run before anything imports paddlex / paddleocr.
    """
    from importlib import metadata

    if getattr(metadata.version, "_park_assist", False):
        return
    import cv2

    original = metadata.version

    def version(name: str) -> str:
        if name == "opencv-contrib-python":
            return cv2.__version__
        return original(name)

    version._park_assist = True
    metadata.version = version


def enhance_low_light(image):
    """CLAHE on the lightness channel only: lifts dusk/night contrast without shifting colours."""
    import cv2

    lightness, a, b = cv2.split(cv2.cvtColor(image, cv2.COLOR_BGR2LAB))
    lightness = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(lightness)
    return cv2.cvtColor(cv2.merge((lightness, a, b)), cv2.COLOR_LAB2BGR)


def plate_region(frame, boxes):
    """Where to look for the plate: the lower 60 % of the largest vehicle (plates sit low).

    With no vehicle detected (e.g. a plate held up close to a test camera) use the whole frame.
    Returns (crop, (x_offset, y_offset)).
    """
    if not boxes:
        return frame, (0, 0)
    x1, y1, x2, y2 = max(boxes, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))
    h, w = frame.shape[:2]
    top = int(y1 + (y2 - y1) * 0.4)
    x1, x2, y2 = max(0, int(x1)), min(w, int(x2)), min(h, int(y2))
    crop = frame[top:y2, x1:x2]
    return (crop, (x1, top)) if crop.size else (frame, (0, 0))


class PlateReader:
    """One frame -> (plate_raw, confidence, crop_jpeg) or None."""

    MIN_CHARS = 6  # shorter text is a sticker or a logo, not a plate

    def read(self, frame):
        boxes = detect_vehicles(frame)
        region, _ = plate_region(frame, boxes)
        region = enhance_low_light(region)
        ocr = load_ocr()
        with _ocr_lock:
            results = ocr.predict(region)
        lines = []
        for res in results or []:
            texts, scores = res.get("rec_texts") or [], res.get("rec_scores") or []
            rec_boxes = res.get("rec_boxes")
            rec_boxes = rec_boxes.tolist() if hasattr(rec_boxes, "tolist") else (rec_boxes or [])
            for i, (text, score) in enumerate(zip(texts, scores)):
                box = rec_boxes[i] if i < len(rec_boxes) else None
                lines.append((str(text), float(score), box))
        best = choose_plate(lines)
        if best is None:
            return None
        text, score, used_boxes = best
        return text, score, encode_jpeg(crop_boxes(region, used_boxes))


def choose_plate(lines: list[tuple[str, float, list | None]]):
    """Pick the plate text from OCR lines.

    Indian plates are often two lines ('KA05 MN' over '1234'), so adjacent pairs are tried too.
    A valid format wins; otherwise the most confident long-enough line is returned so the
    quality gate can send it to review. Confidence of a pair = the weaker line (no optimism).
    """
    candidates = []
    for text, score, box in lines:
        candidates.append((text, score, [box]))
    for (t1, s1, b1), (t2, s2, b2) in itertools.pairwise(lines):
        candidates.append((f"{t1} {t2}", min(s1, s2), [b1, b2]))
    candidates = [c for c in candidates if len(rules.normalize_plate(c[0])) >= PlateReader.MIN_CHARS]
    if not candidates:
        return None
    valid = [c for c in candidates if rules.is_valid_plate(rules.normalize_plate(c[0]))]
    return max(valid or candidates, key=lambda c: c[1])


def crop_boxes(image, boxes, pad: int = 12):
    """Tight crop around the OCR boxes we used (for the Review Queue picture)."""
    boxes = [b for b in boxes if b is not None and len(b) == 4]
    if not boxes:
        return image
    h, w = image.shape[:2]
    x1 = max(0, int(min(b[0] for b in boxes)) - pad)
    y1 = max(0, int(min(b[1] for b in boxes)) - pad)
    x2 = min(w, int(max(b[2] for b in boxes)) + pad)
    y2 = min(h, int(max(b[3] for b in boxes)) + pad)
    crop = image[y1:y2, x1:x2]
    return crop if crop.size else image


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


def run_slots(store, stop: threading.Event, fps: float = 2.0) -> None:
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
    clock = {"polygons": time.time(), "frame": time.time(), "beat": 0.0, "detect": 0.0}
    detect_state: dict = {}
    _drop_stale_detect_request(store)
    _status("slots", state="running")
    street_model = MODEL_INFO.get("slot_detector") or MODEL_INFO.get("detector")
    log("slots", f"ready: {len(detector.polygons)} bay polygons, {street_model} + {MODEL_INFO.get('overhead')}")
    while not stop.is_set():
        started = time.time()
        try:
            # Checked before _slots_step, which returns early whenever no new frame has arrived.
            if started - clock["detect"] >= DETECT_POLL:
                clock["detect"] = started
                local = None if source.is_mobile else source.camera.latest()[0]
                handle_detect_request(store, detector, None if local is None else local.copy(), detect_state)
            _slots_step(store, source, detector, written, clock, started)
        except Exception as err:  # noqa: BLE001 - e.g. network blip: retry on the next frame
            _report_error("slots", err)
        stop.wait(max(0.0, 1.0 / fps - (time.time() - started)))
    _shutdown_source(store, "slots", source)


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


def _slots_step(store, source: FrameSource, detector: SlotDetector, written: dict, clock: dict, now: float) -> None:
    if now - clock["polygons"] >= 10:  # pick up polygons re-saved in the admin editor
        clock["polygons"] = now
        detector.set_polygons(store.slot_polygons())
    frame = source.read()
    if frame is None:
        if now - clock["frame"] > NO_FRAME_RESET:
            detector.debouncer.reset()  # camera quiet: old evidence may be stale
            written.clear()
        return
    clock["frame"] = now
    seen = detector.raw_occupancy(frame)
    vehicles, timings = detector.last_vehicles, detector.last_timings
    committed = detector.debouncer.update(seen)
    STATUS["slots"]["frames"] += 1
    _status("slots", last_frame_at=rules.to_utc_iso(rules.utc_now()), bays=committed)
    if not source.is_mobile and now - clock["beat"] >= HEARTBEAT_EVERY:
        store.heartbeat("slots", source.source_type, True)
        clock["beat"] = now
    changed = []
    for slot_id, state in committed.items():
        if state != "unknown" and written.get(slot_id) != state:
            store.set_slot_status(slot_id, state)
            written[slot_id] = state  # only after a successful write, so a failed one is retried
            changed.append(f"{slot_id}->{state}")
    if source.is_mobile or changed:  # a phone sends ~1 frame/s; a webcam logs only changes
        inside = " ".join(sorted(b for b, yes in seen.items() if yes)) or "none"
        log("slots", f"{_frame_label(frame, source)} | {len(vehicles)} vehicles ({describe_vehicles(vehicles)})"
                     f" | in bays: {inside} | {describe_timings(timings)} | saved: {' '.join(changed) or 'no change'}")
    _status("slots", error=None)


def run_gate(role: str, store, stop: threading.Event, fps: float = 4.0) -> None:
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
    reader, voter = PlateReader(), rules.PlateVoter()
    handle = store.process_entry if role == "entrance" else store.process_exit
    crops: dict[str, bytes] = {}  # newest crop per normalized plate, for the review picture
    last_beat = 0.0
    _status(role, state="running")
    log(role, f"ready: {MODEL_INFO.get('detector')} + {MODEL_INFO.get('ocr')}")
    while not stop.is_set():
        started = time.time()
        try:
            frame = source.read()
            if frame is not None:
                if not source.is_mobile and started - last_beat >= HEARTBEAT_EVERY:
                    store.heartbeat(role, source.source_type, True)
                    last_beat = started
                STATUS[role]["frames"] += 1
                _status(role, last_frame_at=rules.to_utc_iso(rules.utc_now()))
                found = reader.read(frame)
                vote = None
                if not found:
                    voter.update(None, 0.0, started)
                    if source.is_mobile:  # a webcam logs only frames with text, to keep it readable
                        log(role, f"{_frame_label(frame, source)} | OCR: no plate text")
                else:
                    text, conf, crop = found
                    key = rules.normalize_plate(text)
                    crops.pop(key, None)
                    crops[key] = crop
                    while len(crops) > 20:
                        crops.pop(next(iter(crops)))
                    vote = voter.update(text, conf, started)
                    check = rules.check_plate(text, conf)
                    verdict = "valid" if check.valid else (
                        "low confidence" if rules.is_valid_plate(check.plate_normalized) else "invalid format")
                    log(role, f"{_frame_label(frame, source)} | OCR {text!r} {conf:.2f} -> "
                              f"{check.plate_normalized} ({verdict}) | vote {voter.last_status}")
                if vote:
                    crop = crops.get(rules.normalize_plate(vote.plate_raw))
                    _deliver(role, handle, vote, crop, stop)
        except Exception as err:  # noqa: BLE001 - e.g. network blip: keep watching
            _report_error(role, err)
        stop.wait(max(0.0, 1.0 / fps - (time.time() - started)))
    _shutdown_source(store, role, source)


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
