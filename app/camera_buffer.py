"""Latest-frame buffer.

Holds ONLY the newest JPEG for each camera role, in memory. A new frame
replaces the old one, so a slow AI worker always sees "now", never a backlog.
Nothing is written to disk.

A lock is used because the HTTP server (port 8000) and HTTPS server
(port 8443) run in different threads and share this one object.
"""

import threading
import time

ROLES = ("entrance", "slots", "exit")


class CameraBuffer:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._frames: dict[str, tuple[bytes, float]] = {}

    def put(self, role: str, jpeg: bytes, at: float | None = None) -> None:
        """Store a frame, overwriting whatever was there."""
        if role not in ROLES:
            raise ValueError(f"unknown camera role: {role}")
        with self._lock:
            self._frames[role] = (jpeg, time.time() if at is None else at)

    def latest(self, role: str) -> tuple[bytes, float] | None:
        """Return (jpeg_bytes, unix_time_received), or None if no frame yet."""
        with self._lock:
            return self._frames.get(role)
