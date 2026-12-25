"""How long from "a car parks" to "the portals show it"? (CPU cost per frame, then the whole chain.)

    .venv\\Scripts\\python backend\\scripts\\benchmark_latency.py                    slots and gate, both paths
    .venv\\Scripts\\python backend\\scripts\\benchmark_latency.py --backend OLD_DIR   the same for another version

The REAL worker code runs here. Only the phone and Supabase are simulated, with the delays measured on the live
project from this laptop on 2026-12-25 (NETWORK below), so nothing is written anywhere. Scenes: the mall photos in
data/test_slots/, with a plate drawn on the nearest car for the gate. A phone on a weak uplink will be slower.
"""

from __future__ import annotations

import argparse
import random
import statistics
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

# Seconds, median of 4-8 requests each. "download" is a picture that was overwritten a moment before.
NETWORK = {"round_trip": 0.20, "missing_file": 0.32, "write_to_realtime_event": 0.66,
           "direct_push": 0.12}  # direct_push is an ASSUMPTION (same computer or network), not a measurement
OLD_PHONE = {"side": 1280, "quality": 80, "upload": 0.82, "download": 1.29}
NEW_PHONE = {"slots": {"side": 640, "quality": 65, "upload": 0.33, "download": 1.02},
             "entrance": {"side": 1024, "quality": 75, "upload": 0.72, "download": 1.29}}


def draw_plate(car, text: str):
    import cv2
    import numpy as np

    plate = np.full((55, 230, 3), 255, np.uint8)
    cv2.rectangle(plate, (1, 1), (228, 53), (0, 0, 0), 2)
    (width, height), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_DUPLEX, 1, 2)
    scale = 200 / width
    cv2.putText(plate, text, (15, int(27 + height * scale / 2)), cv2.FONT_HERSHEY_DUPLEX, scale, (0, 0, 0), 2,
                cv2.LINE_AA)
    car = car.copy()
    car[500:555, 330:560] = plate
    return car


