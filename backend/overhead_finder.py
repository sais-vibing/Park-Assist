"""Find the 2 x 5 painted bays when the camera looks straight down: dividers horizontal, row edges vertical.

This is the fast path (about 0.05 s) of detect_slot_polygons() in vision.py. Any other camera angle, and every
answer that does not follow the paint (follows_paint), goes to the perspective search in bay_finder.py.

    _line_segments   painted lines, sorted into horizontal and vertical ones
    _split_columns   left (A) and right (B) row of bays, at the driving lane
    _column_levels   the 6 dividers of one row and its left and right edge
"""

from __future__ import annotations

import itertools
from typing import NamedTuple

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


class Divider(NamedTuple):
    """One painted divider: the line y = slope * x + intercept (so a slightly tilted camera works) and its ends."""

    slope: float
    intercept: float
    start: float
    end: float

    def y_at(self, x: float) -> float:
        return self.slope * x + self.intercept


def _group_dividers(segments, mid: float, tolerance: float) -> list[list]:
    """Segments of the same painted line, top to bottom, judged by their height at x = mid."""
    def y_at_mid(segment):
        x1, y1, x2, y2 = segment
        return y1 if x2 == x1 else y1 + (y2 - y1) * (mid - x1) / (x2 - x1)

    groups: list[list] = []
    for segment in sorted(segments, key=y_at_mid):
        if groups and abs(y_at_mid(segment) - y_at_mid(groups[-1][0])) <= tolerance:  # vs the seed: no chaining
            groups[-1].append(segment)
        else:
            groups.append([segment])
    return groups


def _extent(group) -> tuple[float, float]:
    return min(s[0] for s in group), max(s[2] for s in group)


def _coverage(group, low: float, high: float) -> float:
    """Painted length inside [low, high]: worn paint breaks one divider into several segments."""
    covered, end = 0.0, low
    for x1, _, x2, _ in sorted(group):
        x1, x2 = max(x1, end), min(x2, high)
        if x2 > x1:
            covered, end = covered + x2 - x1, x2
    return covered


def _row_edges(groups) -> tuple[float, float] | None:
    """Left and right x of the row, or None without enough solid dividers.

    From whole dividers (each group's full extent), not single segments: worn paint makes segments short, while
    trees and kerb stripes beside a row add short segments further out.
    """
    solid = [(start, end) for group, (start, end) in zip(groups, map(_extent, groups))
             if end > start and _coverage(group, start, end) >= 0.6 * (end - start)]
    if len(solid) < BAYS_PER_ROW + 1:
        return None
    long_span = float(np.percentile([end - start for start, end in solid], 75))
    full = [(start, end) for start, end in solid if end - start >= 0.7 * long_span]
    left, right = (float(np.median(side)) for side in zip(*full))
    return (left, right) if right > left else None


def _fit_divider(group) -> Divider:
    xs = np.array([x for s in group for x in (s[0], s[2])], float)
    ys = np.array([y for s in group for y in (s[1], s[3])], float)
    slope, intercept = np.polyfit(xs, ys, 1) if np.ptp(xs) > 1 else (0.0, float(ys.mean()))
    return Divider(float(slope), float(intercept), *_extent(group))


def _best_ladder(dividers: list[Divider], mid: float, height: int) -> list[Divider] | None:
    """The 6 dividers that form the widest, most evenly spaced ladder (extra lines: a kerb, a car roof)."""
    best_key, best = None, None
    for rungs in itertools.combinations(sorted(dividers, key=lambda d: d.y_at(mid)), BAYS_PER_ROW + 1):
        gaps = np.diff([d.y_at(mid) for d in rungs])
        if gaps.min() < 0.04 * height:  # tiny "bays" are not a real layout
            continue
        unevenness = float(gaps.std() / gaps.mean())
        if unevenness > 0.2:  # uneven spacing is not a row of identical bays
            continue
        key = (round((rungs[-1].y_at(mid) - rungs[0].y_at(mid)) / (0.02 * height)), -unevenness)
        if best_key is None or key > best_key:
            best_key, best = key, list(rungs)
    return best


def _column_levels(segments, height: int):
    """One row's 6 dividers, top to bottom, as (slope, intercept), plus its left and right x; None if unclear."""
    mid = float(np.median([(s[0] + s[2]) / 2 for s in segments]))
    # The tolerance joins the two edges of one painted line; it is small, so a car outline beside it stays apart.
    groups = _group_dividers(segments, mid, tolerance=0.012 * height)
    edges = _row_edges(groups)
    if edges is None:
        return None
    left, right = edges
    width = right - left
    # A divider runs from one row edge to the other; a car outline stops short of at least one end.
    reach = 0.1 * width
    dividers = [_fit_divider(group) for group in groups
                if _coverage(group, left, right) >= 0.6 * width
                and _extent(group)[0] <= left + reach and _extent(group)[1] >= right - reach]
    if not BAYS_PER_ROW + 1 <= len(dividers) <= 14:  # more than 14 lines is a pattern, not a row of bays
        return None
    ladder = _best_ladder(dividers, mid, height)
    if ladder is None:
        return None
    # A painted row is a rectangle: its dividers start and end at the same x. On an angled camera the
    # dividers shift sideways row by row, and an axis-aligned answer would be wrong, so refuse it.
    if max(np.ptp([d.start for d in ladder]), np.ptp([d.end for d in ladder])) > 0.15 * width:
        return None
    return [(d.slope, d.intercept) for d in ladder], left, right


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
