"""SlotDetector: two vehicle models merged, occupancy by footprint overlap, and the real test images.

The logic tests need no models. The real-image tests use data/test_slots/ and models/*.pt,
which are git-ignored, so they skip themselves on a machine that does not have them.
"""

from pathlib import Path

import pytest

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")

from test_bay_finder import photograph

import vision  # imported after importorskip on purpose
from scripts import train_slot_detector as lab

W, H = 1000, 600


@pytest.fixture(autouse=True)
def default_slot_model(monkeypatch):
    """Always test the default detector, whatever SLOT_WEIGHTS says in backend/.env or an earlier test loaded."""
    monkeypatch.delenv("SLOT_WEIGHTS", raising=False)
    monkeypatch.setattr(vision, "_slot_yolo", None)


def rect(x0, y0, x1, y1):
    """A bay polygon in 0..1 coordinates from pixel corners (TL, TR, BR, BL)."""
    return [[x0 / W, y0 / H], [x1 / W, y0 / H], [x1 / W, y1 / H], [x0 / W, y1 / H]]


# Three bays stacked top to bottom, 100 px tall each.
BAYS = {"A1": rect(100, 100, 400, 200), "A2": rect(100, 200, 400, 300), "A3": rect(100, 300, 400, 400)}


def coco(x1, y1, x2, y2, conf=0.9):
    return {"model": "coco", "label": "car", "conf": conf, "box": [x1, y1, x2, y2],
            "corners": [[x1, y1], [x2, y1], [x2, y2], [x1, y2]]}


def obb(cx, cy, length, width, conf=0.8, angle=0.0):
    corners = cv2.boxPoints(((cx, cy), (length, width), angle)).tolist()
    xs, ys = [p[0] for p in corners], [p[1] for p in corners]
    return {"model": "obb", "label": "large vehicle", "conf": conf,
            "box": [min(xs), min(ys), max(xs), max(ys)], "corners": corners}


# ----------------------------------------------------------- occupancy ----
def test_overhead_car_marks_only_its_own_bay():
    seen = vision.assign_bays([obb(250, 250, 260, 80)], BAYS, W, H)
    assert seen == {"A1": False, "A2": True, "A3": False}


def test_angled_car_roof_does_not_bleed_into_the_bay_behind():
    # Box from y=165 to y=300: the roof reaches 35 px into A1, but the ground band sits in A2.
    car = coco(130, 165, 380, 300)
    seen = vision.assign_bays([car], BAYS, W, H)
    assert seen == {"A1": False, "A2": True, "A3": False}
    assert set(car["bays"]) == {"A2"}


def test_low_camera_measures_the_footprint_in_bay_depths():
    # Low garage camera: the bay looks 100 px deep but the car box is 220 px tall, mostly body above the ground.
    car = coco(120, 170, 380, 390)
    assert vision.assign_bays([car], BAYS, W, H) == {"A1": False, "A2": False, "A3": True}
    assert set(car["bays"]) == {"A3"}


def test_footprint_of_a_box_no_taller_than_its_bay_is_the_25_to_80_percent_band():
    for depth in (None, 100, 150):
        band = vision.footprint(coco(0, 0, 200, 100), depth)
        assert np.allclose(band, [[0, 25], [200, 25], [200, 80], [0, 80]])


def test_bay_depth_is_right_for_tilted_rows_and_any_corner_order():
    tilted = np.array([[0, 0], [100, 50], [100, 150], [0, 100]], np.float32)  # 100 px deep, 150 px tall outline
    assert vision._depth_in_frame(tilted) == pytest.approx(100)
    assert vision._depth_in_frame(tilted[::-1]) == pytest.approx(100)


def test_car_straddling_two_bays_marks_both():
    seen = vision.assign_bays([obb(250, 300, 260, 160)], BAYS, W, H)
    assert seen == {"A1": False, "A2": True, "A3": True}


def test_car_outside_every_bay_marks_nothing():
    assert not any(vision.assign_bays([coco(600, 100, 900, 300)], BAYS, W, H).values())


