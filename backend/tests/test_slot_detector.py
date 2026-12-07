"""SlotDetector: two vehicle models merged, occupancy by footprint overlap, and the real test images.

The logic tests need no models. The real-image tests use data/test_slots/*.png and models/*.pt,
which are git-ignored, so they skip themselves on a machine that does not have them.
"""

from pathlib import Path

import pytest

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")

import vision  # imported after importorskip on purpose

W, H = 1000, 600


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
needs_images = pytest.mark.skipif(not (DATA / "empty_lot.png").exists(), reason="data/test_slots not present")
needs_models = pytest.mark.skipif(
    not ((ROOT / "models" / "yolo26n.pt").exists() and (ROOT / "models" / vision.OBB_WEIGHTS).exists()),
    reason="YOLO weights not present in models/")


def load(name):
    return cv2.imread(str(DATA / f"{name}.png"))


def assert_on_painted_lines(polys, w, h):
    # Painted dividers measured on the photo (pixels): rows A x 185-616, B x 1086-1518.
    dividers = [70, 238, 402, 569, 729, 887]
    for row, (x0, x1) in (("A", (185, 616)), ("B", (1086, 1518))):
        for pos in range(5):
            (tlx, tly), (trx, _), (_, bry), _ = [(x * w, y * h) for x, y in polys[f"{row}{pos + 1}"]]
            assert abs(tlx - x0) < 15 and abs(trx - x1) < 15
            assert abs(tly - dividers[pos]) < 12 and abs(bry - dividers[pos + 1]) < 12


@needs_images
def test_real_empty_lot_bays_match_the_painted_lines():
    result = vision.detect_slot_polygons(load("empty_lot"))
    assert result["ok"] is True
    assert_on_painted_lines(result["polygons"], *load("empty_lot").shape[1::-1])


@needs_images
def test_real_parked_lot_is_right_or_refused():
    # Today parked cars make the detector refuse (use an empty lot); a future version may succeed,
    # but it must then be right, never a wrong layout.
    result = vision.detect_slot_polygons(load("three_cars"))
    if result["ok"]:
        assert_on_painted_lines(result["polygons"], *load("three_cars").shape[1::-1])


@needs_images
def test_real_angled_view_falls_back_to_manual():
    assert vision.detect_slot_polygons(load("angled_three_cars"))["ok"] is False


@needs_images
@needs_models
def test_real_images_report_exact_occupancy():
    polys = vision.detect_slot_polygons(load("empty_lot"))["polygons"]
    detector = vision.SlotDetector(polys)
    assert not any(detector.raw_occupancy(load("empty_lot")).values())
    three = detector.raw_occupancy(load("three_cars"))
    assert sorted(k for k, v in three.items() if v) == ["A2", "A4", "B3"]
    assert len(detector.last_vehicles) == 3


@needs_images
@needs_models
def test_real_angled_cctv_finds_all_three_cars():
    # Bays placed by hand on the angled photo (what the operator drags in the admin editor).
    w, h = 1672, 941
    a = [((497, 87), (788, 120)), ((420, 168), (733, 210)), ((315, 305), (655, 352)),
         ((233, 425), (590, 470)), ((118, 600), (500, 665)), ((20, 738), (432, 810))]
    b = [((1190, 160), (1535, 195)), ((1155, 265), (1515, 310)), ((1110, 390), (1500, 437)),
         ((1060, 548), (1478, 612)), ((1012, 690), (1462, 772)), ((955, 857), (1450, 935))]
    polys = {}
    for row, lines in (("A", a), ("B", b)):
        for i in range(5):
            (tl, tr), (bl, br) = lines[i], lines[i + 1]
            polys[f"{row}{i + 1}"] = [[x / w, y / h] for x, y in (tl, tr, br, bl)]
    detector = vision.SlotDetector(polys)
    seen = detector.raw_occupancy(load("angled_three_cars"))
    assert sorted(k for k, v in seen.items() if v) == ["A2", "A4", "B3"]
    assert len(detector.last_vehicles) == 3
    assert all(v["conf"] >= 0.5 for v in detector.last_vehicles)
