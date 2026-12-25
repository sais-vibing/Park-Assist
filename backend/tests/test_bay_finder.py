"""Auto-detect from any camera angle: synthetic tilted lots, look-alikes that must be refused, and the fast path.

No models, no photos and no Supabase: every picture is drawn here and the true bay corners are known exactly.
"""

import pytest

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")

import bay_finder  # imported after importorskip on purpose
import vision

WHITE, YELLOW = (235, 235, 235), (40, 200, 235)
ROW_X = {"A": (150, 520), "B": (820, 1190)}
SIZE = (1344, 756)
IDS = [f"{row}{pos}" for row in "AB" for pos in range(1, 6)]


@pytest.fixture(autouse=True)
def no_models(monkeypatch):
    """These tests are about geometry: never load (or download) a vehicle model."""
    monkeypatch.setattr(vision, "_vehicle_outlines", lambda frame: [])


def asphalt(brightness=62, seed=1):
    noise = np.random.default_rng(seed).normal(0, 6, (SIZE[1], SIZE[0], 3))
    return np.clip(brightness + noise, 0, 255).astype(np.uint8)


def draw_lot(bays=5, rows="AB", colour=WHITE):
    """A flat 2 x 5 lot with painted rails, and its true corners {bay: TL, TR, BR, BL}."""
    img, corners = asphalt(), {}
    ys = np.linspace(60, 700, bays + 1).round().astype(int).tolist()
    for row in rows:
        x0, x1 = ROW_X[row]
        for y in ys:
            cv2.line(img, (x0, y), (x1, y), colour, 7)
        for x in (x0, x1):
            cv2.line(img, (x, ys[0]), (x, ys[-1]), colour, 7)
        for pos in range(bays):
            top, bottom = ys[pos], ys[pos + 1]
            corners[f"{row}{pos + 1}"] = np.array([[x0, top], [x1, top], [x1, bottom], [x0, bottom]], float)
    return img, corners


def camera(corners, pitch, yaw, roll, width, height, zoom=0.92):
    """Homography of a pinhole camera over a flat picture: yaw turns the lot, pitch tips the camera, roll tilts it."""
    p, y, r = np.radians([-pitch, yaw, roll])

    def turn(a):
        return np.array([[np.cos(a), -np.sin(a), 0], [np.sin(a), np.cos(a), 0], [0, 0, 1]])

    tip = np.array([[1, 0, 0], [0, np.cos(p), -np.sin(p)], [0, np.sin(p), np.cos(p)]])
    rotation, side = turn(r) @ tip @ turn(y), max(width, height)
    H = np.diag([1.1 * side, 1.1 * side, 1]) @ np.column_stack([rotation[:, 0], rotation[:, 1], [0, 0, 1.35 * side]]) \
        @ np.array([[1, 0, -width / 2], [0, 1, -height / 2], [0, 0, 1]])
    seen = cv2.perspectiveTransform(np.concatenate(list(corners.values()))[None], H)[0]
    low, high = seen.min(0), seen.max(0)
    scale = zoom * min(np.array(SIZE) / (high - low))  # keep the whole lot in the picture
    shift = np.array(SIZE) / 2 - scale * (low + high) / 2
    return np.array([[scale, 0, shift[0]], [0, scale, shift[1]], [0, 0, 1]]) @ H


def photograph(img, corners, *angles):
    H = camera(corners, *angles, img.shape[1], img.shape[0])
    picture = cv2.warpPerspective(img, H, SIZE, borderValue=(62, 62, 62))
    return picture, {k: cv2.perspectiveTransform(v[None], H)[0] for k, v in corners.items()}


def worst_error(polygons, truth, width=SIZE[0], height=SIZE[1]):
    """Largest corner distance in pixels over all bays."""
    assert sorted(polygons) == sorted(truth)
    return max(np.linalg.norm(np.array(polygons[k]) * [width, height] - truth[k], axis=1).max() for k in truth)


ANGLES = [(0, 0, 0), (5, 0, 0), (0, 6, 0), (15, -15, 0), (30, 25, 0), (45, 0, 0), (55, 0, -8), (45, 35, 0),
          (45, -35, 8), (0, 35, 0), (0, -35, -8), (30, -20, 12)]