class World:
    """What the camera sees, the phone that films it, and a Supabase with realistic delays."""

    facility_id = "epcet"

    def __init__(self, vision, role: str, bays: dict, path: str):
        self.vision, self.role, self.bays, self.path = vision, role, bays, path
        self.scene, self.stop = None, threading.Event()
        self.stored, self.version, self.uploaded_at, self.beat_at = None, 0, 0.0, 0.0
        self.states, self.plates = {}, {}
        self.rng = random.Random(0)

    # ---- phone
    def snap(self, side: int, quality: int) -> bytes:
        import cv2
        import numpy as np

        picture = self.scene
        scale = min(1.0, side / max(picture.shape[:2]))
        picture = cv2.resize(picture, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        picture = np.clip(picture.astype(np.int16) + self.rng.randint(-2, 2), 0, 255).astype(np.uint8)
        cv2.putText(picture, str(self.rng.random()), (4, 10), 0, 0.25, (90, 90, 90))  # no two frames are identical
        return cv2.imencode(".jpg", picture, [cv2.IMWRITE_JPEG_QUALITY, quality])[1].tobytes()

    def store_frame(self, jpeg: bytes) -> None:
        self.stored, self.version, self.uploaded_at = jpeg, self.version + 1, time.time()

    def old_phone(self) -> None:
        while not self.stop.is_set():
            started = time.time()
            jpeg = self.snap(OLD_PHONE["side"], OLD_PHONE["quality"])
            time.sleep(OLD_PHONE["upload"])
            self.store_frame(jpeg)
            time.sleep(NETWORK["round_trip"])
            self.beat_at = time.time()
            self.stop.wait(1.0 - (time.time() - started) % 1.0)  # setInterval(1000) skips ticks while busy

    def new_phone(self) -> None:
        phone = NEW_PHONE[self.role]
        while not self.stop.is_set():
            jpeg = self.snap(phone["side"], phone["quality"])
            if self.path == "direct":
                time.sleep(NETWORK["direct_push"])
                self.vision.DIRECT.put(self.role, jpeg)
                self.stop.wait(0.30 - NETWORK["direct_push"])
            else:
                time.sleep(phone["upload"])
                self.store_frame(jpeg)
                self.beat_at = time.time()
                self.stop.wait(0.25)

    # ---- Supabase, as the workers use it (old and new method names)
    def camera_heartbeat(self, role: str) -> dict:
        import rules

        time.sleep(NETWORK["round_trip"])
        seen = rules.datetime.fromtimestamp(self.beat_at, rules.UTC)
        return {"is_active": self.beat_at > 0, "last_seen_at": rules.to_utc_iso(seen)}

    def download_live_frame(self, role: str) -> bytes:
        frame = self.stored
        time.sleep(OLD_PHONE["download"])
        return frame

    def fetch_live_frame(self, role: str, etag: str | None = None) -> tuple:
        frame, tag, age = self.stored, str(self.version), time.time() - self.uploaded_at
        time.sleep(NETWORK["round_trip"] if tag == etag else NEW_PHONE[self.role]["download"])
        return (None, etag, 0.0) if tag == etag else (frame, tag, age)

    def slot_polygons(self) -> dict:
        time.sleep(NETWORK["round_trip"])
        return self.bays

    def detect_request(self) -> None:
        time.sleep(NETWORK["missing_file"])

    def set_slot_status(self, slot_id: str, status: str) -> None:
        self.set_slot_statuses({slot_id: status})

    def set_slot_statuses(self, statuses: dict) -> None:
        time.sleep(NETWORK["round_trip"])
        self.states.update(statuses)

    def unknown_slots(self) -> set:
        time.sleep(NETWORK["round_trip"])
        return {bay for bay in self.bays if self.states.get(bay, "unknown") == "unknown"}

    def reset_slots(self, beat: dict) -> list:
        time.sleep(NETWORK["round_trip"])
        self.states.update(dict.fromkeys(self.bays, "unknown"))
        return sorted(self.bays)

    def process_entry(self, plate: str, confidence: float, crop: bytes, occurred_at=None) -> dict:
        import rules

        time.sleep(2 * NETWORK["round_trip"])  # look for an active session, then insert
        self.plates[rules.normalize_plate(plate)] = confidence
        return {"action": "open_session", "plate": plate, "event_uuid": "benchmark"}

    process_exit = process_entry

    def wait_until(self, done, timeout: float) -> float:
        """Seconds until the portals would show it (the write is over; the Realtime event follows)."""
        started = time.time()
        while not done():
            if time.time() - started > timeout:
                return float("nan")
            time.sleep(0.01)
        return time.time() - started + NETWORK["write_to_realtime_event"] - NETWORK["round_trip"]


def run(vision, lab, role: str, path: str, rounds: int) -> list[tuple[str, list[float]]]:
    garage, parked = lab.load_image("mall_empty.jpg"), lab.load_image("mall_five_cars.jpg")
    world = World(vision, role, lab.MALL_BAYS, path)
    world.scene = garage
    old = not hasattr(vision, "DIRECT")
    phone = threading.Thread(target=world.old_phone if old else world.new_phone, daemon=True)
    worker = threading.Thread(target=vision.run_slots if role == "slots" else vision.run_gate,
                              args=(world, world.stop) if role == "slots" else (role, world, world.stop), daemon=True)
    phone.start()
    worker.start()
    first, second = [], []
    jitter = random.Random(1)
    if role == "slots":
        cars = set(lab.EXPECTED["mall_five_cars.jpg"])
        world.wait_until(lambda: len(world.states) == len(world.bays), 60)
        for _ in range(rounds):
            for scene, state, times in ((parked, "occupied", first), (garage, "available", second)):
                time.sleep(jitter.uniform(0.5, 1.5))
                world.scene = scene
                times.append(world.wait_until(lambda state=state: all(world.states[b] == state for b in cars), 40))
        results = [("cars park -> portals show occupied", first), ("cars leave -> portals show free", second)]
    else:
        import cv2

        car = cv2.resize(parked[300:756, 844:1344], (1280, 1167))[100:820]
        time.sleep(6)
        for i in range(rounds):
            plate = ("KA05MN1234", "MH12AB9876", "DL1CAB4321", "TN09BX3312", "AP04AK3850")[i % 5]
            world.plates.pop(plate, None)
            world.scene = draw_plate(car, plate)
            first.append(world.wait_until(lambda plate=plate: plate in world.plates, 40))
            world.scene = garage
            time.sleep(jitter.uniform(1.5, 2.5))
        results = [("car with a new plate -> session in portals", first)]
    world.stop.set()
    worker.join(timeout=10)
    return results


def cpu_cost(vision, lab) -> None:
    import cv2

    def median_ms(work, repeats: int = 5) -> float:
        work()
        times = []
        for _ in range(repeats):
            started = time.perf_counter()
            work()
            times.append((time.perf_counter() - started) * 1000)
        return statistics.median(times)

    new = hasattr(vision, "DIRECT")
    slot_side, gate_side = (640, 1024) if new else (1280, 1280)

    def shrink(image, side: int):
        scale = min(1.0, side / max(image.shape[:2]))
        return cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)

    parked, garage = lab.load_image("mall_five_cars.jpg"), lab.load_image("mall_empty.jpg")
    detector, reader = vision.SlotDetector(lab.MALL_BAYS), vision.PlateReader()
    vision.load_ocr()
    car = draw_plate(cv2.resize(parked[300:756, 844:1344], (1280, 1167))[100:820], "KA05MN1234")
    slots, gate, empty = shrink(parked, slot_side), shrink(car, gate_side), shrink(garage, gate_side)
    print(f"  CPU slots frame ({slot_side} px)        {median_ms(lambda: detector.raw_occupancy(slots)):5.0f} ms")
    print(f"  CPU plate read, car ({gate_side} px)   {median_ms(lambda: reader.read(gate)):5.0f} ms"
          f"  -> {reader.read(gate)[0]}")
    print(f"  CPU gate frame, no vehicle       {median_ms(lambda: reader.read(empty)):5.0f} ms")
    if new:
        watch = vision.GateWatch()
        watch.read(reader, empty, False, 0.0)
        print(f"  CPU gate frame, unchanged        {median_ms(lambda: watch.read(reader, empty, False, 1.0)):5.0f} ms")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--backend", type=Path, default=HERE, help="backend/ folder of the version to measure")
    parser.add_argument("--only", choices=("cpu", "slots", "entrance"), help="run one part")
    parser.add_argument("--path", choices=("storage", "direct"), help="run one path")
    parser.add_argument("--rounds", type=int, default=5)
    args = parser.parse_args()
    from scripts import train_slot_detector as lab  # photos and bays, always from this version

    if args.backend.resolve() != HERE:
        for name in ("vision", "rules", "db", "frames", "occupancy", "plates", "overhead_finder", "bay_finder"):
            sys.modules.pop(name, None)
        sys.path.insert(0, str(args.backend.resolve()))
        import vision

        vision.MODELS = lab.vision.MODELS
    else:
        import vision
    vision.log = lambda *_: None
    print(f"backend: {args.backend.resolve().name}")
    if args.only in (None, "cpu"):
        cpu_cost(vision, lab)
    paths = [args.path] if args.path else ["storage", "direct"] if hasattr(vision, "DIRECT") else ["storage"]
    for path in paths:
        for role in ("slots", "entrance"):
            if args.only in (None, role):
                for label, times in run(vision, lab, role, path, args.rounds):
                    print(f"  {path:<8} {label:<44} median {statistics.median(times):4.1f} s   "
                          f"(min {min(times):.1f}, max {max(times):.1f}, n={len(times)})", flush=True)


if __name__ == "__main__":
    main()
