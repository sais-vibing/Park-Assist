"""The fast path from a phone frame to the database: pushes, Storage fallback, batched writes, sign-in, skipping OCR.

No models and no Supabase: detectors are stubbed and HTTP goes to an in-memory transport.
"""

import threading
import time
from types import SimpleNamespace

import pytest

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")

import httpx
from fastapi.testclient import TestClient

import main
import rules
import vision
from db import ParkingStore

TOKEN = "aaa.bbb.ccc"
JPEG = "image/jpeg"


def picture(level=0):
    return np.full((90, 160, 3), level, np.uint8)


def jpeg(level=0):
    return cv2.imencode(".jpg", picture(level))[1].tobytes()


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    monkeypatch.setattr(vision, "DIRECT", vision.DirectFrames())
    monkeypatch.setattr(vision, "STATUS", {})
    for name in ("SLOTS_SOURCE", "ENTRANCE_SOURCE", "EXIT_SOURCE", "SLOT_OCCUPY_FRAMES", "SLOT_VACATE_FRAMES"):
        monkeypatch.delenv(name, raising=False)


# ------------------------------------------------------------ frame source ----
class Phone:
    """Supabase as the frame source sees it: one heartbeat row and one overwritten picture per role."""

    facility_id = "epcet"

    def __init__(self, live=True, frame=None, age=0.0):
        self.live, self.frame, self.age, self.beats_read, self.downloads = live, frame, age, 0, 0

    def camera_heartbeat(self, role):
        self.beats_read += 1
        return {"is_active": self.live, "last_seen_at": rules.to_utc_iso(rules.utc_now())}

    def fetch_live_frame(self, role, etag=None):
        self.downloads += 1
        tag = str(hash(self.frame))
        return (None, etag, 0.0) if etag == tag else (self.frame, tag, self.age)


