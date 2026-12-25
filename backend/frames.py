"""The newest camera frame, wherever it comes from: JPEG bytes, a local webcam, or a push from the phone.

    LocalCamera    one OpenCV device, read on its own thread
    DirectFrames   JPEGs the phone posts straight to this backend (POST /api/v1/ingest/<role>)

Both keep ONE frame, the newest: nothing ever queues. Which of them a worker reads, and when, is decided by
FrameSource in vision.py.
"""

from __future__ import annotations

import os
import threading
import time
from typing import ClassVar, NamedTuple

ROLES = ("slots", "entrance", "exit")


def decode_jpeg(data: bytes):
    """BGR picture, or None when the bytes are not a readable image."""
    import cv2
    import numpy as np

    if not data:
        return None  # OpenCV answers junk with None, but raises on an empty buffer
    return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)


def encode_jpeg(image, quality: int = 85) -> bytes | None:
    import cv2

    if image is None or not image.size:
        return None
    ok, buf = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])
    return buf.tobytes() if ok else None


class LocalCamera:
    """One OpenCV device read on its own thread, keeping only the newest frame.

    Shared by every role that uses the same index, because Windows lets only one
    VideoCapture open a webcam at a time.
    """

    _open: ClassVar[dict[int, LocalCamera]] = {}
    _guard = threading.Lock()

    @classmethod
    def get(cls, index: int) -> LocalCamera:
        with cls._guard:
            cam = cls._open.get(index)
            if cam is None:
                cam = cls._open[index] = LocalCamera(index)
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
        self._thread = threading.Thread(target=self._loop, name=f"camera-{index}", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        try:
            while not self._stop.is_set():
                ok, frame = self.cap.read()
                if not ok:
                    time.sleep(0.1)
                    continue
                with self._lock:
                    self.frame, self.seq = frame, self.seq + 1
        finally:
            self.cap.release()  # here, because releasing a device while read() still runs can crash the driver

    def latest(self):
        with self._lock:
            return self.frame, self.seq

    def release(self) -> None:
        with LocalCamera._guard:
            self.users -= 1
            if self.users > 0:
                return
            LocalCamera._open.pop(self.index, None)
            self._stop.set()
            self._thread.join(timeout=2.0)  # under the guard: nobody may open this device before it is closed


class PushedFrame(NamedTuple):
    number: int
    jpeg: bytes
    at: float  # time.monotonic()


class DirectFrames:
    """Frames the phone posts straight to this backend (POST /api/v1/ingest/<role>), skipping Supabase Storage.

    Only the newest frame per role is kept: nothing queues. `wake` lets a waiting worker start at once.
    """

    ACTIVE = 2.0  # seconds without a push before a worker goes back to looking in Storage

    def __init__(self):
        self._lock = threading.Lock()
        self._newest: dict[str, PushedFrame] = {}
        self.wake = {role: threading.Event() for role in ROLES}

    def put(self, role: str, jpeg: bytes) -> int:
        with self._lock:
            number = self._newest[role].number + 1 if role in self._newest else 1
            self._newest[role] = PushedFrame(number, jpeg, time.monotonic())
        self.wake[role].set()
        return number

    def newest(self, role: str) -> PushedFrame | None:
        """The newest pushed frame while the phone is really pushing, else None."""
        with self._lock:
            frame = self._newest.get(role)
        return frame if frame and time.monotonic() - frame.at <= self.ACTIVE else None
