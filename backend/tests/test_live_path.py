"""The fast path from a phone frame to the database: pushes, Storage fallback, batched writes, sign-in, skipping OCR.

No models and no Supabase: detectors are stubbed and HTTP goes to an in-memory transport.
"""

import threading
import time
from datetime import timedelta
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
        self.silent_for = 0.0  # seconds since the last heartbeat
        self.lookup_error = None

    def camera_heartbeat(self, role):
        self.beats_read += 1
        if self.lookup_error:
            raise self.lookup_error
        seen = rules.utc_now() - timedelta(seconds=self.silent_for)
        return {"is_active": self.live, "last_seen_at": rules.to_utc_iso(seen)}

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
        self.writes, self.resets, self.unknown = [], [], set()

    def unknown_slots(self):
        return set(self.unknown)

    def reset_slots(self, beat):
        self.resets.append(beat["is_active"])
        return ["A1", "A2"]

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


# ----------------------------------------- slot camera goes offline ----
class Bench:
    """The slots worker's loop body, stepped by hand: no thread, no model; every bay is seen as free."""

    def __init__(self, monkeypatch, spec="mobile", **store):
        monkeypatch.setattr(vision.FrameSource, "HEARTBEAT_POLL", 0.0)
        monkeypatch.setattr(vision.FrameSource, "QUIET", 0.0)
        monkeypatch.setattr(vision.SlotDetector, "raw_occupancy",
                            lambda self, frame: dict.fromkeys(self.polygons, False))
        vision._status("slots", frames=0)
        self.store = SlotStore()
        vars(self.store).update(store)
        self.source = vision.FrameSource("slots", spec, self.store)
        self.detector = vision.SlotDetector(self.store.slot_polygons())
        self.written, self.clock, self.now = {}, {"frame": 0.0}, 0.0

    def step(self, times=1):
        for _ in range(times):
            self.now += 0.5
            vision._slots_step(self.store, self.source, self.detector, SimpleNamespace(frame_seen=lambda: None),
                               self.written, self.clock, self.now)

    def stream(self, monkeypatch, level=0):
        """Four pushed frames (enough to call a bay free), then the pushes stop."""
        monkeypatch.setattr(vision.DirectFrames, "ACTIVE", 60.0)
        for i in range(4):
            vision.DIRECT.put("slots", jpeg(level + 10 * i))
            self.step()
        monkeypatch.setattr(vision.DirectFrames, "ACTIVE", -1.0)


FREE = {"A1": "available", "A2": "available"}


def test_silent_slot_camera_resets_the_bays_exactly_once_and_again_next_time(monkeypatch):
    bench = Bench(monkeypatch, live=True)
    bench.stream(monkeypatch)
    bench.step(3)
    assert bench.store.writes == [FREE] and bench.store.resets == []  # heartbeat still fresh
    bench.store.silent_for = 11.0
    bench.step(5)
    assert bench.store.resets == [True] and bench.written == {}
    bench.store.silent_for = 0.0
    bench.stream(monkeypatch, level=100)
    assert bench.store.writes == [FREE, FREE]  # back again: every bay is written again
    bench.store.silent_for = 11.0
    bench.step(5)
    assert bench.store.resets == [True, True]


def test_pressing_stop_is_noticed_as_a_stop(monkeypatch):
    bench = Bench(monkeypatch, live=True)
    bench.stream(monkeypatch)
    bench.store.live = False
    bench.step(5)
    assert bench.store.resets == [False] and bench.written == {}


def test_a_camera_that_was_never_live_resets_nothing(monkeypatch):
    # Bays set by hand while testing without a camera survive a backend restart.
    bench = Bench(monkeypatch, live=True, silent_for=500.0)
    bench.step(5)
    assert bench.store.beats_read and bench.store.resets == []


def test_a_failed_heartbeat_lookup_is_not_an_offline_camera(monkeypatch):
    bench = Bench(monkeypatch, live=True)
    bench.stream(monkeypatch)
    bench.store.lookup_error = httpx.ConnectError("offline")
    bench.step(5)
    assert bench.store.resets == [] and bench.written == FREE


def test_a_failed_reset_is_tried_again(monkeypatch):
    bench = Bench(monkeypatch, live=True)
    bench.stream(monkeypatch)
    bench.store.silent_for = 11.0
    works = bench.store.reset_slots
    bench.store.reset_slots = lambda beat: (_ for _ in ()).throw(httpx.ConnectError("offline"))
    with pytest.raises(httpx.ConnectError):
        bench.step()
    bench.store.reset_slots = works
    bench.step(3)
    assert bench.store.resets == [True]


