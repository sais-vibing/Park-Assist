"""Which bay does a vehicle stand in? Pure geometry on boxes and bay polygons: no model, no camera, no database.

    merge_vehicles   one entry per real car from the two YOLO models
    footprint        the part of a vehicle that stands on the ground
    assign_bays      bay -> occupied, by how much of a footprint lies in it

A vehicle is a dict: model ('coco' | 'obb'), label, conf, box [x1, y1, x2, y2], corners [[x, y] x4], all in pixels.
Bay polygons are {slot_id: [[x, y] x4]} in 0..1 fractions of the frame.
"""

from __future__ import annotations

import math


# ============================================================== vehicles ====
def _iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def _inside(point, box) -> bool:
    return box[0] <= point[0] <= box[2] and box[1] <= point[1] <= box[3]


def merge_vehicles(coco: list[dict], overhead: list[dict]) -> list[dict]:
    """One entry per real vehicle from both models.

    A COCO box and an overhead box are the same car when they overlap (IoU >= 0.3) or the overhead
    box's centre lies inside the COCO box; the more confident one is kept. A COCO box that contains
    the centres of TWO OR MORE overhead cars is a merged blob (seen on straight-down views) and is dropped.
    """
    centres = [((v["box"][0] + v["box"][2]) / 2, (v["box"][1] + v["box"][3]) / 2) for v in overhead]
    kept = list(overhead)
    for car in coco:
        inside = [i for i, c in enumerate(centres) if _inside(c, car["box"])]
        if len(inside) >= 2:
            continue
        twins = [i for i, o in enumerate(overhead) if i in inside or _iou(car["box"], o["box"]) >= 0.3]
        if not twins:
            kept.append(car)
            continue
        best = max(twins, key=lambda i: overhead[i]["conf"])
        if car["conf"] > overhead[best]["conf"] and overhead[best] in kept:
            kept[kept.index(overhead[best])] = car
    return kept


OBB_IMGSZ = 320  # warm-up / fallback size; the real size comes from overhead_imgsz()
OBB_BAY_PX = 80  # DOTA vehicles are small: scale the frame so one bay is about this long for the model


