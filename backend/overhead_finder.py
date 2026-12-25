"""Find the 2 x 5 painted bays when the camera looks straight down: dividers horizontal, row edges vertical.

This is the fast path (about 0.05 s) of detect_slot_polygons() in vision.py. Any other camera angle, and every
answer that does not follow the paint (follows_paint), goes to the perspective search in bay_finder.py.

    _line_segments   painted lines, sorted into horizontal and vertical ones
    _split_columns   left (A) and right (B) row of bays, at the driving lane
    _column_levels   the 6 dividers of one row and its left and right edge
"""

from __future__ import annotations

import itertools

import cv2
import numpy as np

BAYS_PER_ROW = 5
ROWS = ("A", "B")  # A = left column, B = right column; bay 1 at the top, 5 at the bottom


def _paint_mask(gray):
    """Bright, thin painted lines: white top-hat (removes uneven lighting) + Otsu threshold."""
    h, w = gray.shape
    k = max(15, (min(h, w) // 25) | 1)  # wider than a painted line, narrower than a bay
    tophat = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, cv2.getStructuringElement(cv2.MORPH_RECT, (k, k)))
    if int(tophat.max()) < 40:  # nothing clearly brighter than its surroundings
        return None
    _, mask = cv2.threshold(tophat, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    return mask


def _line_segments(frame_bgr):
    """HoughLinesP on (paint mask AND Canny edges): returns (horizontal, vertical) segment lists."""
    h, w = frame_bgr.shape[:2]
    gray = cv2.GaussianBlur(cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY), (5, 5), 0)
    mask = _paint_mask(gray)
    if mask is None:
        return [], []
    edges = cv2.Canny(gray, 50, 150)
    # Why AND: Canny alone also fires on cars, shadows and kerbs; the mask alone on bright glare.
    # A painted line is both bright and edged, so keep edge pixels on (or next to) bright paint.
    lines_img = cv2.bitwise_and(cv2.dilate(edges, np.ones((5, 5), np.uint8)), mask)
    min_len = int(0.06 * min(h, w))
    # Small gap allowance: a divider must not be bridged across the asphalt to white kerb stripes.
    found = cv2.HoughLinesP(lines_img, 1, np.pi / 180, threshold=40, minLineLength=min_len,
                            maxLineGap=max(4, int(0.006 * max(h, w))))
    horizontal, vertical = [], []
    for x1, y1, x2, y2 in (found.reshape(-1, 4).tolist() if found is not None else []):
        angle = abs(np.degrees(np.arctan2(y2 - y1, x2 - x1))) % 180
        if angle <= 20 or angle >= 160:
            horizontal.append((min(x1, x2), y1 if x1 <= x2 else y2, max(x1, x2), y2 if x1 <= x2 else y1))
        elif 70 <= angle <= 110:
            vertical.append((x1, y1, x2, y2))
    return horizontal, vertical


def _split_columns(horizontal, width: int):
    """Split horizontal segments into the left (A) and right (B) bay columns at the widest x gap."""
    centers = sorted(((s[0] + s[2]) / 2, s) for s in horizontal)
    if len(centers) < 2 * (BAYS_PER_ROW + 1):
        return None
    gaps = [(centers[i + 1][0] - centers[i][0], i) for i in range(len(centers) - 1)]
    gap, i = max(gaps)
    if gap < 0.05 * width:  # no clear driving lane between two rows of bays
        return None
    return [s for _, s in centers[: i + 1]], [s for _, s in centers[i + 1:]]


def _column_levels(segments, height: int):
    """Group one column's horizontal segments into divider lines; return 6 fitted lines or None.

    Each line is (slope, intercept) of y = slope * x + intercept, so a slightly tilted camera works.
    """
    mid = float(np.median([(s[0] + s[2]) / 2 for s in segments]))
    tol = 0.012 * height  # the two edges of one painted line; small, so a car outline next to it stays apart

    def y_at_mid(s):
        x1, y1, x2, y2 = s
        return y1 if x2 == x1 else y1 + (y2 - y1) * (mid - x1) / (x2 - x1)

    clusters: list[list] = []
    for s in sorted(segments, key=y_at_mid):
        if clusters and abs(y_at_mid(s) - y_at_mid(clusters[-1][0])) <= tol:  # vs the seed: no chaining
            clusters[-1].append(s)
        else:
            clusters.append([s])

    def coverage(c, lo: float, hi: float) -> float:
        """Painted length inside [lo, hi]: worn paint breaks one divider into several segments."""
        covered, end = 0.0, lo
        for x1, _, x2, _ in sorted(c):
            x1, x2 = max(x1, end), min(x2, hi)
            if x2 > x1:
                covered, end = covered + x2 - x1, x2
        return covered

    # Column edges from whole dividers (each cluster's full extent), not single segments: worn paint
    # makes segments short, while trees and kerb stripes beside a row add short segments further out.
    extents = [(min(s[0] for s in c), max(s[2] for s in c)) for c in clusters]
    solid = [e for c, e in zip(clusters, extents) if e[1] > e[0] and coverage(c, *e) >= 0.6 * (e[1] - e[0])]
    if len(solid) < BAYS_PER_ROW + 1:
        return None
    long_span = float(np.percentile([e[1] - e[0] for e in solid], 75))
    full = [e for e in solid if e[1] - e[0] >= 0.7 * long_span]
    x_left = float(np.median([e[0] for e in full]))
    x_right = float(np.median([e[1] for e in full]))
    col_width = x_right - x_left
    if col_width <= 0:
        return None
    # A divider runs from one row edge to the other; a car outline stops short of at least one end.
    reach = 0.1 * col_width
    strong = [c for c, (start, end) in zip(clusters, extents)
              if coverage(c, x_left, x_right) >= 0.6 * col_width
              and start <= x_left + reach and end >= x_right - reach]
    if not BAYS_PER_ROW + 1 <= len(strong) <= 14:
        return None
    lines, starts, ends = [], [], []
    for c in strong:
        px = np.array([x for s in c for x in (s[0], s[2])], float)
        py = np.array([y for s in c for y in (s[1], s[3])], float)
        slope, intercept = np.polyfit(px, py, 1) if np.ptp(px) > 1 else (0.0, float(py.mean()))
        lines.append((float(slope), float(intercept)))
        starts.append(min(s[0] for s in c))
        ends.append(max(s[2] for s in c))
    order = sorted(range(len(lines)), key=lambda i: lines[i][0] * mid + lines[i][1])
    ys = [lines[i][0] * mid + lines[i][1] for i in order]
    # Pick the 6 lines that form the widest, most evenly spaced ladder (extra lines: a kerb, a car roof).
    best_key, best = None, None
    for combo in itertools.combinations(range(len(order)), BAYS_PER_ROW + 1):
        gaps = np.diff([ys[i] for i in combo])
        if gaps.min() < 0.04 * height:  # tiny "bays" are not a real layout
            continue
        cv = float(gaps.std() / gaps.mean())
        if cv > 0.2:  # uneven spacing is not a row of identical bays
            continue
        key = (round((ys[combo[-1]] - ys[combo[0]]) / (0.02 * height)), -cv)
        if best_key is None or key > best_key:
            best_key, best = key, [order[i] for i in combo]
    if best is None:
        return None
    # A painted row is a rectangle: its dividers start and end at the same x. On an angled camera the
    # dividers shift sideways row by row, and an axis-aligned answer would be wrong, so refuse it.
    if np.ptp([starts[i] for i in best]) > 0.15 * col_width or np.ptp([ends[i] for i in best]) > 0.15 * col_width:
        return None
    return [lines[i] for i in best], x_left, x_right


def _snap_x(x: float, vertical, tol: float, min_len: float) -> float:
    """Move a column edge onto a long painted vertical row boundary when one is right there.

    Only long, nearby segments count: trees and kerb stripes beside a row give many short ones.
    """
    xs = [(s[0] + s[2]) / 2 for s in vertical
          if abs(s[3] - s[1]) >= min_len and abs((s[0] + s[2]) / 2 - x) <= tol]
    return float(sorted(xs)[len(xs) // 2]) if len(xs) >= 2 else x


def _is_convex(poly) -> bool:
    pts = np.array(poly, np.float32)
    return bool(cv2.isContourConvex(pts)) and cv2.contourArea(pts) > 0


def follows_paint(frame_bgr, polygons: dict[str, list]) -> bool:
    """Do upright polygons follow the paint? Every divider must; a row edge must too, unless it is not painted at all.

    Why: the fast path gives a row ONE left and ONE right x, so on a slightly turned camera the rails cut across it.
    """
    h, w = frame_bgr.shape[:2]
    mask = _paint_mask(cv2.GaussianBlur(cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY), (5, 5), 0))
    if mask is None:
        return False
    slack = 2 * max(1, round(0.0015 * max(h, w))) + 1
    mask = cv2.dilate(mask, np.ones((slack, slack), np.uint8))
    around = cv2.dilate(mask, np.ones((1, round(0.05 * w) | 1), np.uint8))  # is there a rail close by at all?

    def share(start, stop, mask=mask) -> float:
        points = np.linspace(start, stop, 62)[1:-1] * [w - 1, h - 1]
        x, y = points.round().astype(int).T
        return float((mask[y, x] > 0).mean())

    for row in ROWS:
        bays = [polygons[f"{row}{pos + 1}"] for pos in range(BAYS_PER_ROW)]
        dividers = [share(bay[0], bay[1]) for bay in bays] + [share(bays[-1][3], bays[-1][2])]
        rails = [(bays[0][0], bays[-1][3]), (bays[0][1], bays[-1][2])]
        if min(dividers) < 0.75 or any(share(*rail) < 0.9 and share(*rail, around) > 0.5 for rail in rails):
            return False
    return True


def find_bays(frame_bgr) -> dict[str, list] | None:
    """{'A1': [TL, TR, BR, BL], ...} in 0..1 fractions of the frame, or None when this is not a clean 2 x 5 layout."""
    h, w = frame_bgr.shape[:2]
    horizontal, vertical = _line_segments(frame_bgr)
    columns = _split_columns(horizontal, w)
    if columns is None:
        return None
    polygons: dict[str, list] = {}
    edges_x = []
    for row, segments in zip(ROWS, columns):
        found = _column_levels(segments, h)
        if found is None:
            return None
        lines, x_left, x_right = found
        x_left = _snap_x(x_left, vertical, 0.01 * w, 0.1 * h)
        x_right = _snap_x(x_right, vertical, 0.01 * w, 0.1 * h)
        if x_right - x_left < 0.1 * w:
            return None
        edges_x.append((x_left, x_right))
        for pos in range(BAYS_PER_ROW):
            (m_top, b_top), (m_bot, b_bot) = lines[pos], lines[pos + 1]
            corners = [(x_left, m_top * x_left + b_top), (x_right, m_top * x_right + b_top),
                       (x_right, m_bot * x_right + b_bot), (x_left, m_bot * x_left + b_bot)]
            poly = [[round(min(1.0, max(0.0, x / w)), 4), round(min(1.0, max(0.0, y / h)), 4)] for x, y in corners]
            if not _is_convex(poly):
                return None
            polygons[f"{row}{pos + 1}"] = poly
    if edges_x[0][1] >= edges_x[1][0]:  # row A must sit entirely left of row B
        return None
    return polygons
