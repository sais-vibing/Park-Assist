"""Cameras and AI: where frames come from, which bays are taken, which plate is at the gate.

    FrameSource   'mobile' (phone frames in Supabase live-frames) or a local OpenCV index (0, 1, ...)
    SlotDetector  Ultralytics YOLO vehicles + cv2.pointPolygonTest against each bay polygon
    PlateReader   OpenCV CLAHE + vehicle crop, then PaddleOCR (CPU, no angle/unwarp models)
    run_slots / run_gate   the worker loops started by run.py (one thread each)

Heavy libraries (cv2, ultralytics, paddleocr) are imported inside functions so that
`rules.py` and the tests never need them.
"""

from __future__ import annotations

import hashlib
import os
import threading
import time
from pathlib import Path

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

    _open: dict[int, "_LocalCamera"] = {}
    _guard = threading.Lock()

    @classmethod
    def get(cls, index: int) -> "_LocalCamera":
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


def _warm_up(predict) -> None:
    """Run a model once on a blank picture while loading.

    Why: the first real call is several seconds slower; on a phone stream that delay pushed
    the first read out of the 3-read voting window.
    """
    import numpy as np

    predict(np.full((320, 320, 3), 255, np.uint8))


def detect_vehicles(frame, conf: float = 0.25) -> list[list[float]]:
    """Pixel boxes [x1, y1, x2, y2] of every car / motorcycle / bus / truck."""
    model = load_yolo()
    with _yolo_lock:
        result = model.predict(frame, classes=VEHICLE_CLASSES, conf=conf, imgsz=640, device="cpu", verbose=False)[0]
    return result.boxes.xyxy.cpu().numpy().tolist()


# ================================================================= slots ====
def vehicle_point(box) -> tuple[float, float]:
    """The point of a vehicle that should sit inside its bay: centre, a bit below the middle.

    Why below: on an angled camera a car's roof leans over the next bay, its wheels do not.
    """
    x1, y1, x2, y2 = box
    return (x1 + x2) / 2, y1 + (y2 - y1) * 0.6


class SlotDetector:
    """Per frame: which bay polygons contain a vehicle, smoothed by rules.SlotDebouncer."""

    def __init__(self, polygons: dict[str, list]):
        self.polygons = polygons
        self.debouncer = rules.SlotDebouncer()

    def set_polygons(self, polygons: dict[str, list]) -> None:
        if polygons != self.polygons:
            self.polygons = polygons
            self.debouncer.reset()  # new layout: old evidence is meaningless

    def raw_occupancy(self, frame, boxes=None) -> dict[str, bool]:
        import cv2
        import numpy as np

        boxes = detect_vehicles(frame) if boxes is None else boxes
        height, width = frame.shape[:2]
        points = [vehicle_point(b) for b in boxes]
        seen = {}
        for slot_id, poly in self.polygons.items():
            contour = np.array([[x * width, y * height] for x, y in poly], np.float32)
            seen[slot_id] = any(cv2.pointPolygonTest(contour, p, False) >= 0 for p in points)
        return seen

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
    found = cv2.HoughLinesP(lines_img, 1, np.pi / 180, threshold=40, minLineLength=min_len, maxLineGap=int(0.02 * max(h, w)))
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
    import numpy as np

    xs = [x for s in segments for x in (s[0], s[2])]
    x_left, x_right = float(np.percentile(xs, 5)), float(np.percentile(xs, 95))
    col_width = x_right - x_left
    mid = (x_left + x_right) / 2
    tol = 0.025 * height

    def y_at_mid(s):
        x1, y1, x2, y2 = s
        return y1 if x2 == x1 else y1 + (y2 - y1) * (mid - x1) / (x2 - x1)

    clusters: list[list] = []
    for s in sorted(segments, key=y_at_mid):
        if clusters and abs(y_at_mid(s) - np.mean([y_at_mid(c) for c in clusters[-1]])) <= tol:
            clusters[-1].append(s)
        else:
            clusters.append([s])
    # A real divider spans most of the bay width (the two edges of one painted line also merge here).
    strong = [c for c in clusters if sum(c2[2] - c2[0] for c2 in c) >= 0.5 * col_width]
    if len(strong) < BAYS_PER_ROW + 1:
        return None
    lines = []
    for c in strong:
        px = np.array([x for s in c for x in (s[0], s[2])], float)
        py = np.array([y for s in c for y in (s[1], s[3])], float)
        slope, intercept = np.polyfit(px, py, 1) if np.ptp(px) > 1 else (0.0, float(py.mean()))
        lines.append((float(slope), float(intercept)))
    lines.sort(key=lambda ln: ln[0] * mid + ln[1])
    ys = [ln[0] * mid + ln[1] for ln in lines]
    # More than 6 candidate lines (e.g. a kerb): keep the 6 consecutive ones with the most even spacing.
    best, best_cv = None, None
    for start in range(len(lines) - BAYS_PER_ROW):
        gaps = np.diff(ys[start:start + BAYS_PER_ROW + 1])
        cv = float(gaps.std() / gaps.mean()) if gaps.mean() > 0 else 9.0
        if best_cv is None or cv < best_cv:
            best, best_cv = start, cv
    gaps = np.diff(ys[best:best + BAYS_PER_ROW + 1])
    if best_cv > 0.25 or gaps.min() < 0.04 * height:  # uneven or tiny "bays" are not a real layout
        return None
    return lines[best:best + BAYS_PER_ROW + 1], x_left, x_right


def _snap_x(x: float, vertical, tol: float) -> float:
    """Move a column edge onto a painted vertical row boundary when one is close by."""
    xs = [(s[0] + s[2]) / 2 for s in vertical if abs((s[0] + s[2]) / 2 - x) <= tol]
    return float(sum(xs) / len(xs)) if xs else x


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
        x_left, x_right = _snap_x(x_left, vertical, 0.03 * w), _snap_x(x_right, vertical, 0.03 * w)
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
    digest = hashlib.md5(raw).hexdigest()  # change detection, not security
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
    import importlib.metadata as metadata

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
    for (t1, s1, b1), (t2, s2, b2) in zip(lines, lines[1:]):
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
        log("slots", f"loading YOLO ... (source: {spec}, {source.path})")
        load_yolo()
        detector = SlotDetector(store.slot_polygons())
    except Exception as err:  # noqa: BLE001 - report on /health instead of dying silently
        _status("slots", state="error", error=str(err))
        log("slots", f"FAILED to start: {err}")
        _shutdown_source(store, "slots", source)
        raise
    written: dict[str, str] = {}  # what Supabase holds now, so only changes are written
    clock = {"polygons": time.time(), "frame": time.time(), "beat": 0.0, "detect": 0.0}
    detect_state: dict = {}
    _drop_stale_detect_request(store)
    _status("slots", state="running")
    log("slots", f"ready: {len(detector.polygons)} bay polygons, {MODEL_INFO.get('detector')}")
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
    boxes = detect_vehicles(frame)
    seen = detector.raw_occupancy(frame, boxes)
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
        log("slots", f"{_frame_label(frame, source)} | {len(boxes)} vehicles | in bays: {inside}"
                     f" | saved: {' '.join(changed) or 'no change'}")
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
    except Exception as err:  # noqa: BLE001
        _status(role, state="error", error=str(err))
        log(role, f"FAILED to start: {err}")
        _shutdown_source(store, role, source)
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
                if found:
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
        try:
            store.heartbeat(role, source.source_type, False)
        except Exception:  # noqa: BLE001 - shutting down anyway
            pass
    if STATUS.get(role, {}).get("state") != "error":
        _status(role, state="stopped")