def test_bay_with_crossed_corners_still_sees_its_car():
    # Two corners dragged past each other in the editor: the bay is the area they span, never "always free".
    tl, tr, br, bl = BAYS["A2"]
    for corners in ([tl, br, tr, bl], [tl, tr, bl, br]):
        assert vision.assign_bays([obb(250, 250, 260, 80)], {"A2": corners}, W, H) == {"A2": True}
    flat = [tl, tr, tr, tl]  # no area at all: nothing can stand in it, and nothing breaks
    assert vision.assign_bays([coco(130, 210, 380, 300)], {"A2": flat, "A3": [tl] * 4}, W, H) == \
        {"A2": False, "A3": False}


def test_no_vehicles_means_all_free():
    assert vision.assign_bays([], BAYS, W, H) == {"A1": False, "A2": False, "A3": False}


# ----------------------------------------------------------- merging ----
def test_same_car_from_both_models_is_counted_once_keeping_the_more_confident():
    merged = vision.merge_vehicles([coco(120, 210, 390, 295, conf=0.6)], [obb(255, 250, 260, 80, conf=0.8)])
    assert len(merged) == 1 and merged[0]["model"] == "obb"
    merged = vision.merge_vehicles([coco(120, 210, 390, 295, conf=0.95)], [obb(255, 250, 260, 80, conf=0.5)])
    assert len(merged) == 1 and merged[0]["model"] == "coco"


def test_coco_blob_over_two_overhead_cars_is_dropped():
    two = [obb(250, 150, 260, 80), obb(250, 350, 260, 80)]
    merged = vision.merge_vehicles([coco(100, 100, 400, 400, conf=0.95)], two)
    assert merged == two


def test_different_cars_are_all_kept():
    merged = vision.merge_vehicles([coco(600, 100, 900, 300)], [obb(250, 250, 260, 80)])
    assert len(merged) == 2


# ------------------------------------------------- overhead input size ----
def test_overhead_input_size_follows_bay_size():
    big = {"A1": rect(100, 0, 600, 200)}  # a 500 px bay in a 1000 px frame -> cars look big
    small = {"A1": rect(100, 0, 200, 40)}  # a 100 px bay -> cars look small
    assert vision.overhead_imgsz(big, W, H) < vision.overhead_imgsz(small, W, H)
    assert vision.overhead_imgsz(big, W, H) % 32 == 0
    assert 192 <= vision.overhead_imgsz({"A1": rect(0, 0, 1000, 600)}, W, H) <= 1024
    assert vision.overhead_imgsz({}, W, H) == vision.OBB_IMGSZ


# ------------------------------------------ real test images (optional) ----
ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data" / "test_slots"
needs_models = pytest.mark.skipif(
    not ((ROOT / "models" / "yolo26n.pt").exists() and (ROOT / "models" / vision.OBB_WEIGHTS).exists()),
    reason="YOLO weights not present in models/")


def needs(*names):
    missing = [name for name in names if not (DATA / name).exists()]
    return pytest.mark.skipif(bool(missing), reason=f"not in data/test_slots: {', '.join(missing)}")


def load(name):
    return cv2.imread(str(DATA / name))


def occupied(detector, name):
    return sorted(bay for bay, taken in detector.raw_occupancy(load(name)).items() if taken)


# Painted corners measured by eye on empty_lot.png / three_cars.png (pixels): per row the left and right end of each
# of the 6 dividers, top to bottom. The outer rails are not quite parallel.
LOT_PAINT = {
    "A": [((203, 72), (618, 73)), ((197, 237), (617, 237)), ((190, 404), (616, 402)), ((185, 572), (616, 569)),
          ((178, 735), (615, 730)), ((173, 889), (615, 886))],
    "B": [((1083, 73), (1503, 73)), ((1084, 239), (1509, 237)), ((1086, 405), (1514, 403)),
          ((1087, 571), (1519, 570)), ((1088, 728), (1525, 729)), ((1089, 887), (1529, 887))],
}
LOT_CORNERS = {f"{row}{i + 1}": np.array([*paint[i], *paint[i + 1][::-1]], float)
               for row, paint in LOT_PAINT.items() for i in range(5)}