@pytest.mark.parametrize("angles", ANGLES, ids=lambda a: "pitch{}_yaw{}_roll{}".format(*a))
def test_finds_every_bay_from_any_angle(angles):
    picture, truth = photograph(*draw_lot(), *angles)
    result = vision.detect_slot_polygons(picture)
    assert result["ok"] is True
    assert worst_error(result["polygons"], truth) < 7
    for polygon in result["polygons"].values():
        assert np.array(polygon).shape == (4, 2) and all(0 <= v <= 1 for corner in polygon for v in corner)
        assert cv2.isContourConvex(np.array(polygon, np.float32))


def test_yellow_paint_and_a_small_compressed_frame():
    picture, truth = photograph(*draw_lot(colour=YELLOW), 45, 20, 0)
    small = cv2.resize(picture, (640, 360), interpolation=cv2.INTER_AREA)
    frame = cv2.imdecode(cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 65])[1], cv2.IMREAD_COLOR)
    result = vision.detect_slot_polygons(frame)
    assert result["ok"] is True
    assert worst_error(result["polygons"], truth) < 9


def park(picture, truth, bay, over=0.35):
    """A bright car on `bay` that also covers the divider in front of it. Returns its outline."""
    tl, tr, br, bl = truth[bay]
    outline = np.array([tl + 0.2 * (bl - tl), tr + 0.2 * (br - tr), br + over * (br - tr), bl + over * (bl - tl)])
    middle = outline.mean(0)
    outline = middle + (outline - middle) * [1.06, 1.0]  # a little wider than the bay: hides the whole divider
    cv2.fillConvexPoly(picture, outline.astype(np.int32), (150, 150, 155))
    return outline.tolist()


def test_infers_a_divider_hidden_by_a_parked_car(monkeypatch):
    picture, truth = photograph(*draw_lot(), 40, 0, 0)
    car = park(picture, truth, "A3")
    monkeypatch.setattr(vision, "_vehicle_outlines", lambda frame: [car])
    result = vision.detect_slot_polygons(picture)
    assert result["ok"] is True
    assert worst_error(result["polygons"], truth) < 12


def test_a_hidden_end_divider_is_refused_not_guessed(monkeypatch):
    picture, truth = photograph(*draw_lot(), 40, 0, 0)
    car = park(picture, truth, "A5")
    monkeypatch.setattr(vision, "_vehicle_outlines", lambda frame: [car])
    assert vision.detect_slot_polygons(picture)["ok"] is False


def test_bays_that_leave_the_picture_stop_at_its_border():
    img, corners = draw_lot()
    H = camera(corners, 45, 0, 0, *SIZE, zoom=1.12)
    picture = cv2.warpPerspective(img, H, SIZE, borderValue=(62, 62, 62))
    H = np.array([[1, 0, 0], [0, 1, -20], [0, 0, 1]], float) @ H
    picture = cv2.warpPerspective(img, H, SIZE, borderValue=(62, 62, 62))
    truth = {k: cv2.perspectiveTransform(v[None], H)[0] for k, v in corners.items()}
    assert min(q[:, 0].min() for q in truth.values()) < -10  # the drawing really is cut off
    result = vision.detect_slot_polygons(picture)
    assert result["ok"] is True
    got = {k: np.array(v) * SIZE for k, v in result["polygons"].items()}
    for bay, want in truth.items():
        inside = (want >= 0).all(1) & (want <= SIZE).all(1)
        assert np.linalg.norm(got[bay] - want, axis=1)[inside].max() < 7
        assert (got[bay] >= 0).all() and (got[bay] <= SIZE).all()


# ------------------------------------------------------------ look-alikes ----
def grid_of_tiles():
    img = asphalt(120)
    for y in range(0, SIZE[1], 63):
        cv2.line(img, (0, y), (SIZE[0], y), WHITE, 4)
    for x in range(0, SIZE[0], 96):
        cv2.line(img, (x, 0), (x, SIZE[1]), WHITE, 4)
    return img


def windows():
    img = asphalt(150)
    for x in range(60, 1200, 210):
        for y in range(40, 700, 180):
            cv2.rectangle(img, (x, y), (x + 170, y + 140), (60, 50, 45), -1)
            cv2.rectangle(img, (x, y), (x + 170, y + 140), WHITE, 6)
            cv2.line(img, (x + 85, y), (x + 85, y + 140), WHITE, 5)
    return img


