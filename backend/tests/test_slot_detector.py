"""SlotDetector: two vehicle models merged, occupancy by footprint overlap, and the real test images.

The logic tests need no models. The real-image tests use data/test_slots/ and models/*.pt,
which are git-ignored, so they skip themselves on a machine that does not have them.
"""

from pathlib import Path

import pytest

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")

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


def assert_on_painted_lines(polys, w, h):
    # Painted dividers measured on the photo (pixels): rows A x 185-616, B x 1086-1518.
    dividers = [70, 238, 402, 569, 729, 887]
    for row, (x0, x1) in (("A", (185, 616)), ("B", (1086, 1518))):
        for pos in range(5):
            (tlx, tly), (trx, _), (_, bry), _ = [(x * w, y * h) for x, y in polys[f"{row}{pos + 1}"]]
            assert abs(tlx - x0) < 15 and abs(trx - x1) < 15
            assert abs(tly - dividers[pos]) < 12 and abs(bry - dividers[pos + 1]) < 12


@needs("empty_lot.png")
def test_real_empty_lot_bays_match_the_painted_lines():
    result = vision.detect_slot_polygons(load("empty_lot.png"))
    assert result["ok"] is True
    assert_on_painted_lines(result["polygons"], *load("empty_lot.png").shape[1::-1])


@needs("three_cars.png")
def test_real_parked_lot_is_right_or_refused():
    # Today parked cars make the detector refuse (use an empty lot); a future version may succeed,
    # but it must then be right, never a wrong layout.
    result = vision.detect_slot_polygons(load("three_cars.png"))
    if result["ok"]:
        assert_on_painted_lines(result["polygons"], *load("three_cars.png").shape[1::-1])


@needs("angled_three_cars.png")
def test_real_angled_view_falls_back_to_manual():
    assert vision.detect_slot_polygons(load("angled_three_cars.png"))["ok"] is False


@needs("empty_lot.png", "three_cars.png")
@needs_models
def test_real_images_report_exact_occupancy():
    detector = vision.SlotDetector(vision.detect_slot_polygons(load("empty_lot.png"))["polygons"])
    assert occupied(detector, "empty_lot.png") == []
    assert occupied(detector, "three_cars.png") == ["A2", "A4", "B3"]
    assert len(detector.last_vehicles) == 3


@needs("angled_three_cars.png")
@needs_models
def test_real_angled_cctv_finds_all_three_cars():
    detector = vision.SlotDetector(lab.ANGLED_BAYS)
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