# The numbers painted in the garage run the other way: A1-A5 / B1-B5 count from the far end.
MALL_NUMBERS = dict(zip(LOT_CORNERS,
                        ["05", "04", "03", "02", "1", "10", "09", "08", "07", "06"]))


def corner_error(polygons, truth, width, height):
    """Largest corner distance in pixels; `truth` in pixels."""
    assert sorted(polygons) == sorted(truth)
    return max(np.linalg.norm(np.array(polygons[k]) * [width, height] - truth[k], axis=1).max() for k in truth)


def auto_detect(name):
    result = vision.detect_slot_polygons(load(name))
    assert result["ok"] is True, name
    return result["polygons"]


@needs("empty_lot.png")
def test_real_empty_lot_bays_match_the_painted_lines():
    assert corner_error(auto_detect("empty_lot.png"), LOT_CORNERS, 1672, 941) < 10


@needs("three_cars.png")
@needs_models
def test_real_parked_lot_bays_match_the_painted_lines():
    assert corner_error(auto_detect("three_cars.png"), LOT_CORNERS, 1672, 941) < 12


@needs("mall_empty.jpg")
def test_real_garage_bays_match_the_painted_lines():
    truth = {bay: np.array(lab.MALL_BAYS[number]) * [1344, 756] for bay, number in MALL_NUMBERS.items()}
    assert corner_error(auto_detect("mall_empty.jpg"), truth, 1344, 756) < 14


@needs("angled_three_cars.png")
@needs_models
def test_real_angled_view_bays_match_the_painted_lines():
    truth = {bay: np.array(corners) * [1672, 941] for bay, corners in lab.ANGLED_BAYS.items()}
    assert corner_error(auto_detect("angled_three_cars.png"), truth, 1672, 941) < 20


@needs("mall_five_cars.jpg")
@needs_models
def test_real_garage_with_the_end_lines_hidden_is_right_or_refused():
    # Today the cars in 04 and 10 hide the far end lines, so it refuses; a future version may only succeed correctly.
    result = vision.detect_slot_polygons(load("mall_five_cars.jpg"))
    if result["ok"]:
        truth = {bay: np.array(lab.MALL_BAYS[number]) * [1344, 756] for bay, number in MALL_NUMBERS.items()}
        assert corner_error(result["polygons"], truth, 1344, 756) < 20


@needs("empty_lot.png")
@pytest.mark.parametrize("angles", [(5, 3, 0), (15, -15, 0), (30, 25, -8), (45, 0, 0), (45, 35, 0), (50, -35, 8)],
                         ids=lambda a: "pitch{}_yaw{}_roll{}".format(*a))
def test_real_lot_seen_from_other_angles(angles, monkeypatch):
    monkeypatch.setattr(vision, "_vehicle_outlines", lambda frame: [])  # the lot is empty
    picture, truth = photograph(load("empty_lot.png"), LOT_CORNERS, *angles)
    result = vision.detect_slot_polygons(picture)
    assert result["ok"] is True
    assert corner_error(result["polygons"], truth, *picture.shape[1::-1]) < 9


@needs("mall_empty.jpg", "empty_lot.png")
def test_real_photos_that_do_not_show_the_whole_lot_are_refused():
    garage, lot = load("mall_empty.jpg"), load("empty_lot.png")
    for part in (garage[:378], garage[330:], garage[:, :640], lot[:, :800], lot[:740], lot[160:]):
        assert vision.detect_slot_polygons(part)["ok"] is False


