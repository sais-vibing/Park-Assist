"""Auto-detect slots: OpenCV line detector, the storage-trigger handler and the API endpoint.

No models and no Supabase: synthetic images and a fake store only.
"""

import json

import pytest

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")

import vision  # imported after importorskip on purpose

# Ground truth used to draw the synthetic lot (fractions of the frame).
A_X, B_X = (0.08, 0.42), (0.58, 0.92)
Y_LEVELS = [0.06 + i * 0.176 for i in range(6)]  # 6 divider lines -> 5 bays per row


def draw_lot(width=1280, height=720, thickness=6, lane=True, cars=True, noise=8, seed=1):
    """Top-down 2 x 5 facing lot: dark asphalt, white painted dividers, a back line per row."""
    rng = np.random.default_rng(seed)
    img = np.full((height, width, 3), 62, np.uint8)
    img = np.clip(img.astype(int) + rng.normal(0, noise, img.shape), 0, 255).astype(np.uint8)
    white = (235, 235, 235)
    def px(fraction, size):
        return round(fraction * size)

    for (x0, x1), back in ((A_X, A_X[0]), (B_X, B_X[1])):
        for y in Y_LEVELS:
            cv2.line(img, (px(x0, width), px(y, height)), (px(x1, width), px(y, height)), white, thickness)
        cv2.line(img, (px(back, width), px(Y_LEVELS[0], height)), (px(back, width), px(Y_LEVELS[-1], height)),
                 white, thickness)
    if lane:  # dashed centre line: clutter the detector must ignore
        for y in range(0, height, 60):
            cv2.line(img, (width // 2, y), (width // 2, y + 30), (200, 200, 200), 4)
    if cars:  # two parked "cars" (grey blocks with dark windows) on top of the paint
        for (x0, x1), slot in ((A_X, 1), (B_X, 3)):
            y0, y1 = Y_LEVELS[slot], Y_LEVELS[slot + 1]
            p1 = (px(x0 + 0.06, width), px(y0 + 0.03, height))
            p2 = (px(x1 - 0.06, width), px(y1 - 0.03, height))
            cv2.rectangle(img, p1, p2, (120, 120, 130), -1)
            cv2.rectangle(img, (p1[0] + 30, p1[1] + 10), (p1[0] + 70, p2[1] - 10), (30, 30, 35), -1)
    return img


def expected(slot_id):
    x0, x1 = A_X if slot_id[0] == "A" else B_X
    pos = int(slot_id[1])
    y0, y1 = Y_LEVELS[pos - 1], Y_LEVELS[pos]
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


ALL_IDS = [f"{r}{p}" for r in "AB" for p in range(1, 6)]


@pytest.mark.parametrize("size", [(1280, 720), (720, 1280)], ids=["landscape", "portrait-phone"])
def test_detects_all_ten_bays_on_a_clean_lot(size):
    result = vision.detect_slot_polygons(draw_lot(*size))
    assert result["ok"] is True, result
    polys = result["polygons"]
    assert sorted(polys) == sorted(ALL_IDS)
    for slot_id in ALL_IDS:
        got, want = polys[slot_id], expected(slot_id)
        assert len(got) == 4
        for (gx, gy), (wx, wy) in zip(got, want):  # TL, TR, BR, BL, same order as the admin grid
            assert abs(gx - wx) < 0.02 and abs(gy - wy) < 0.02, (slot_id, got, want)
            assert 0.0 <= gx <= 1.0 and 0.0 <= gy <= 1.0


def test_rows_and_positions_are_ordered():
    polys = vision.detect_slot_polygons(draw_lot())["polygons"]
    assert all(polys[f"A{p}"][1][0] < polys[f"B{p}"][0][0] for p in range(1, 6))  # A left of B
    for row in "AB":
        tops = [polys[f"{row}{p}"][0][1] for p in range(1, 6)]
        assert tops == sorted(tops)  # 1 at the top, 5 at the bottom


def test_works_in_dim_light():
    dim = (draw_lot().astype(np.float32) * 0.45).astype(np.uint8)
    assert vision.detect_slot_polygons(dim)["ok"] is True


FALLBACK = {"ok": False, "reason": "Could not detect clear bay lines — use manual grid or drag corners"}


def test_blank_frame_falls_back():
    assert vision.detect_slot_polygons(np.full((720, 1280, 3), 90, np.uint8)) == FALLBACK


def test_noise_falls_back():
    rng = np.random.default_rng(7)
    noisy = rng.integers(0, 256, (720, 1280, 3), dtype=np.uint8)
    assert vision.detect_slot_polygons(noisy) == FALLBACK


def test_partial_lot_falls_back():
    img = np.full((720, 1280, 3), 62, np.uint8)
    for y in (100, 230, 360):  # only three lines on one side: not a 2 x 5 layout
        cv2.line(img, (100, y), (540, y), (235, 235, 235), 6)
    assert vision.detect_slot_polygons(img) == FALLBACK


def test_bad_input_falls_back():
    assert vision.detect_slot_polygons(None) == FALLBACK
    for shape in ((20, 20, 3), (720, 1280), (720, 1280, 1), (64, 5000, 3), (5000, 64, 3)):
        assert vision.detect_slot_polygons(np.zeros(shape, np.uint8)) == FALLBACK


# ------------------------------------------------- storage trigger handler ----
class FakeStore:
    facility_id = "epcet"

    def __init__(self, request=None, frame=None):
        self.request, self.frame = request, frame
        self.cleared, self.saved = 0, None

    def detect_request(self):
        return self.request

    def clear_detect_request(self):
        self.cleared += 1
        self.request = None

    def download_live_frame(self, role):
        assert role == "slots"
        return self.frame

    def set_slot_polygons(self, polygons):
        self.saved = polygons


def jpeg(img):
    return cv2.imencode(".jpg", img)[1].tobytes()


def no_frame():
    """A phone that uploads to Storage: the worker has no picture of its own."""


def make_request():
    return json.dumps({"requested_at": "2026-12-07T10:00:00Z"}).encode()


def test_trigger_detects_saves_and_clears_once():
    store = FakeStore(make_request(), jpeg(draw_lot()))
    detector = vision.SlotDetector({})
    state = {}
    result = vision.handle_detect_request(store, detector, no_frame, state)
    assert result["ok"] is True
    assert sorted(store.saved) == sorted(ALL_IDS)
    assert detector.polygons == store.saved  # the worker uses the new bays straight away
    assert store.cleared == 1
    assert vision.handle_detect_request(store, detector, no_frame, state) is None  # nothing pending now


def test_trigger_failure_writes_nothing_but_clears():
    store = FakeStore(make_request(), jpeg(np.full((720, 1280, 3), 90, np.uint8)))
    result = vision.handle_detect_request(store, vision.SlotDetector({}), no_frame, {})
    assert result["ok"] is False and result["reason"] == FALLBACK["reason"]
    assert store.saved is None and store.cleared == 1


def test_trigger_with_bad_json_is_dropped():
    store = FakeStore(b"not json", jpeg(draw_lot()))
    assert vision.handle_detect_request(store, vision.SlotDetector({}), no_frame, {})["ok"] is False
    assert store.saved is None and store.cleared == 1


def test_same_trigger_is_not_processed_twice_if_delete_fails():
    class StuckStore(FakeStore):
        def clear_detect_request(self):
            self.cleared += 1  # delete "fails": the file stays

    store = StuckStore(make_request(), jpeg(draw_lot()))
    state = {}
    assert vision.handle_detect_request(store, vision.SlotDetector({}), no_frame, state)["ok"] is True
    store.saved = None
    assert vision.handle_detect_request(store, vision.SlotDetector({}), no_frame, state) is None
    assert store.saved is None


def test_request_is_still_answered_when_its_file_cannot_be_deleted():
    class OfflineDelete(FakeStore):
        def clear_detect_request(self):
            raise OSError("network blip")

    store = OfflineDelete(make_request(), jpeg(draw_lot()))
    state = {}
    assert vision.handle_detect_request(store, vision.SlotDetector({}), no_frame, state)["ok"] is True
    assert sorted(store.saved) == sorted(ALL_IDS)
    assert vision.handle_detect_request(store, vision.SlotDetector({}), no_frame, state) is None  # not again


def test_local_camera_uses_its_own_frame():
    store = FakeStore(make_request(), frame=None)  # slots.jpg must not be needed
    result = vision.handle_detect_request(store, vision.SlotDetector({}), draw_lot, {})
    assert result["ok"] is True and result["frame"] == "local camera"


# ----------------------------------------------------------- API endpoint ----
def test_endpoint_dry_run_with_uploaded_image():
    from fastapi.testclient import TestClient

    import main

    client = TestClient(main.app, base_url="http://127.0.0.1")
    res = client.post("/api/v1/auto-detect-slots", files={"file": ("lot.jpg", jpeg(draw_lot()), "image/jpeg")})
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True and body["committed"] is False and len(body["polygons"]) == 10


@pytest.mark.parametrize("data", [b"hello", b"", jpeg(np.zeros((90, 160, 3), np.uint8))[:60]],
                         ids=["text", "empty", "cut off"])
def test_endpoints_reject_unreadable_images(data):
    from fastapi.testclient import TestClient

    import main

    client = TestClient(main.app, base_url="http://127.0.0.1")
    for path in ("/api/v1/auto-detect-slots", "/api/v1/test-frame/slots"):
        assert client.post(path, files={"file": ("x.jpg", data, "image/jpeg")}).status_code == 400