def overhead_imgsz(polygons: dict[str, list], width: int, height: int) -> int:
    """Model input size that shows one bay about OBB_BAY_PX long.

    Why: DOTA aerial cars are only ~20-90 px. A close overhead camera makes a car ~350 px wide, and at
    640-1280 px input the model saw the cars as nothing (and the paint as 'harbor'). Measured on the
    test lot: 192-384 px input found all 3 cars at 0.65-0.85, 448+ found none. The bay size from the
    operator's polygons tells us how big a car is in this camera, so the size follows the camera.
    """
    sides = []
    for poly in polygons.values():
        pts = [(x * width, y * height) for x, y in poly]
        sides.append(max(math.dist(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts))))
    if not sides:
        return OBB_IMGSZ
    bay = sorted(sides)[len(sides) // 2]
    size = max(width, height) * OBB_BAY_PX / max(bay, 1.0)
    return int(min(1024, max(192, round(size / 32) * 32)))


# ============================================================= footprint ====
# The ground band of an angled-camera COCO box, measured UP from the box bottom in bay depths (see footprint).
FOOT_FAR, FOOT_NEAR = 0.75, 0.20


def footprint(vehicle: dict, bay_depth: float | None = None) -> list[list[float]]:
    """The part of a vehicle that actually stands in its bay, as a convex polygon in pixels.

    Overhead (OBB) box: the rotated box IS the footprint. COCO box from an angled camera: a band near the
    bottom of the box. The roof and windscreen (top of the box) lie over the bay BEHIND the car, and the
    lowest edge can touch the bay IN FRONT.

    Why the band is measured in bay depths and not in box heights: the lower the camera, the flatter the bays
    look and the more of the box is car body standing up from the ground. On the angled lot a box is ~1.2 bays
    tall, in the mall garage 1.4-2.5 bays; a fixed 25-80 % band put the mall cars in 02 and 04 into 03 and 05.
    A box no taller than its bay gets exactly that 25-80 % band.
    """
    if vehicle["model"] == "obb":
        return vehicle["corners"]
    x1, y1, x2, y2 = vehicle["box"]
    depth = min(y2 - y1, bay_depth or y2 - y1)
    top, bottom = y2 - FOOT_FAR * depth, y2 - FOOT_NEAR * depth
    return [[x1, top], [x2, top], [x2, bottom], [x1, bottom]]


def _depth_in_frame(bay) -> float:
    """How tall a bay looks: the length of the vertical line through its middle (right for tilted rows too)."""
    middle = float(bay[:, 0].mean())
    ys = []
    for (xa, ya), (xb, yb) in zip(bay.tolist(), [*bay[1:].tolist(), bay[0].tolist()]):
        if xa != xb and min(xa, xb) <= middle <= max(xa, xb):
            ys.append(ya + (yb - ya) * (middle - xa) / (xb - xa))
    return max(ys) - min(ys) if ys else 0.0


def _bay_outline(polygon: list, width: int, height: int):
    """A bay in pixels, always convex. Corners dragged across each other in the editor still mean the area they span.

    Why: OpenCV's overlap of a crossed polygon is 0, so a taken bay would have been shown as free.
    """
    import cv2
    import numpy as np

    corners = np.array([[x * width, y * height] for x, y in polygon], np.float32)
    return corners if cv2.isContourConvex(corners) else cv2.convexHull(corners).reshape(-1, 2)


def bay_overlaps(vehicle: dict, polygons: dict[str, list], width: int, height: int) -> dict[str, float]:
    """Fraction of the vehicle's footprint that falls inside each bay (0..1)."""
    import cv2
    import numpy as np

    bays = {k: _bay_outline(polygon, width, height) for k, polygon in polygons.items()}

    def shares(foot) -> dict[str, float]:
        foot = np.array(foot, np.float32)
        area = float(cv2.contourArea(foot))
        if area <= 0:
            return {}
        inside = {k: float(cv2.intersectConvexConvex(foot, bay)[0]) / area for k, bay in bays.items()}
        return {k: share for k, share in inside.items() if share > 0}

    if vehicle["model"] == "obb":
        return shares(footprint(vehicle))
    # The bay under the lower half of the box tells how deep a bay looks at that distance from the camera.
    x1, y1, x2, y2 = vehicle["box"]
    middle = (y1 + y2) / 2
    near = shares([[x1, middle], [x2, middle], [x2, y2], [x1, y2]])
    depth = _depth_in_frame(bays[max(near, key=near.get)]) if near else None
    return shares(footprint(vehicle, depth))


MIN_BAY_SHARE = 0.25  # a vehicle claims its best bay only with at least this share of its footprint
STRADDLE_SHARE = 0.4  # ...and a second bay too when it really stands half in it (bad parking)


def assign_bays(vehicles: list[dict], polygons: dict[str, list], width: int, height: int) -> dict[str, bool]:
    """Bay -> occupied, by footprint overlap (not a single point), one car normally = one bay."""
    seen = {slot_id: False for slot_id in polygons}
    for vehicle in vehicles:
        shares = bay_overlaps(vehicle, polygons, width, height)
        vehicle["bays"] = {k: round(v, 2) for k, v in sorted(shares.items(), key=lambda kv: -kv[1]) if v >= 0.05}
        if not shares:
            continue
        best = max(shares, key=shares.get)
        if shares[best] >= MIN_BAY_SHARE:
            seen[best] = True
        for slot_id, share in shares.items():
            if share >= STRADDLE_SHARE:
                seen[slot_id] = True
    return seen


# =============================================================== logging ====
def describe_vehicles(vehicles: list[dict]) -> str:
    """'obb 0.83 A2, coco 0.91 B3' for the terminal."""
    return ", ".join(f"{v['model']} {v['conf']:.2f} {next(iter(v.get('bays') or {}), '-')}" for v in vehicles) or "-"


def describe_timings(timings: dict) -> str:
    """'CPU coco 41 ms + obb 17 ms @320 = 58 ms'."""
    parts = [f"coco {timings.get('coco_ms', 0):.0f} ms"]
    if "obb_ms" in timings:
        parts.append(f"obb {timings['obb_ms']:.0f} ms @{timings.get('obb_imgsz')}")
    total = timings.get("coco_ms", 0) + timings.get("obb_ms", 0)
    return f"CPU {' + '.join(parts)} = {total:.0f} ms"