def read_soon(source, seconds=1.0):
    """Storage looks run in the background: read() until a picture arrives or the time is up."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        frame = source.read()
        if frame is not None:
            return frame
        time.sleep(0.005)
    return None


@pytest.fixture(autouse=True)
def quick_looks(monkeypatch):
    monkeypatch.setattr(vision.FrameSource, "LOOK_EVERY", 0.01)


def test_storage_frame_is_used_once_and_without_a_heartbeat_lookup_each_time():
    phone = Phone(frame=jpeg(10))
    source = vision.FrameSource("slots", "mobile", phone)
    assert read_soon(source) is not None and source.via == "storage"
    assert read_soon(source, 0.2) is None  # unchanged: 304, no body
    phone.frame = jpeg(200)
    assert read_soon(source) is not None
    assert phone.beats_read == 1


def test_a_slow_old_answer_never_replaces_a_newer_picture():
    class SlowFirst(Phone):
        def fetch_live_frame(self, role, etag=None):
            self.downloads += 1
            if self.downloads == 1:  # asked first, answered last, with the older picture
                time.sleep(0.3)
                return jpeg(10), "old", 0.0
            return (None, etag, 0.0) if etag == "new" else (jpeg(200), "new", 0.0)

    source = vision.FrameSource("slots", "mobile", SlowFirst())
    assert read_soon(source).mean() > 150
    assert read_soon(source, 0.5) is None


def test_silent_phone_is_not_downloaded():
    phone = Phone(live=False, frame=jpeg())
    assert read_soon(vision.FrameSource("slots", "mobile", phone), 0.1) is None
    assert phone.downloads == 0


def test_old_storage_picture_is_never_taken_for_a_live_one():
    # A fresh heartbeat proves that the phone is alive, not that THIS file is new.
    source = vision.FrameSource("slots", "mobile", Phone(frame=jpeg(), age=11.0))
    assert read_soon(source, 0.2) is None and source.store.downloads > 0


def test_pushed_frame_wins_and_storage_takes_over_when_pushes_stop(monkeypatch):
    phone = Phone(frame=jpeg(10))
    source = vision.FrameSource("slots", "mobile", phone)
    vision.DIRECT.put("slots", jpeg(200))
    assert source.read().mean() > 150 and source.via == "direct"
    assert source.read() is None and phone.downloads == 0  # nothing newer pushed; Storage is not asked
    monkeypatch.setattr(vision.DirectFrames, "ACTIVE", -1.0)  # as if the last push was long ago
    assert read_soon(source).mean() < 50 and source.via == "storage"


def test_only_the_newest_push_is_kept():
    for level in (0, 100, 250):
        vision.DIRECT.put("exit", jpeg(level))
    source = vision.FrameSource("exit", "mobile", Phone())
    assert source.read().mean() > 240 and source.read() is None


def test_a_push_wakes_a_waiting_worker_at_once(monkeypatch):
    monkeypatch.setattr(vision, "PHONE_IDLE", 5.0)
    source = vision.FrameSource("slots", "mobile", Phone())
    threading.Timer(0.05, vision.DIRECT.put, ("slots", jpeg())).start()
    started = time.monotonic()
    source.pause(threading.Event(), time.time(), 1.0)
    assert time.monotonic() - started < 2.0


# ------------------------------------------------------------ slots worker ----
class SlotStore(Phone):
    def __init__(self):
        super().__init__(live=False)
        self.writes = []

    def slot_polygons(self):
        return {"A1": [[0, 0], [0.5, 0], [0.5, 1], [0, 1]], "A2": [[0.5, 0], [1, 0], [1, 1], [0.5, 1]]}

    def set_slot_statuses(self, statuses):
        self.writes.append(dict(statuses))

    def detect_request(self):
        return None


def test_slots_worker_writes_changed_bays_once_and_together(monkeypatch):
    monkeypatch.setattr(vision, "load_slot_yolo", lambda: None)
    monkeypatch.setattr(vision, "overhead_available", lambda: True)
    # A bright frame has a car in A1, a dark one is an empty lot.
    monkeypatch.setattr(vision.SlotDetector, "raw_occupancy",
                        lambda self, frame: {"A1": bool(frame.mean() > 100), "A2": False})
    store, stop = SlotStore(), threading.Event()
    worker = threading.Thread(target=vision.run_slots, args=(store, stop))
    worker.start()
    try:
        for i in range(16):  # 8 empty frames, then 8 with a car, one every 0.1 s
            vision.DIRECT.put("slots", jpeg((0 if i < 8 else 200) + i))
            time.sleep(0.1)
        time.sleep(0.1)
    finally:
        stop.set()
        worker.join(timeout=10)
    assert not worker.is_alive()
    assert store.writes == [{"A1": "available", "A2": "available"}, {"A1": "occupied"}]
    assert vision.STATUS["slots"]["via"] == "direct"


def test_thresholds_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("SLOT_OCCUPY_FRAMES", "4")
    monkeypatch.setenv("SLOT_VACATE_FRAMES", "lots")  # not a number: default
    debouncer = vision.SlotDetector({}).debouncer
    assert (debouncer.occupy_frames, debouncer.vacate_frames) == (4, 3)


# ------------------------------------------------------------- gate frames ----
class Reader:
    def __init__(self, vehicle=True):
        self.vehicle, self.saw_vehicle, self.ocr_runs = vehicle, False, 0

    def read(self, frame, need_vehicle=False):
        self.saw_vehicle = self.vehicle
        if need_vehicle and not self.vehicle:
            return None
        self.ocr_runs += 1
        return ("KA05MN1234", 0.9, b"")


def test_unchanged_picture_is_not_read_again_unless_a_vote_is_open():
    watch, reader = vision.GateWatch(), Reader()
    assert watch.read(reader, picture(50), False, 0.0)[0] is True
    assert watch.read(reader, picture(52), False, 0.4) == (False, None)  # camera noise only
    assert watch.read(reader, picture(52), True, 0.8)[0] is True  # a vote needs its 3 reads
    assert watch.read(reader, picture(120), False, 1.2)[0] is True  # something moved
    assert watch.read(reader, picture(120), False, 3.3)[0] is True  # looked at again after 2 s anyway
    assert reader.ocr_runs == 4


def test_plate_held_up_without_a_car_is_still_read():
    watch, reader = vision.GateWatch(), Reader(vehicle=False)
    assert watch.read(reader, picture(0), False, 0.0)[1] is not None
    assert watch.read(reader, picture(90), False, 0.3) == (False, None)  # no vehicle: at most every 0.6 s
    assert watch.read(reader, picture(90), False, 0.7)[1] is not None  # not lost: the same picture is read now


def test_whole_frame_fallback_accepts_only_a_valid_plate(monkeypatch):
    frame = np.zeros((400, 400, 3), np.uint8)
    monkeypatch.setattr(vision, "detect_vehicles", lambda _: [[0, 0, 100, 100]])
    for whole, expected in ((("KA05MN1234", 0.9, b""), "KA05MN1234"), (("MALL ENTRANCE", 0.9, b""), None)):
        monkeypatch.setattr(vision.PlateReader, "_read_region",
                            lambda self, region, whole=whole: whole if region is frame else None)
        found = vision.PlateReader().read(frame)
        assert (found and found[0]) == expected


def test_signs_are_not_plates():
    assert vision.choose_plate([("MALL ENTRANCE", 0.95, None)]) is None
    assert vision.choose_plate([("APO4.AK385O", 0.8, None)]) is not None  # a misread plate still goes to review
    two_lines = [("PARK ASSIST", 0.99, None), ("KA05MN", 0.9, None), ("1234", 0.8, None)]
    assert vision.choose_plate(two_lines)[0] == "KA05MN 1234"


# ------------------------------------------------------- Supabase requests ----
def store_with(handler):
    store = ParkingStore(client=SimpleNamespace(), facility_id="epcet")
    store._http = httpx.Client(base_url="https://db.test", headers={"apikey": "k"},
                               transport=httpx.MockTransport(handler))
    return store


def test_frame_download_bypasses_the_cdn_and_skips_unchanged_pictures(monkeypatch):
    ticks = iter(range(100))  # the Windows clock can stand still between two instant fake downloads
    monkeypatch.setattr("db.time.time_ns", lambda: next(ticks))
    requests = []

    def handler(request):
        requests.append(request)
        if request.headers.get("if-none-match") == '"v1"':
            return httpx.Response(304)
        return httpx.Response(200, content=b"jpg", headers={
            "etag": '"v1"', "last-modified": "Fri, 25 Dec 2026 08:00:00 GMT", "date": "Fri, 25 Dec 2026 08:00:07 GMT"})

    store = store_with(handler)
    assert store.fetch_live_frame("slots") == (b"jpg", '"v1"', 7.0)
    assert store.fetch_live_frame("slots", '"v1"') == (None, '"v1"', 0.0)
    assert {r.url.path for r in requests} == {"/storage/v1/object/authenticated/live-frames/epcet/slots.jpg"}
    assert requests[0].url.params["t"] != requests[1].url.params["t"]  # never the same URL twice


def test_changed_bays_go_out_in_one_upsert():
    calls = []

    class Table:
        def upsert(self, rows, on_conflict):
            calls.append((rows, on_conflict))
            return SimpleNamespace(execute=lambda: None)

    store = ParkingStore(client=SimpleNamespace(table=lambda name: Table()), facility_id="epcet")
    store._slot_place = {s: {"id": s, "facility_id": "epcet", "row_label": s[0], "position": int(s[1])}
                         for s in ("A1", "B2")}
    store.set_slot_statuses({"A1": "occupied", "B2": "available", "Z9": "occupied"})
    store.set_slot_statuses({})
    assert calls == [([
        {"id": "A1", "facility_id": "epcet", "row_label": "A", "position": 1, "status": "occupied"},
        {"id": "B2", "facility_id": "epcet", "row_label": "B", "position": 2, "status": "available"}], "id")]


@pytest.mark.parametrize(("status", "user", "allowed"), [
    (200, {"role": "authenticated"}, True), (200, {"role": "authenticated", "is_anonymous": True}, False),
    (200, {"role": "anon"}, False), (403, {}, False)])
def test_operator_check_asks_supabase_once(status, user, allowed):
    calls = []
    store = store_with(lambda request: calls.append(request) or httpx.Response(status, json=user))
    assert [store.is_operator(TOKEN) for _ in range(3)] == [allowed] * 3
    assert len(calls) == 1 and calls[0].headers["authorization"] == f"Bearer {TOKEN}"
    assert store.is_operator("not-a-jwt") is False and len(calls) == 1


# --------------------------------------------------------- ingest endpoint ----
@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(main, "_store", SimpleNamespace(is_operator=lambda token: token == TOKEN, ping=lambda: True))
    return TestClient(main.app, base_url="http://127.0.0.1")


def push(client, role="slots", body=None, token=TOKEN, **headers):
    return client.post(f"/api/v1/ingest/{role}", content=jpeg() if body is None else body,
                       headers={"Content-Type": JPEG, "Authorization": f"Bearer {token}", **headers})


@pytest.mark.parametrize("role", vision.ROLES)
def test_ingest_hands_the_frame_to_that_worker(client, role):
    assert push(client, role).status_code == 202
    assert vision.DIRECT.newest(role).jpeg == jpeg()
    assert all(vision.DIRECT.newest(other) is None for other in vision.ROLES if other != role)


def test_ingest_refuses_everything_else(client, monkeypatch):
    assert client.post("/api/v1/ingest/slots", content=jpeg()).status_code == 401
    assert push(client, token="x.y.z").status_code == 403
    assert push(client, role="roof").status_code == 404
    assert push(client, body=b"<html>").status_code == 415
    assert push(client, body=jpeg() + b"0" * main.MAX_FRAME_BYTES).status_code == 413
    monkeypatch.setenv("SLOTS_SOURCE", "0")
    assert push(client).status_code == 409  # this backend watches the bays with its own webcam
    assert vision.DIRECT.newest("slots") is None


def test_ingest_does_not_guess_when_sign_in_cannot_be_checked(client, monkeypatch):
    def unreachable(_token):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(main._store, "is_operator", unreachable)
    assert push(client).status_code == 503


def test_tunnel_reaches_only_the_ingest_endpoint(client):
    assert client.get("/health").status_code == 200
    through_tunnel = {"Host": "demo.trycloudflare.com", "CF-Connecting-IP": "203.0.113.9"}
    for path in ("/health", "/docs", "/openapi.json"):
        assert client.get(path, headers=through_tunnel).status_code == 404
    commit = client.post("/api/v1/test-frame/entrance?commit=true", files={"file": ("a.jpg", jpeg(), JPEG)},
                         headers={"X-Forwarded-For": "203.0.113.9"})
    assert commit.status_code == 404
    assert push(client, **through_tunnel).status_code == 202


def test_browser_preflight_is_allowed_for_the_admin_site_only(monkeypatch):
    monkeypatch.delenv("ADMIN_ORIGIN", raising=False)
    monkeypatch.setattr(main.app, "user_middleware", list(main.app.user_middleware))
    monkeypatch.setattr(main.app, "middleware_stack", None)
    main.allow_admin_site()
    client = TestClient(main.app, base_url="https://demo.trycloudflare.com")

    def preflight(origin):
        return client.options("/api/v1/ingest/slots", headers={
            "Origin": origin, "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type"})

    ok = preflight("https://park-assist-admin.vercel.app")
    assert ok.status_code == 200 and ok.headers["access-control-allow-origin"] == "https://park-assist-admin.vercel.app"
    assert preflight("https://evil.example").status_code == 400