@needs("empty_lot.png", "mall_empty.jpg")
@needs_models
def test_endpoint_on_real_photos_and_a_tilted_view():
    import time

    from fastapi.testclient import TestClient

    import main

    vision.detect_slot_vehicles(load("empty_lot.png"))  # load the models first, as the running slots worker does
    client = TestClient(main.app, base_url="http://127.0.0.1")
    tilted, _ = photograph(load("empty_lot.png"), LOT_CORNERS, 40, 20, 0)
    for picture in (load("empty_lot.png"), load("mall_empty.jpg"), tilted):
        files = {"file": ("lot.png", cv2.imencode(".png", picture)[1].tobytes(), "image/png")}
        started = time.perf_counter()
        res = client.post("/api/v1/auto-detect-slots", files=files)
        assert time.perf_counter() - started < 6  # the admin page waits 8 s; normally well under 1 s
        body = res.json()
        assert res.status_code == 200 and body["ok"] is True and len(body["polygons"]) == 10
        assert all(0 <= v <= 1 for polygon in body["polygons"].values() for corner in polygon for v in corner)
        assert all(cv2.isContourConvex(np.array(p, np.float32)) for p in body["polygons"].values())


@needs("empty_lot.png", "three_cars.png")
@needs_models
def test_real_images_report_exact_occupancy():
    detector = vision.SlotDetector(auto_detect("empty_lot.png"))
    assert occupied(detector, "empty_lot.png") == []
    assert occupied(detector, "three_cars.png") == ["A2", "A4", "B3"]
    assert len(detector.last_vehicles) == 3


@needs("mall_empty.jpg", "mall_five_cars.jpg")
@needs_models
def test_real_garage_auto_detected_bays_report_exact_occupancy():
    detector = vision.SlotDetector(auto_detect("mall_empty.jpg"))
    assert occupied(detector, "mall_empty.jpg") == []
    taken = occupied(detector, "mall_five_cars.jpg")
    assert sorted(MALL_NUMBERS[bay] for bay in taken) == ["02", "04", "06", "08", "10"]


@needs("angled_three_cars.png")
@needs_models
@pytest.mark.parametrize("source", ["by hand", "auto-detected"])
def test_real_angled_cctv_finds_all_three_cars(source):
    detector = vision.SlotDetector(lab.ANGLED_BAYS if source == "by hand" else auto_detect("angled_three_cars.png"))
    assert occupied(detector, "angled_three_cars.png") == ["A2", "A4", "B3"]
    assert len(detector.last_vehicles) == 3
    assert all(v["conf"] >= 0.5 for v in detector.last_vehicles)


@needs("mall_empty.jpg")
@needs_models
def test_real_empty_mall_garage_is_all_free():
    assert occupied(vision.SlotDetector(lab.MALL_BAYS), "mall_empty.jpg") == []


@needs("mall_five_cars.jpg")
@needs_models
def test_real_mall_garage_has_no_roof_spill():
    detector = vision.SlotDetector(lab.MALL_BAYS)
    assert occupied(detector, "mall_five_cars.jpg") == ["02", "04", "06", "08", "10"]
    assert len(detector.last_vehicles) == 5
    # Each car stands clearly in ONE bay: 02 does not lean into 03, nor 08 into 09.
    assert all(len(v["bays"]) == 1 and max(v["bays"].values()) >= 0.85 for v in detector.last_vehicles)


# ------------------------------------------- training script, SLOT_WEIGHTS ----
def test_augmented_labels_stay_inside_the_picture():
    image = np.full((756, 1344, 3), 128, np.uint8)
    rng = lab.random.Random(1)
    for _ in range(30):
        picture, boxes = lab.augment(image, list(lab.MALL_CARS.values()), rng)
        height, width = picture.shape[:2]
        assert all(0 <= x1 < x2 <= width and 0 <= y1 < y2 <= height for x1, y1, x2, y2 in boxes)
    assert lab.yolo_label([(0, 0, 50, 100)], 100, 100) == "2 0.250000 0.500000 0.500000 1.000000\n"


def test_slot_weights_is_opt_in_and_a_wrong_name_is_an_error(monkeypatch):
    monkeypatch.setattr(vision, "load_yolo", lambda: "live model")
    assert vision.load_slot_yolo() == "live model"
    monkeypatch.setenv("SLOT_WEIGHTS", "does_not_exist.pt")
    with pytest.raises(RuntimeError, match=r"does_not_exist\.pt was not found"):
        vision.load_slot_yolo()