def crosswalk():
    img = asphalt(70)
    for x in range(100, 1200, 115):
        cv2.rectangle(img, (x, 250), (x + 60, 520), WHITE, -1)
    return img


def road():
    img = asphalt()
    for x in (200, 1140):
        cv2.line(img, (x, 0), (x, SIZE[1]), WHITE, 9)
    for y in range(0, SIZE[1], 100):
        cv2.line(img, (670, y), (670, y + 50), WHITE, 9)
    return img


def scribbles():
    img, rng = asphalt(70), np.random.default_rng(5)
    for x0, y0, x1, y1 in rng.integers(0, [*SIZE, *SIZE], (80, 4)).tolist():
        cv2.line(img, (x0, y0), (x1, y1), WHITE, 6)
    return img


def dividers_across_the_lane():
    img, _ = draw_lot()
    for y in np.linspace(60, 700, 6).round().astype(int).tolist():
        cv2.line(img, (150, y), (1190, y), WHITE, 7)
    return img


LOOK_ALIKES = {
    "one row": lambda: draw_lot(rows="A")[0], "2x3": lambda: draw_lot(3)[0], "2x4": lambda: draw_lot(4)[0],
    "2x6": lambda: draw_lot(6)[0], "2x7": lambda: draw_lot(7)[0], "tiles": grid_of_tiles, "windows": windows,
    "crosswalk": crosswalk, "road": road, "scribbles": scribbles, "no lane": dividers_across_the_lane,
}


@pytest.mark.parametrize("tilted", [False, True], ids=["flat", "tilted"])
@pytest.mark.parametrize("name", LOOK_ALIKES)
def test_pictures_without_a_2x5_lot_are_refused(name, tilted):
    img = LOOK_ALIKES[name]()
    if tilted:
        w, h = SIZE
        corners = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
        seen = np.float32([[0.25 * w, 0.12 * h], [0.85 * w, 0.06 * h], [w, 0.97 * h], [0, 0.9 * h]])
        img = cv2.warpPerspective(img, cv2.getPerspectiveTransform(corners, seen), SIZE, borderValue=(62, 62, 62))
    assert bay_finder.find_bays(img) is None


# ------------------------------------------------------- fast path, wiring ----
def test_straight_down_lot_stays_on_the_fast_path(monkeypatch):
    def never(*args):
        raise AssertionError("the perspective search must not run for a clean overhead view")

    monkeypatch.setattr(bay_finder, "find_bays", never)
    img, truth = draw_lot()
    assert worst_error(vision.detect_slot_polygons(img)["polygons"], truth) < 7


def test_vehicle_model_trouble_does_not_stop_auto_detect(monkeypatch):
    monkeypatch.undo()  # the real _vehicle_outlines, with a broken model behind it
    monkeypatch.setattr(vision, "_yolo", object())

    def broken(frame):
        raise RuntimeError("no model")

    monkeypatch.setattr(vision, "detect_slot_vehicles", broken)
    picture, truth = photograph(*draw_lot(), 45, 20, 0)
    assert worst_error(vision.detect_slot_polygons(picture)["polygons"], truth) < 7


def test_missing_weights_are_not_downloaded_for_auto_detect(monkeypatch, tmp_path):
    monkeypatch.undo()
    monkeypatch.setattr(vision, "_yolo", None)
    monkeypatch.setattr(vision, "MODELS", tmp_path)
    monkeypatch.setattr(vision, "detect_slot_vehicles", lambda frame: pytest.fail("would load a model"))
    assert vision._vehicle_outlines(np.zeros((90, 160, 3), np.uint8)) == []


def test_endpoint_reads_a_tilted_view():
    from fastapi.testclient import TestClient

    import main

    picture, truth = photograph(*draw_lot(), 45, 25, 0)
    client = TestClient(main.app, base_url="http://127.0.0.1")
    files = {"file": ("tilted.jpg", cv2.imencode(".jpg", picture)[1].tobytes(), "image/jpeg")}
    res = client.post("/api/v1/auto-detect-slots", files=files)
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True and body["committed"] is False
    assert sorted(body["polygons"]) == sorted(IDS) and worst_error(body["polygons"], truth) < 7
