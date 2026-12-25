"""From a gate picture to plate text: PaddleOCR, low-light repair, choosing the plate among all text found.

    read_region   one picture -> (plate_raw, confidence, crop_jpeg) or None
    GateWatch     which frames are worth the slow reading at all

Finding the vehicle first is PlateReader's job (vision.py); deciding whether a read counts is rules.py's.
"""

from __future__ import annotations

import itertools
import os
import threading

import rules
from frames import encode_jpeg

MIN_CHARS = 6  # shorter text is a sticker or a logo, not a plate
OCR_NAME = "PaddleOCR PP-OCRv5 mobile det + en rec (cpu)"  # what /health calls it
_ocr = None
_ocr_lock = threading.Lock()
OCR_SIDE = 736  # longest side of the picture the text DETECTOR sees; characters are still read at full resolution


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
                # Why a cap: the default searched for text at full resolution, 0.5-1.9 s per frame. At 736 px it
                # takes 0.2-0.5 s and finds the same plates (measured on 7 scenes, sharp / blurred / dark).
                text_det_limit_side_len=OCR_SIDE,
                text_det_limit_type="max",
                use_doc_orientation_classify=False,
                use_doc_unwarping=False,
                use_textline_orientation=False,  # the 3.x name for use_angle_cls
                device="cpu",
                # Why off: Paddle 3.x's oneDNN path crashes on Windows CPUs for these models
                # ("ConvertPirAttribute2RuntimeAttribute not support"). Plain CPU kernels work.
                enable_mkldnn=False,
            )
            _ocr.predict(_sample_plate())  # warm-up, with text on it, or the recogniser would stay cold
        return _ocr


def _sample_plate():
    import cv2
    import numpy as np

    picture = np.full((416, OCR_SIDE, 3), 200, np.uint8)
    cv2.putText(picture, "KA05MN1234", (90, 230), cv2.FONT_HERSHEY_DUPLEX, 2.6, (0, 0, 0), 5)
    return picture


def _accept_headless_opencv() -> None:
    """Let PaddleX run on opencv-python-headless.

    PaddleX decides whether cv2 exists by looking up a package literally named
    'opencv-contrib-python' (a GUI build) in the installed-package metadata, at import time,
    in dozens of modules. Its OCR path only uses core cv2 functions. Project rule: headless
    OpenCV only (CLAUDE.md, Backend stack), so for that ONE name we report the headless cv2 version.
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


def read_region(region):
    """The plate text in one picture: (plate_raw, confidence, crop_jpeg), or None when nothing looks like a plate."""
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


class GateWatch:
    """Which gate frames are worth the slow plate reading? (Vehicle check ~0.1 s, plate reading 0.2-0.5 s.)

    * The picture did not change since the last frame we read -> skip it, but look again every RECHECK seconds.
    * No vehicle -> read the whole picture anyway (a plate held up to the camera), at most every NO_VEHICLE seconds.
    Neither applies while a vote is in progress: the 3 reads must come from 3 pictures, so none may be dropped.
    """

    RECHECK = 2.0
    NO_VEHICLE = 0.6
    CHANGE = 12  # grey levels (of 255) a small patch must change by; camera noise stays below that

    def __init__(self):
        self._last = None  # small grey copy of the last frame we read
        self._read_at = self._full_read_at = float("-inf")

    def read(self, reader, frame, voting: bool, now: float) -> tuple[bool, tuple | None]:
        """(was the frame looked at, what `reader`, a vision.PlateReader, found)."""
        import cv2
        import numpy as np

        small = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (64, 36), interpolation=cv2.INTER_AREA)
        small = small.astype(np.int16)
        still = self._last is not None and int(np.abs(small - self._last).max()) < self.CHANGE
        if still and not voting and now - self._read_at < self.RECHECK:
            return False, None
        vehicles_only = not voting and now - self._full_read_at < self.NO_VEHICLE
        found = reader.read(frame, need_vehicle=vehicles_only)
        if not reader.saw_vehicle:
            if vehicles_only:
                return False, None  # not really read: do not let the next frame count as "unchanged"
            self._full_read_at = now
        self._last, self._read_at = small, now
        return True, found


def choose_plate(lines: list[tuple[str, float, list | None]]):
    """Pick the plate text from OCR lines.

    Indian plates are often two lines ('KA05 MN' over '1234'), so adjacent pairs are tried too.
    A valid format wins; otherwise the most confident long-enough line is returned so the
    quality gate can send it to review. Confidence of a pair = the weaker line (no optimism).
    Text with fewer than two digits is a sign ("MALL ENTRANCE"), not a misread plate: every Indian plate has
    at least four. Without this rule a sign behind the gate keeps a vote open and fills the Review Queue.
    """
    candidates = []
    for text, score, box in lines:
        candidates.append((text, score, [box]))
    for (t1, s1, b1), (t2, s2, b2) in itertools.pairwise(lines):
        candidates.append((f"{t1} {t2}", min(s1, s2), [b1, b2]))
    candidates = [c for c in candidates if len(rules.normalize_plate(c[0])) >= MIN_CHARS
                  and sum(ch.isdigit() for ch in c[0]) >= 2]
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