def test_unplugged_webcam_resets_the_bays_once(monkeypatch):
    camera = SimpleNamespace(latest=lambda: (picture(), camera.seq), seq=0)
    monkeypatch.setattr(vision._LocalCamera, "get", lambda index: camera)
    bench = Bench(monkeypatch, spec="1", live=True)
    for camera.seq in range(1, 5):
        bench.step()
    bench.store.silent_for = 11.0
    bench.step()
    assert bench.store.writes == [FREE] and bench.store.resets == []  # the last frame is only just gone
    bench.source._frame_at -= 11.0
    bench.step(5)
    assert bench.store.resets == [True]


def test_quick_stop_and_start_writes_the_bays_again():
    # The dashboard reset the bays, but the camera was back before the worker saw it go.
    store, written = SlotStore(), dict(FREE)
    store.unknown = {"A1"}
    seen = vision._rewrite_unknown(store, written, set())
    assert written == FREE  # one look proves nothing: a last frame may still be on its way
    vision._rewrite_unknown(store, written, seen)
    assert written == {"A2": "available"}
    assert vision._rewrite_unknown(store, {}, {"A2"}) == set()  # nothing written, nothing to ask


def test_webcam_is_closed_only_after_its_last_read(monkeypatch):
    class Device:
        reading, closed_while_reading, closed = False, False, 0

        def isOpened(self):
            return True

        def read(self):
            self.reading = True
            time.sleep(0.3)  # longer than the fixed 0.2 s that release() used to wait
            self.reading = False
            return True, picture()

        def release(self):
            self.closed_while_reading |= self.reading
            self.closed += 1

    device = Device()
    monkeypatch.setattr(cv2, "VideoCapture", lambda *args: device)
    first, second = (vision.FrameSource(role, "7", SlotStore()) for role in ("slots", "exit"))  # one shared device
    time.sleep(0.05)
    first.close()
    assert device.closed == 0  # the other role still uses it
    second.close()
    assert device.closed == 1 and not device.closed_while_reading


def test_a_mistyped_camera_source_says_what_is_wrong():
    with pytest.raises(ValueError, match="SLOTS_SOURCE must be 'mobile' or a camera number, not 'phone'"):
        vision.FrameSource("slots", "phone", SlotStore())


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


def test_gate_error_disappears_from_health_after_a_good_frame(monkeypatch):
    monkeypatch.setattr(vision, "load_yolo", lambda: None)
    monkeypatch.setattr(vision, "load_ocr", lambda: None)
    monkeypatch.setattr(vision.PlateReader, "read", lambda self, frame, need_vehicle=False: None)
    store, stop = SlotStore(), threading.Event()
    store.process_entry = lambda *args, **kwargs: None
    worker = threading.Thread(target=vision.run_gate, args=("entrance", store, stop))
    worker.start()
    try:
        time.sleep(0.1)
        vision._report_error("entrance", "network blip")
        assert vision.STATUS["entrance"]["error"] == "network blip"
        vision.DIRECT.put("entrance", jpeg(80))
        time.sleep(0.3)
    finally:
        stop.set()
        worker.join(timeout=10)
    assert vision.STATUS["entrance"]["frames"] == 1 and vision.STATUS["entrance"]["error"] is None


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


def test_a_damaged_polygon_does_not_stop_the_other_bays():
    good = [[0, 0], [0.5, 0], [0.5, 1], [0, 1]]
    damaged = (None, [], {"x": 1}, [[0, 0], [1, 1]], [[0, 0, 0]] * 4, [None] * 4, [["a", "b"]] * 4,
               [[0, 0], [1, 0], [1, float("nan")], [0, 1]])
    rows = [{"id": f"B{i}", "facility_id": "epcet", "row_label": "B", "position": i, "polygon": polygon}
            for i, polygon in enumerate((good, *damaged))]
    store = ParkingStore(client=SimpleNamespace(table=lambda name: SlotsTable(rows)), facility_id="epcet")
    assert store.slot_polygons() == {"B0": good}


class SlotsTable:
    """Records one PostgREST request; answers with `data`."""

    def __init__(self, data):
        self.data, self.calls = data, []

    def __getattr__(self, name):
        def call(*args, **kwargs):
            self.calls.append((name, *args))
            return SimpleNamespace(data=self.data) if name == "execute" else self
        return call


def reset(beat, written_at=None):
    """The filters of the one request reset_slots() sends (None: no request)."""
    table = SlotsTable([{"id": "B1", "updated_at": written_at}, {"id": "A1"}])
    store = ParkingStore(client=SimpleNamespace(table=lambda name: table), facility_id="epcet")
    if written_at:
        store._slot_place = {"B1": {"id": "B1"}}
        store.set_slot_statuses({"B1": "occupied"})
        table.calls.clear()
    bays = store.reset_slots(beat)
    if not table.calls:
        return None
    assert bays == ["A1", "B1"] and [c[0] for c in table.calls].count("execute") == 1
    assert table.calls[:3] == [("update", {"status": "unknown"}), ("eq", "facility_id", "epcet"),
                               ("neq", "status", "unknown")]
    return table.calls[3]


