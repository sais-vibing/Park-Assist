"""Slot worker: looks at the parking bays and reports which are taken.

Loop, about twice a second:
  1. newest picture -> YOLO finds cars / buses / trucks
  2. is a vehicle's "floor point" inside a bay outline?  (outlines come from /calibrate)
  3. SlotDebouncer decides a bay really changed (ignores people and flickers)
  4. POST all 10 bay states to the server as a heartbeat (at least every 1.5 s)

If there is no picture (phone not streaming) it stays quiet; it never invents 'available'.
Run alone:  python -m workers.slot_worker --source buffer:slots   (or file:clip.mp4, webcam:0, rtsp://...)
"""

import argparse
import time
from pathlib import Path

import httpx

from app.database import SLOT_CODES
from workers.sources import FrameSource, get_worker_token

MODELS = Path(__file__).resolve().parent.parent / "models"
VEHICLES = [2, 5, 7]  # COCO class ids: car, bus, truck
HEARTBEAT_EVERY = 1.5  # seconds. The server calls a camera stale after 10 s.
NO_PICTURE_RESET = 5.0  # no picture this long -> forget everything (could be stale)


class SlotDebouncer:
    """Turns jumpy yes/no sightings into steady bay states. Pure: no camera, no clock.

    A bay becomes 'occupied' only after 3 frames in a row saying so, spread over >= 1 s.
    It becomes 'available' only after 5 frames in a row saying so, over >= 2 s.
    Why slower to free up: a person walking past a car must not flip it to 'available'.
    Until one of those rules is met a bay stays 'unknown'.
    """

    def __init__(self, occupy_frames=3, occupy_seconds=1.0, vacate_frames=5, vacate_seconds=2.0):
        self.occupy = (occupy_frames, occupy_seconds)
        self.vacate = (vacate_frames, vacate_seconds)
        self.reset()

    def reset(self) -> None:
        self._state: dict[str, str] = {}
        self._run: dict[str, list] = {}  # code -> [what we keep seeing, how many times, since when]

    def update(self, seen: dict[str, bool], now: float) -> dict[str, str]:
        """`seen` = {bay: vehicle-is-inside}. Returns the committed state of each bay."""
        for code, occupied in seen.items():
            run = self._run.get(code)
            if run is None or run[0] != occupied:  # the answer changed: start counting again
                run = self._run[code] = [occupied, 0, now]
            run[1] += 1
            frames_needed, seconds_needed = self.occupy if occupied else self.vacate
            if run[1] >= frames_needed and now - run[2] >= seconds_needed:
                self._state[code] = "occupied" if occupied else "available"
        return {code: self._state.get(code, "unknown") for code in seen}


def vehicle_point(box, floor_weight: float = 0.6) -> tuple[float, float]:
    """The spot of a vehicle that should lie inside its bay.

    Horizontal centre, and a bit BELOW the middle of the box: on an angled camera
    the top of a car leans over the neighbouring bay, but its wheels sit on the floor.
    """
    x1, y1, x2, y2 = box
    return (x1 + x2) / 2, y1 + (y2 - y1) * floor_weight


def occupied_bays(polygons: dict[str, list], boxes: list, width: int, height: int) -> dict[str, bool]:
    """For each bay outline: is any vehicle point inside it?"""
    import cv2
    import numpy as np

    points = [vehicle_point(box) for box in boxes]
    seen = {}
    for code, poly in polygons.items():
        contour = np.array([[x * width, y * height] for x, y in poly], np.float32)
        seen[code] = any(cv2.pointPolygonTest(contour, p, False) >= 0 for p in points)
    return seen


def load_model():
    """YOLO26-nano as ONNX (exported once into models/, which git ignores); YOLOv8n as backup."""
    from ultralytics import YOLO

    MODELS.mkdir(exist_ok=True)
    for name in ("yolo26n", "yolov8n"):
        try:
            onnx = MODELS / f"{name}.onnx"
            if not onnx.exists():
                YOLO(str(MODELS / f"{name}.pt")).export(format="onnx", imgsz=640)
            return YOLO(str(onnx), task="detect"), name
        except Exception as err:  # noqa: BLE001 - any failure -> try the backup model
            print(f"[slots] could not load {name}: {err}")
    raise RuntimeError("no YOLO model could be loaded")


def find_vehicles(model, frame) -> list:
    """Boxes [x1, y1, x2, y2] (pixels) of every car / bus / truck in the picture."""
    # conf 0.25 = the Ultralytics default. A stray false 'car' is harmless: it must also sit inside
    # a bay for 3 frames in a row (SlotDebouncer) before a bay changes.
    result = model.predict(frame, classes=VEHICLES, conf=0.25, imgsz=640, verbose=False)[0]
    return result.boxes.xyxy.cpu().numpy().tolist()


def run(source: str, url: str, token: str, fps: float = 2.0) -> None:
    api = httpx.Client(base_url=url, headers={"X-Worker-Token": token}, timeout=5)
    camera = FrameSource(source, url, token)
    model, model_name = load_model()
    debouncer = SlotDebouncer()
    print(f"[slots] watching '{source}' with {model_name}")

    version, polygons = None, {}
    last_config = last_post = 0.0
    last_picture = time.time()
    last_sent = None
    warned = False
    while True:
        started = time.time()
        if started - last_config >= 5:  # pick up a re-saved layout within 5 s
            last_config = started
            try:
                config = api.get("/api/v1/internal/slots/config").json()
                if config["config_version"] != version:
                    version = config["config_version"]
                    polygons = {c: p for c, p in config["slots"].items() if p}
                    debouncer.reset()  # new layout -> old evidence is meaningless
                    print(f"[slots] layout v{version} loaded: {len(polygons)} bays")
            except (httpx.HTTPError, KeyError, ValueError):
                pass  # keep the layout we have

        frame = camera.read()
        if frame is None:  # nothing fresh: stay quiet
            if started - last_picture > NO_PICTURE_RESET:
                debouncer.reset()
        elif not polygons:
            last_picture = started
            if not warned:
                print("[slots] no bay layout yet. Open /calibrate and save one.")
                warned = True
        else:
            last_picture = started
            height, width = frame.shape[:2]
            seen = occupied_bays(polygons, find_vehicles(model, frame), width, height)
            committed = debouncer.update(seen, started)
            states = {code: committed.get(code, "unknown") for code in SLOT_CODES}
            if states != last_sent or started - last_post >= HEARTBEAT_EVERY:
                try:
                    api.post("/api/v1/internal/slots/heartbeat", json={"slots": states})
                    last_sent, last_post = states, started
                except httpx.HTTPError as err:
                    print(f"[slots] could not reach server: {err}")
        time.sleep(max(0.0, 1.0 / fps - (time.time() - started)))


def main() -> None:
    parser = argparse.ArgumentParser(description="Park Assist 10-bay occupancy worker")
    parser.add_argument("--source", default="buffer:slots")
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--fps", type=float, default=2.0)
    args = parser.parse_args()
    try:
        run(args.source, args.url, get_worker_token(), args.fps)
    except KeyboardInterrupt:
        print("[slots] stopped")


if __name__ == "__main__":
    main()
