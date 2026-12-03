"""Universal camera adapter: one class, any camera.

    FrameSource("buffer:slots")        newest picture streamed by the phone /camera page
    FrameSource("file:clip.mp4")       a recorded video, played back in real time, looping
    FrameSource("webcam:0")            a USB / laptop webcam
    FrameSource("rtsp://...")          an IP camera (also http://... phone "IP webcam" apps)

`read()` ALWAYS returns the newest picture (or None if there is nothing fresh), so the
AI never works through a backlog and never lags behind what the camera sees now.
numpy / cv2 are imported inside functions so the unit tests need neither.
"""

import os
import threading
import time

import httpx

BUFFER_MAX_AGE_SECONDS = 3.0  # a phone picture older than this means "not streaming"


def get_worker_token() -> str:
    """The worker token: from the environment, else from .env (same as the server)."""
    token = os.environ.get("PARK_ASSIST_WORKER_TOKEN")
    if token:
        return token
    from app.main import Settings

    return Settings().worker_token


class FrameSource:
    def __init__(self, spec: str, base_url: str = "http://127.0.0.1:8000", token: str | None = None):
        self.spec = spec
        self._start = time.time()
        self._latest = None  # newest picture from a camera thread (webcam / rtsp / http)
        self._lock = threading.Lock()
        self._stop = False
        self._video = None
        if spec.startswith("buffer:"):
            self.kind, self.role = "buffer", spec.split(":", 1)[1]
            self._http = httpx.Client(
                base_url=base_url, headers={"X-Worker-Token": token or get_worker_token()}, timeout=3
            )
        elif spec.startswith("file:"):
            self.kind = "file"
            self._open_file(spec[5:])
        elif spec.startswith("webcam:"):
            self.kind = "camera"
            self._start_camera_thread(int(spec[7:]))
        elif spec.startswith(("rtsp://", "http://", "https://")):
            self.kind = "camera"
            self._start_camera_thread(spec)
        else:
            raise ValueError(f"unknown source '{spec}' (use buffer:, file:, webcam:, rtsp://, http://)")

    # -------------------------------------------------------------- read ----
    def read(self):
        """Newest picture as a BGR numpy array, or None if there is nothing fresh."""
        if self.kind == "buffer":
            return self._read_buffer()
        if self.kind == "file":
            return self._read_file()
        with self._lock:
            frame, self._latest = self._latest, None  # hand out each picture once
        return frame

    def close(self) -> None:
        self._stop = True
        if self._video is not None:
            self._video.release()

    # ------------------------------------------------------ phone buffer ----
    def _read_buffer(self):
        try:
            res = self._http.get(f"/api/v1/camera/frame/{self.role}")
        except httpx.HTTPError:
            return None  # server not reachable (yet)
        if res.status_code != 200:
            return None  # no picture yet (404) or wrong token (401)
        if float(res.headers.get("X-Frame-Age-Seconds", "0")) > BUFFER_MAX_AGE_SECONDS:
            return None  # phone stopped streaming
        import cv2
        import numpy as np

        return cv2.imdecode(np.frombuffer(res.content, np.uint8), cv2.IMREAD_COLOR)

    # ------------------------------------------------------- video file ----
    def _open_file(self, path: str) -> None:
        import cv2

        self._video = cv2.VideoCapture(path)
        if not self._video.isOpened():
            raise FileNotFoundError(f"cannot open video: {path}")
        self._fps = self._video.get(cv2.CAP_PROP_FPS) or 10.0
        self._count = int(self._video.get(cv2.CAP_PROP_FRAME_COUNT)) or 1
        self._next = 0  # index of the next picture the video will give us
        self._last = None

    def _read_file(self):
        """Pretend the video is a live camera: the picture shown depends on the clock."""
        import cv2

        target = int((time.time() - self._start) * self._fps) % self._count
        if target == self._next - 1:
            return self._last  # asked again before the next picture is due
        if target < self._next:  # the clip looped round to the start
            self._video.set(cv2.CAP_PROP_POS_FRAMES, 0)
            self._next = 0
        while self._next < target:  # skip pictures we are too late for
            self._video.grab()
            self._next += 1
        ok, self._last = self._video.read()
        self._next += 1
        return self._last if ok else None

    # ------------------------------------------------ webcam / IP camera ----
    def _start_camera_thread(self, device) -> None:
        import cv2

        capture = cv2.VideoCapture(device)
        if not capture.isOpened():
            raise ConnectionError(f"cannot open camera: {device}")
        self._video = capture
        threading.Thread(target=self._keep_newest, daemon=True).start()

    def _keep_newest(self) -> None:
        """Read as fast as the camera delivers, keeping ONLY the newest picture."""
        while not self._stop:
            ok, frame = self._video.read()
            if not ok:
                time.sleep(0.2)
                continue
            with self._lock:
                self._latest = frame