def test_reset_leaves_bays_set_by_hand_after_the_camera_was_gone():
    seen = "2026-12-25T08:00:00.5+00:00"
    silent, stopped = ({"is_active": active, "last_seen_at": seen} for active in (True, False))
    assert reset(silent) == ("lte", "updated_at", "2026-12-25T08:00:10.500000+00:00")
    # Stopped by hand: the dashboard did the reset. Only our own late write is taken back.
    assert reset(stopped) is None
    late = "2026-12-25T08:00:01.250000+00:00"
    assert reset(stopped, written_at=late) == ("lte", "updated_at", late)
    later = "2026-12-25T08:00:30+00:00"  # frames kept coming although the heartbeats failed
    assert reset(silent, written_at=later) == ("lte", "updated_at", later)


@pytest.mark.parametrize(("status", "user", "allowed"), [
    (200, {"role": "authenticated"}, True), (200, {"role": "authenticated", "is_anonymous": True}, False),
    (200, {"role": "anon"}, False), (403, {}, False)])
def test_operator_check_asks_supabase_once(status, user, allowed):
    calls = []
    store = store_with(lambda request: calls.append(request) or httpx.Response(status, json=user))
    assert [store.is_operator(TOKEN) for _ in range(3)] == [allowed] * 3
    assert len(calls) == 1 and calls[0].headers["authorization"] == f"Bearer {TOKEN}"
    assert store.is_operator("not-a-jwt") is False and len(calls) == 1


def test_a_busy_supabase_is_not_remembered_as_a_refusal():
    answers = iter([httpx.Response(429), httpx.Response(200, json={"role": "authenticated"})])
    store = store_with(lambda request: next(answers))
    with pytest.raises(httpx.HTTPStatusError):
        store.is_operator(TOKEN)
    assert store.is_operator(TOKEN) is True


def test_close_ends_the_frame_connection_and_can_be_called_twice():
    store = store_with(lambda request: httpx.Response(304))
    web = store._http
    store.close()
    store.close()
    assert web.is_closed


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


@pytest.mark.parametrize("trouble", [httpx.ConnectError("offline"), ValueError("not JSON")], ids=["offline", "html"])
def test_ingest_does_not_guess_when_sign_in_cannot_be_checked(client, monkeypatch, trouble):
    def unreachable(_token):
        raise trouble

    monkeypatch.setattr(main._store, "is_operator", unreachable)
    assert push(client).status_code == 503


def test_slow_picture_tests_do_not_hold_up_the_live_frames(client, monkeypatch):
    # A test picture takes seconds (YOLO, OCR). Frames pushed meanwhile must still be answered at once.
    started, finish = threading.Event(), threading.Event()

    def slow(self, frame):
        started.set()
        finish.wait(3)
        return {}

    monkeypatch.setattr(vision.SlotDetector, "raw_occupancy", slow)
    main._store.slot_polygons = dict
    with client:  # one event loop for both requests, as in uvicorn
        test = threading.Thread(target=client.post, args=("/api/v1/test-frame/slots",),
                                kwargs={"files": {"file": ("a.jpg", jpeg(), JPEG)}})
        test.start()
        assert started.wait(5)
        asked = time.monotonic()
        assert push(client).status_code == 202
        waited = time.monotonic() - asked
        finish.set()
        test.join()
    assert waited < 1.5


def test_only_the_ingest_endpoint_answers_from_outside(client):
    assert client.get("/health").status_code == 200
    from_outside = {"Host": "backend.example.com", "CF-Connecting-IP": "203.0.113.9"}
    for path in ("/health", "/docs", "/openapi.json"):
        assert client.get(path, headers=from_outside).status_code == 404
    commit = client.post("/api/v1/test-frame/entrance?commit=true", files={"file": ("a.jpg", jpeg(), JPEG)},
                         headers={"X-Forwarded-For": "203.0.113.9"})
    assert commit.status_code == 404
    assert push(client, **from_outside).status_code == 202


def test_browser_preflight_is_allowed_for_the_admin_site_only(monkeypatch):
    monkeypatch.delenv("ADMIN_ORIGIN", raising=False)
    monkeypatch.setattr(main.app, "user_middleware", list(main.app.user_middleware))
    monkeypatch.setattr(main.app, "middleware_stack", None)
    main.allow_admin_site()
    client = TestClient(main.app, base_url="https://backend.example.com")

    def preflight(origin):
        return client.options("/api/v1/ingest/slots", headers={
            "Origin": origin, "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type"})

    ok = preflight("https://park-assist-admin.vercel.app")
    assert ok.status_code == 200 and ok.headers["access-control-allow-origin"] == "https://park-assist-admin.vercel.app"
    assert preflight("https://evil.example").status_code == 400
