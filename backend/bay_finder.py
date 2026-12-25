"""Find the 2 x 5 painted bays from ANY camera angle: overhead, indoor garage, oblique pole CCTV. OpenCV + NumPy only.

Two families of parallel lines on a flat floor (rails along the driving lane, dividers between bays) each meet in one
vanishing point. Those two points give a homography H that turns the photo into a flat plan where rails are vertical
and dividers horizontal, whatever the camera angle:

    paint_strips      bright thin strips (two opposite edges), as centre lines
    vanishing_points  where groups of strips meet (parallel lines meet "at infinity", which needs no special case)
    rectify           H from one (rail, divider) pair of vanishing points
    _columns          every place in the plan where 6 dividers between 2 edges form 5 equal bays
    _best_lot         two such columns facing each other across a lane without dividers
    _polygons         each painted line fitted on its own, corners crossed in the plan, sent back through H^-1

Only coordinates are rectified, never pixels: a garage horizon lies inside the photo and would stretch to infinity.
A wrong polygon silently marks the wrong bay as taken, so every step prefers "no match" over a guess.
"""

from __future__ import annotations

import itertools
import math
from typing import NamedTuple

import cv2
import numpy as np

BAYS = 5
WORK_SIDE = 1400  # longest picture side while searching; far garage lines are only 1-2 px thick below that
MIN_CONTRAST = 10  # grey levels between paint and floor
PAINT, DOUBT, HIDDEN, OUTSIDE = 1, 2, 4, 8  # bits of an evidence map: strip, strip on a vehicle, vehicle, off-picture


class Strips(NamedTuple):
    ends: np.ndarray  # N x 4: centre line x1, y1, x2, y2
    length: np.ndarray
    clear: np.ndarray  # False: lies on a parked vehicle, so it may be bodywork


class Column(NamedTuple):
    left: float
    right: float
    levels: tuple  # 6 divider positions in the plan
    seen: tuple  # False: hidden by a vehicle, position inferred
    score: float


# ================================================================= paint ====
FLOOR_STEPS = 3  # pixels sampled on the near side of an edge, before the paint starts
PAINT_STEPS = 6  # the brightest pixel of a strip lies within this many pixels after its edge
WIDEST_STRIP = round(0.022 * WORK_SIDE)
PLACES = np.linspace(0.06, 0.94, 11)  # where along a segment its brightness profile is taken
REMAP_ROWS = 30000  # OpenCV limits remap output to 32767 rows


def _brightness_across(light, places, normal) -> np.ndarray:
    """Brightness at every place, stepping along `normal` from just before the edge: segments x places x steps."""
    offsets = np.arange(-FLOOR_STEPS, WIDEST_STRIP + 4)
    xy = places[:, :, None] + normal[:, None, None] * offsets[None, None, :, None]
    grid = xy.reshape(len(places), -1, 2).astype(np.float32)  # the places side by side, see REMAP_ROWS
    parts = [cv2.remap(light, part[..., 0], part[..., 1], cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
             for part in np.array_split(grid, len(grid) // REMAP_ROWS + 1)]
    return np.concatenate(parts).astype(np.float32).reshape(len(places), len(PLACES), len(offsets))


def _strip_width(profile) -> tuple[np.ndarray, np.ndarray]:
    """(median width in pixels, share of places that agree) of the bright strip that starts at each segment."""
    rise = profile[:, :, FLOOR_STEPS:FLOOR_STEPS + PAINT_STEPS]
    floor, top = profile[:, :, :FLOOR_STEPS - 1].mean(2), rise.max(2)
    peak = FLOOR_STEPS + rise.argmax(2)
    # The strip ends where the brightness falls back below the middle between paint and floor.
    ended = (profile < ((floor + top) / 2)[:, :, None]) & (np.arange(profile.shape[2]) > peak[:, :, None])
    width = ended.argmax(2) - FLOOR_STEPS
    good = (top - floor >= MIN_CONTRAST) & ended.any(2) & (width <= WIDEST_STRIP)
    width = np.where(good, width, np.nan)
    with np.errstate(all="ignore"):
        middle = np.nanmedian(np.where(good.any(1)[:, None], width, 0.0), 1)
        steady = np.abs(width - middle[:, None]) <= np.maximum(2.0, 0.35 * middle[:, None])
    return middle, np.minimum(good.mean(1), steady.mean(1))


def paint_strips(image, hidden=None) -> Strips:
    """Centre lines of painted strips. Paint = brighter than the floor on BOTH sides, at most ~2 % of the picture wide.

    Why: car roofs, walls, kerbs and door frames have one bright side only, so their edges find no partner.
    `hidden` marks the pixels covered by parked vehicles.
    """
    # min(green, red) keeps white and yellow paint bright, and turns foliage and red lamps dark.
    light = cv2.GaussianBlur(cv2.min(image[:, :, 1], image[:, :, 2]), (3, 3), 0)
    found = cv2.createLineSegmentDetector(cv2.LSD_REFINE_STD).detect(light)[0]
    ends = np.zeros((0, 4)) if found is None else found.reshape(-1, 4).astype(np.float64)
    along = ends[:, 2:] - ends[:, :2]
    length = np.hypot(*along.T)
    keep = length >= 0.012 * WORK_SIDE
    ends, along, length = ends[keep], along[keep], length[keep]
    if len(ends) == 0:
        return Strips(ends, length, np.zeros(0, bool))
    places = ends[:, None, :2] + along[:, None] * PLACES[None, :, None]
    along = along / length[:, None]
    normal = np.stack([-along[:, 1], along[:, 0]], 1)

    # An edge may be either side of its strip: look both ways and move it to the middle of the better one.
    shift, votes = np.zeros(len(ends)), np.zeros(len(ends))
    for side in (1.0, -1.0):
        width, agree = _strip_width(_brightness_across(light, places, side * normal))
        shift = np.where(agree > votes, side * (width - 0.5) / 2, shift)
        votes = np.maximum(agree, votes)
    keep = votes >= 0.5
    ends = ends + np.tile(normal * shift[:, None], 2)
    clear = np.ones(len(ends), bool)
    if hidden is not None:
        x, y = (np.clip(places[..., k].astype(int), 0, light.shape[1 - k] - 1) for k in (0, 1))
        clear = hidden[y, x].mean(1) < 0.5
    return Strips(ends[keep], length[keep], clear[keep])


# ============================================================ projection ====
def _pencil_error(ends, points) -> np.ndarray:
    """|sin| of the angle between each segment and the direction from its middle to each point: points x segments."""
    middle, along = (ends[:, :2] + ends[:, 2:]) / 2, ends[:, 2:] - ends[:, :2]
    along = along / np.hypot(*along.T)[:, None]
    dx = points[:, None, 0] - points[:, None, 2] * middle[None, :, 0]
    dy = points[:, None, 1] - points[:, None, 2] * middle[None, :, 1]
    return np.abs(dx * along[None, :, 1] - dy * along[None, :, 0]) / (np.hypot(dx, dy) + 1e-12)


def _lines(ends) -> np.ndarray:
    ones = np.ones(len(ends))
    found = np.cross(np.column_stack([ends[:, :2], ones]), np.column_stack([ends[:, 2:], ones]))
    return found / np.hypot(found[:, 0], found[:, 1])[:, None]


def vanishing_points(strips: Strips, centre, count: int = 8) -> list[np.ndarray]:
    """The strongest meeting points of clear strips, homogeneous, relative to `centre` in units of WORK_SIDE."""
    ends = (strips.ends[strips.clear] - np.tile(centre, 2)) / WORK_SIDE
    length = strips.length[strips.clear]
    if len(ends) < 6:
        return []
    lines = _lines(ends)
    strongest = np.argsort(-length)[:110]
    i, j = np.triu_indices(len(strongest), 1)
    candidates = np.cross(lines[strongest[i]], lines[strongest[j]])
    size = np.linalg.norm(candidates, axis=1)
    candidates = candidates[size > 1e-6] / size[size > 1e-6, None]
    allowed = np.sin(np.radians(0.8)) + 1.2 / length  # a short segment has a less certain direction
    weight = np.minimum(length, 0.25 * WORK_SIDE)
    support = np.concatenate([np.clip(1 - _pencil_error(ends, part) / allowed, 0, None)
                              for part in np.array_split(candidates, len(candidates) // 1000 + 1)])
    found = []
    left = weight.copy()
    for _ in range(count):
        votes = support @ left
        best = int(votes.argmax())
        if votes[best] < 0.2 * WORK_SIDE:
            break
        point = candidates[best]
        for _ in range(3):  # least squares over everything that agrees
            fit = np.clip(1 - _pencil_error(ends, point[None])[0] / allowed, 0, None)
            if (fit > 0).sum() < 3:
                break
            w = (weight * fit)[:, None] * lines
            point = np.linalg.eigh(w.T @ lines)[1][:, 0]
        if not any(abs(point @ p) > 1 - 1e-7 for p in found):
            found.append(point)
        for p in (point, candidates[best]):  # what it explains cannot vote again
            left = left * (_pencil_error(ends, p[None])[0] >= 2 * allowed)
    return found


def rectify(rail_point, divider_point, centre) -> np.ndarray | None:
    """H (3 x 3, picture pixels -> plan). Plan x grows to the right across the bays, y towards the camera.

    Around the picture centre one plan unit is about one pixel. Points above the horizon get a negative third
    coordinate, so ceilings and walls up there can be dropped.
    """
    horizon = np.cross(rail_point, divider_point)
    if abs(horizon[2]) < 1e-9:
        return None
    horizon = horizon / horizon[2]  # value 1 at the picture centre
    if np.hypot(*horizon[:2]) > 0.35 and horizon[1] < 0:  # a floor lies BELOW its horizon
        horizon = -horizon
    anchor = np.array([0.0, 0.0, 1.0])
    if horizon[2] < 0.15:  # horizon near or below the centre: measure around a point well below it
        anchor[1] = (1 - horizon[2]) / max(horizon[1], 1e-6)
        if anchor[1] > 0.6:
            return None
    across, down = np.cross(rail_point, anchor), np.cross(divider_point, anchor)
    if min(np.hypot(*across[:2]), np.hypot(*down[:2])) < 1e-9:
        return None
    across, down = across / np.hypot(*across[:2]), down / np.hypot(*down[:2])
    if abs(across[0] * down[1] - across[1] * down[0]) < math.sin(math.radians(20)):  # families nearly parallel
        return None
    across = across if across[0] > 0 else -across
    down = down if down[1] > 0 else -down
    if across[0] * down[1] - across[1] * down[0] <= 0:  # would be a mirror image
        return None
    unit = np.array([[1, 0, -centre[0]], [0, 1, -centre[1]], [0, 0, WORK_SIDE]]) / WORK_SIDE
    scale = np.diag([WORK_SIDE, WORK_SIDE, 1.0])
    return scale @ np.stack([across, down, horizon]) @ unit


def _project(H, xy) -> np.ndarray:
    return cv2.perspectiveTransform(np.asarray(xy, np.float64).reshape(1, -1, 2), H)[0]


# ================================================================ search ====
class Chart:
    """Paint along many parallel plan lines, summed up once so that the share on any stretch is a quick lookup."""

    def __init__(self, view: View, image, fixed, low, high, across: bool):
        self.low, self.step = low, 2.0
        moving = np.arange(low, high + self.step, self.step)
        plan = np.empty((len(fixed), len(moving), 2))
        plan[..., 0 if across else 1] = moving[None]
        plan[..., 1 if across else 0] = np.asarray(fixed)[:, None]
        value = view.sample(image, plan.reshape(-1, 2)).reshape(len(fixed), len(moving))
        sums = [np.cumsum(np.pad(v, ((0, 0), (1, 0))), 1, dtype=float)
                for v in ((value & PAINT) > 0, (value & PAINT > 0) | (value == 0), (value & (PAINT | DOUBT)) > 0)]
        self.paint, self.visible, self.maybe = sums

    def _between(self, sums, start, stop):
        last = sums.shape[1] - 1
        i = np.clip(np.round((np.asarray(start) - self.low) / self.step).astype(int), 0, last)
        j = np.clip(np.round((np.asarray(stop) - self.low) / self.step).astype(int), 0, last)
        return sums[:, j] - sums[:, i], np.maximum(j - i, 1)

    def share(self, start, stop):
        """(painted share of the visible part, visible share, painted share counting strips on vehicles) per line."""
        paint, size = self._between(self.paint, start, stop)
        visible = self._between(self.visible, start, stop)[0]
        maybe = self._between(self.maybe, start, stop)[0]
        return paint / np.maximum(visible, 1), visible / size, maybe / size


class View:
    """One (rail family, divider family) reading of the picture: its plan and its paint evidence."""

    def __init__(self, H, rails: Strips, dividers: Strips, floor, hidden, shape):
        self.H, self.inverse, self.shape = H, np.linalg.inv(H), shape
        self.dividers = dividers.ends  # N x 4 centre lines in picture pixels
        self.rail_map, self.divider_map = (self._evidence(strips, hidden) for strips in (rails, dividers))
        self.rails_plan, self.dividers_plan = (_project(H, s.ends).reshape(-1, 4) for s in (rails, dividers))
        plan = _project(H, floor).reshape(-1, 4)  # any strip roughly along the rails, to follow rails that bend
        along = np.abs(plan[:, 2] - plan[:, 0]) < 0.25 * np.abs(plan[:, 3] - plan[:, 1])
        self.along, self.along_plan = floor[along], plan[along]

    @staticmethod
    def _evidence(strips, hidden):
        image = np.where(hidden, HIDDEN, 0).astype(np.uint8)
        for bit, chosen in ((PAINT, strips.clear), (DOUBT, ~strips.clear)):
            layer = np.zeros_like(image)
            for x1, y1, x2, y2 in np.round(strips.ends[chosen] * 8).astype(int).tolist():
                cv2.line(layer, (x1, y1), (x2, y2), bit, 5, cv2.LINE_8, 3)
            image |= layer
        return image

    def sample(self, image, plan):
        flat = np.concatenate([plan, np.ones((len(plan), 1))], 1) @ self.inverse.T
        behind = flat[:, 2] <= 1e-9
        xy = np.round(flat[:, :2] / np.where(behind, 1, flat[:, 2])[:, None])
        height, width = self.shape
        out = behind | (xy[:, 0] < 0) | (xy[:, 1] < 0) | (xy[:, 0] >= width) | (xy[:, 1] >= height)
        xy = np.where(out[:, None], 0, xy).astype(int)
        return np.where(out, OUTSIDE, image[xy[:, 1], xy[:, 0]])

    def look(self, image, starts, stops, samples=28):
        """(painted share of what can be seen, visible share) for each plan segment. Vehicles hide, frames cut off."""
        starts, stops = np.asarray(starts, float), np.asarray(stops, float)
        t = np.linspace(0.05, 0.95, samples)[None, :, None]
        plan = starts[:, None] + (stops - starts)[:, None] * t
        value = self.sample(image, plan.reshape(-1, 2)).reshape(-1, samples)
        painted = (value & PAINT) > 0
        visible = painted | (value == 0)
        return painted.sum(1) / np.maximum(visible.sum(1), 1), visible.mean(1)


def _groups(values, weights, gap) -> np.ndarray:
    """1-D clusters, sorted: rows of (weighted centre, total weight). Members stay within `gap` of the centre."""
    order = np.argsort(values)
    out, total, mass = [], 0.0, 0.0
    for v, w in zip(values[order].tolist(), weights[order].tolist()):
        if mass and v - total / mass > gap:
            out.append((total / mass, mass))
            total = mass = 0.0
        total, mass = total + v * w, mass + w
    if mass:
        out.append((total / mass, mass))
    return np.array(out).reshape(-1, 2)


def _column_edges(dividers_plan, rails_plan, gap) -> np.ndarray:
    """Plan x of possible column edges: painted rails, or the places where several dividers stop."""
    d, r = dividers_plan, rails_plan
    stops = _groups(np.concatenate([d[:, 0], d[:, 2]]), np.ones(2 * len(d)), 2 * gap)
    rails = _groups((r[:, 0] + r[:, 2]) / 2, np.abs(r[:, 3] - r[:, 1]), 2 * gap)
    edges = np.concatenate([group[np.argsort(-group[:, 1])[:16], 0] for group in (stops[stops[:, 1] >= 3], rails)])
    return _groups(edges, np.ones(len(edges)), gap)[:, 0]


class Rungs(NamedTuple):
    """What the paint says about every possible divider height, between one left and one right edge."""

    solid: np.ndarray  # clearly a painted divider
    doubtful: np.ndarray  # mostly under a vehicle, but it may be one
    hidden: np.ndarray  # share that no camera could see: vehicle or outside the picture
    worth: np.ndarray  # score
    carries_on: np.ndarray  # painted share just outside the left and the right edge


def _judge_rungs(across: Chart, left, right) -> Rungs | None:
    """None when too few dividers are painted between these edges."""
    width = right - left
    paint, seen, maybe = (v[:, 0] for v in across.share([left + 0.02 * width], [right - 0.02 * width]))
    solid = (paint >= 0.6) & (seen >= 0.2)
    if solid.sum() < BAYS - 1:
        return None
    # A bay ends where its dividers end: paint that carries on means this is only a slice of the row.
    more, shown, _ = across.share([left - 0.15 * width, right + 0.04 * width],
                                  [left - 0.04 * width, right + 0.15 * width])
    carries_on = np.where(shown >= 0.5, more, 0.0)
    # ...and they do reach it: a kerb next to the row is not its edge.
    tip, shown, _ = across.share([left + 0.03 * width, right - 0.09 * width],
                                 [left + 0.09 * width, right - 0.03 * width])
    falls_short = np.where(shown >= 0.5, 1 - tip, 0.0)
    # Mostly under a vehicle: believed only if it also shows beside the car or reaches both edges of the row,
    # which a sill or roof edge does not.
    tips = across.share([left + 0.02 * width, right - 0.15 * width], [left + 0.15 * width, right - 0.02 * width])[2]
    beside = (seen >= 0.06) & (paint >= 0.5) & (maybe >= 0.45)
    doubtful = ~solid & (seen < 0.6) & (beside | ((maybe >= 0.6) & (tips.min(1) >= 0.5)))
    worth = np.maximum(paint * np.sqrt(seen), 0.5 * maybe * doubtful) - 0.25 * (carries_on + falls_short).sum(1)
    return Rungs(solid, doubtful, 1 - seen, worth, carries_on)


def _rail_score(down: Chart, sides, first, last) -> float:
    """Reward painted long sides of a row that runs from `first` to `last`; a rail that goes on beyond costs."""
    pitch = (last - first) / BAYS
    rail, visible, _ = down.share([first, first - 0.5 * pitch, last + 0.1 * pitch],
                                  [last, first - 0.1 * pitch, last + 0.5 * pitch])
    rail, visible = rail[sides], visible[sides]
    painted = np.where(visible[:, 0] >= 0.15, rail[:, 0], 0.5)
    beyond = np.where(visible[:, 1:] >= 0.5, rail[:, 1:], 0.0) * painted[:, None]
    return 0.4 * painted.sum() - 0.25 * beyond.sum()


def _columns(view: View) -> list[Column]:
    """Every spot in the plan where 6 dividers between two edges look like 5 bays, best first."""
    d = view.dividers_plan
    gap = 0.004 * WORK_SIDE
    levels = _groups((d[:, 1] + d[:, 3]) / 2, np.abs(d[:, 2] - d[:, 0]), gap)
    levels = np.sort(levels[np.argsort(-levels[:, 1])[:60], 0])
    if len(levels) < BAYS + 1:
        return []
    edges = _column_edges(d, view.rails_plan, gap)
    reach = 0.3 * (edges[-1] - edges[0])
    across = Chart(view, view.divider_map, levels, edges[0] - reach, edges[-1] + reach, True)
    reach = 0.3 * (levels[-1] - levels[0])
    down = Chart(view, view.rail_map, edges, levels[0] - reach, levels[-1] + reach, False)
    found = []
    for i, j in itertools.combinations(range(len(edges)), 2):
        left, right = edges[i], edges[j]
        if right - left < 0.06 * WORK_SIDE:
            continue
        judged = _judge_rungs(across, left, right)
        if judged is None:
            continue
        for score, heights, seen in _ladders(levels, judged, right - left):
            score += _rail_score(down, [i, j], heights[0], heights[-1])
            found.append(Column(left, right, tuple(heights), tuple(seen), float(score)))
    return _without_near_copies(sorted(found, key=lambda c: -c.score))


def _without_near_copies(columns: list[Column], most: int = 40) -> list[Column]:
    """The first `most` clearly different columns: near-copies of the best row would crowd out the other row."""
    def alike(c, k):
        pitch = (c.levels[-1] - c.levels[0]) / BAYS
        return (abs(c.left - k.left) + abs(c.right - k.right) < 0.1 * (c.right - c.left)
                and np.abs(np.subtract(c.levels, k.levels)).max() < 0.3 * pitch)

    kept: list[Column] = []
    for column in columns:
        if len(kept) == most:
            break
        if not any(alike(column, k) for k in kept):
            kept.append(column)
    return kept


def _ladders(levels, judged: Rungs, width) -> list[tuple]:
    """Sets of 6 evenly spaced dividers: (score, positions, seen or not). Both ends must be clearly painted.

    An interior divider under a vehicle may be a doubtful strip, or missing altogether (at most one of those).
    """
    solid, doubtful, hidden, worth, carries_on = judged
    ys, sure = levels.tolist(), np.flatnonzero(solid).tolist()
    out = []
    for i, j in itertools.combinations(sure, 2):
        pitch = (ys[j] - ys[i]) / BAYS
        if pitch < 0.012 * WORK_SIDE or not 0.12 <= pitch / width <= 1.6:
            continue
        rungs, seen, total = [ys[i]], [True], worth[i] + worth[j]
        used, missing = [i, j], 0
        for k in range(1, BAYS):
            wanted = ys[i] + k * pitch
            near = [m for m in range(i + 1, j) if abs(ys[m] - wanted) <= 0.3 * pitch]
            options = [m for m in near if solid[m]] or [m for m in near if doubtful[m]]
            if not options:
                rungs.append(math.nan)
                seen.append(False)
                total += 0.4
                missing += 1
                continue
            m = min(options, key=lambda m: abs(ys[m] - wanted) / pitch - 0.5 * worth[m])
            rungs.append(ys[m])
            seen.append(True)
            total += worth[m] if solid[m] else 0.6
            if solid[m]:
                used.append(m)
        if missing > 1:
            continue
        rungs.append(ys[j])
        seen.append(True)
        if missing:
            k = seen.index(False)
            rungs[k] = (rungs[k - 1] + rungs[k + 1]) / 2
            nearest = int(np.abs(levels - rungs[k]).argmin())
            if hidden[nearest] < 0.5 and abs(ys[nearest] - rungs[k]) < 0.5 * pitch:
                continue  # nothing hides it here, so it is simply not there
        gaps = np.diff(rungs)
        uneven = float(gaps.std() / gaps.mean())
        if gaps.min() <= 0.4 * pitch or uneven > 0.25:
            continue
        if np.median(carries_on[used], 0).max() > 0.6:
            continue
        extra = int(solid[i:j + 1].sum()) - len(used)
        out.append((total / (BAYS + 1) - 1.2 * uneven - 0.1 * extra, rungs, seen))
    out.sort(key=lambda c: -c[0])
    return out[:6]


def _best_lot(view: View, columns: list[Column]) -> tuple[float, Column, Column] | None:
    """The best pair of similar columns side by side with an empty driving lane between them."""
    best = None
    for a, b in itertools.product(columns, columns):
        lane = b.left - a.right
        depth_a, depth_b = a.right - a.left, b.right - b.left
        depth = (depth_a + depth_b) / 2
        if not 0.25 * depth <= lane <= 3 * depth or max(depth_a, depth_b) > 1.35 * min(depth_a, depth_b):
            continue
        run_a, run_b = a.levels[-1] - a.levels[0], b.levels[-1] - b.levels[0]
        shared = min(a.levels[-1], b.levels[-1]) - max(a.levels[0], b.levels[0])
        if max(run_a, run_b) > 1.25 * min(run_a, run_b) or shared < 0.5 * max(run_a, run_b):
            continue
        score = a.score + b.score - abs(run_a - run_b) / max(run_a, run_b) - abs(depth_a - depth_b) / depth
        if (best is None or score > best[0]) and _believable(view, a, b):
            best = (score, a, b)
    return best


def _believable(view: View, a: Column, b: Column) -> bool:
    """False for what a 2 x 5 lot never shows: paint inside bays, broken rails, a 6th bay, dividers across the lane."""
    sixth = np.zeros((2, 2))
    for n, c in enumerate((a, b)):
        ys = np.array(c.levels)
        pitch = (ys[-1] - ys[0]) / BAYS
        middles = (ys[1:] + ys[:-1]) / 2
        paint, _ = view.look(view.divider_map, [[c.left, y] for y in middles], [[c.right, y] for y in middles])
        if paint.mean() > 0.25:
            return False
        xs = c.left + (c.right - c.left) * np.array([0.25, 0.5, 0.75])
        paint, _ = view.look(view.rail_map, [[x, ys[0]] for x in xs], [[x, ys[-1]] for x in xs], 60)
        if paint.max() > 0.5:
            return False
        # At least one long side of the row is a painted rail without a gap at any bay (rails may bend a little).
        whole = False
        for x in (c.left, c.right):
            tries = x + (c.right - c.left) * np.linspace(-0.05, 0.05, 11)
            paint, visible = view.look(view.rail_map, [[t, y] for t in tries for y in ys[:-1]],
                                       [[t, y] for t in tries for y in ys[1:]])
            paint, visible = paint.reshape(-1, BAYS).max(0), visible.reshape(-1, BAYS).max(0)
            whole |= (visible >= 0.4).sum() >= 2 and paint[visible >= 0.4].min() >= 0.4
        if not whole:
            return False
        # One more divider at the same spacing, joined to the row by a rail: which 5 bays are meant is a guess.
        for k, (end, way) in enumerate(((ys[0], -pitch), (ys[-1], pitch))):
            reach = end + way * np.linspace(0.75, 1.25, 25)
            paint, visible = view.look(view.divider_map, [[c.left, y] for y in reach], [[c.right, y] for y in reach])
            rail, shown = view.look(view.rail_map, [[x, end] for x in (c.left, c.right)],
                                    [[x, end + 0.8 * way] for x in (c.left, c.right)])
            sixth[n, k] = max(np.where(visible >= 0.5, paint, 0).max(), 0)
            if sixth[n, k] >= 0.6 and np.where(shown >= 0.5, rail, 0).max() >= 0.6:
                return False
    if (sixth.min(0) >= 0.6).any():  # no rail needed when both rows go on
        return False
    ys = [(p + q) / 2 for p, q in zip(a.levels, b.levels)]
    margin = 0.15 * (b.left - a.right)
    paint, _ = view.look(view.divider_map, [[a.right + margin, y] for y in ys], [[b.left - margin, y] for y in ys])
    return float(np.median(paint)) <= 0.3


# ================================================================ result ====
def _fit_line(ends, near, H) -> np.ndarray | None:
    """One straight line through the chosen centre lines (robust least squares), as a line in the plan."""
    chosen = ends[near]
    if len(chosen) == 0:
        return None
    points = np.concatenate([np.linspace(s[:2], s[2:], max(2, int(np.hypot(*(s[2:] - s[:2])) // 4))) for s in chosen])
    dx, dy, x, y = cv2.fitLine(points.astype(np.float32), cv2.DIST_HUBER, 0, 0.01, 0.01).ravel().tolist()
    return np.linalg.inv(H).T @ np.array([-dy, dx, dy * x - dx * y])


def _side_lines(view: View, x, ys, width) -> list[np.ndarray]:
    """The painted rail near plan position `x`, as one plan line per divider.

    Painted rails bend, so the rail is followed from the middle of the row outwards: around each divider it is fitted
    over about one bay, near where the previous fit points. Where that paint is hidden the previous line carries on;
    a row without this rail gets the straight line x.
    """
    r, pitch = view.along_plan, (ys[-1] - ys[0]) / BAYS
    centre_x, centre_y = (r[:, 0] + r[:, 2]) / 2, (r[:, 1] + r[:, 3]) / 2
    low, high = np.minimum(r[:, 1], r[:, 3]), np.maximum(r[:, 1], r[:, 3])

    def follow(line, start, stop, reach, need):
        """`line` refitted to the strips close to it between two plan heights, or None without enough paint."""
        def close(line, reach):
            off = np.abs(centre_x + (line[1] * centre_y + line[2]) / line[0])
            return (off < reach) & (low < stop) & (high > start)

        found = _fit_line(view.along, close(line, reach), view.H)
        if found is None or abs(found[1]) > 0.3 * abs(found[0]):
            return None
        near = close(found, 0.02 * width)  # only strips that really lie on the new line count as its paint
        steps = np.linspace(start, stop, 60)[:, None]
        return found if ((steps >= low[near]) & (steps <= high[near])).any(1).mean() >= need else None

    straight = np.array([1.0, 0.0, -x])
    whole = follow(straight, ys[0], ys[-1], min(0.06 * width, 0.015 * WORK_SIDE), 0.35)
    if whole is None:
        return [straight] * len(ys)
    lines = [whole] * len(ys)
    for order in ((2, 1, 0), (3, 4, 5)):
        line = whole
        for k in order:
            start, stop = max(ys[0], ys[k] - 1.1 * pitch), min(ys[-1], ys[k] + 1.1 * pitch)
            found = follow(line, start, stop, 0.06 * width, 0.6)
            if found is None:  # a sharper bend
                found = follow(line, start, stop, 0.12 * width, 0.6)
            lines[k] = line = line if found is None else found
    return lines


def _polygons(view: View, column: Column) -> list[np.ndarray] | None:
    """5 bay quads (TL, TR, BR, BL) in picture pixels, each painted line measured on its own.

    Why not the ideal grid: real paint is uneven and rails are a little crooked; the polygon must follow the paint.
    """
    ys, pitch = np.array(column.levels), (column.levels[-1] - column.levels[0]) / BAYS
    width = column.right - column.left
    rungs = []
    d = view.dividers_plan
    middle = (d[:, 1] + d[:, 3]) / 2
    inside = np.minimum(d[:, 0], d[:, 2]) < column.right - 0.02 * width
    inside &= np.maximum(d[:, 0], d[:, 2]) > column.left + 0.02 * width
    for y, seen in zip(ys, column.seen):
        near = inside & (np.abs(middle - y) < min(0.12 * pitch, 0.012 * WORK_SIDE))
        line = _fit_line(view.dividers, near, view.H) if seen else None
        rungs.append(line if line is not None else np.array([0.0, 1.0, -y]))
    sides = [_side_lines(view, x, ys, width) for x in (column.left, column.right)]
    corners = np.array([[np.cross(rung, side[i]) for side in sides] for i, rung in enumerate(rungs)])
    if np.abs(corners[:, :, 2]).min() < 1e-12:
        return None
    corners = corners[:, :, :2] / corners[:, :, 2:]
    steps = np.diff(corners[:, :, 1], axis=0)
    # In the plan perspective is gone: bays must follow each other and be about equally wide.
    if steps.min() <= 0.4 * pitch or steps.max() >= 1.8 * pitch:
        return None
    if np.abs(corners[:, 0, 0] - column.left).max() > 0.15 * width or \
            np.abs(corners[:, 1, 0] - column.right).max() > 0.15 * width:
        return None
    return [cv2.perspectiveTransform(np.array([[corners[i, 0], corners[i, 1], corners[i + 1, 1], corners[i + 1, 0]]]),
                                     view.inverse)[0] for i in range(BAYS)]


def _area(quad) -> float:
    return cv2.contourArea(quad.astype(np.float32))


def _fit_in_frame(quad, width, height) -> np.ndarray | None:
    """Move corners that lie outside the picture to its border, along the divider or the rail they belong to.

    Of the two, whichever keeps more of the bay. Clamping x and y on their own would bend the painted lines.
    """
    def slide(p, q):
        """The point nearest to p on the way to q that lies in the picture."""
        t = 0.0
        for k, limit in ((0, width), (1, height)):
            if p[k] < 0 or p[k] > limit:
                edge = 0 if p[k] < 0 else limit
                if (q[k] - p[k]) * (edge - p[k]) <= 0:
                    return None
                t = max(t, (edge - p[k]) / (q[k] - p[k]))
        point = p + t * (q - p)
        inside = np.clip(point, 0, [width, height])
        return inside if t <= 1 and np.abs(point - inside).max() < 1 else None

    choices = []
    for i, (across, along) in enumerate(((1, 3), (0, 2), (3, 1), (2, 0))):  # neighbours in TL, TR, BR, BL order
        if 0 <= quad[i][0] <= width and 0 <= quad[i][1] <= height:
            choices.append([quad[i]])
        else:
            choices.append([p for p in (slide(quad[i], quad[across]), slide(quad[i], quad[along])) if p is not None])
    options = [np.array(corners) for corners in itertools.product(*choices)]
    options = [o for o in options if cv2.isContourConvex(o.astype(np.float32))]
    return max(options, key=_area, default=None)


def _valid(quads: dict[str, np.ndarray], width, height) -> bool:
    """Convex, big enough, mostly inside the picture, not overlapping."""
    total = 0.0
    for quad in quads.values():
        points = quad.astype(np.float32)
        area = cv2.contourArea(points)
        if not cv2.isContourConvex(points) or cv2.contourArea(points, oriented=True) <= 0:
            return False
        if area < 0.0008 * width * height or cv2.minAreaRect(points)[1][0] < 0.008 * WORK_SIDE:
            return False
        total += area
    shapes = [q.astype(np.float32) for q in quads.values()]
    overlap = sum(cv2.intersectConvexConvex(p, q)[0] for p, q in itertools.combinations(shapes, 2))
    return total >= 0.06 * width * height and overlap < 0.03 * total


def _best_reading(strips: Strips, hidden, shape) -> tuple[View, Column, Column] | None:
    """Try every pair of vanishing points as (rails, dividers); the view and the two rows of the best 2 x 5 lot."""
    centre = np.array([shape[1] / 2, shape[0] / 2])
    points = vanishing_points(strips, centre)
    if not points:
        return None
    unit = (strips.ends - np.tile(centre, 2)) / WORK_SIDE
    member = _pencil_error(unit, np.array(points)) < np.sin(np.radians(2.0)) + 1.5 / strips.length
    best_score, best = -math.inf, None
    for i, j in itertools.permutations(range(len(points)), 2):
        H = rectify(points[i], points[j], centre)
        if H is None:
            continue
        # Drop what lies on or above the horizon: ceiling lights, signs, upper walls.
        depth = np.minimum(strips.ends[:, :2] @ H[2, :2], strips.ends[:, 2:] @ H[2, :2]) + H[2, 2]
        floor = depth > 0.12
        rails, dividers = (Strips(*(part[member[k] & floor] for part in strips)) for k in (i, j))
        if len(dividers.ends) < 2 * BAYS or len(rails.ends) < 2:
            continue
        view = View(H, rails, dividers, strips.ends[floor & strips.clear], hidden, shape)
        lot = _best_lot(view, _columns(view))
        if lot and lot[0] > best_score:
            best_score, best = lot[0], (view, *lot[1:])
    return best


def find_bays(frame, find_vehicles=lambda frame: []) -> dict[str, np.ndarray] | None:
    """{'A1': 4 x 2 corners in 0..1, ...} or None. `find_vehicles(frame)` -> corner polygons in pixels, run lazily."""
    scale = WORK_SIDE / max(frame.shape[:2])
    image = cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
    height, width = image.shape[:2]
    strips = paint_strips(image)
    if len(strips.ends) < 2 * (BAYS + 1) + 2:  # 2 x 6 dividers + 2 rails: no such picture needs the vehicle model
        return None
    hidden = np.zeros((height, width), np.uint8)
    for corners in find_vehicles(frame):
        cv2.fillConvexPoly(hidden, np.round(np.array(corners) * scale).astype(np.int32), 1)
    hidden = hidden.astype(bool)
    if hidden.any():
        strips = paint_strips(image, hidden)
    best = _best_reading(strips, hidden, (height, width))
    if best is None:
        return None
    view, *columns = best
    quads = {}
    for row, column in zip("AB", columns):
        for i, whole in enumerate(_polygons(view, column) or [None]):
            quad = None if whole is None else _fit_in_frame(whole, width - 1, height - 1)
            if quad is None or _area(quad) < 0.4 * _area(whole):
                return None
            quads[f"{row}{i + 1}"] = quad
    if not _valid(quads, width, height):
        return None
    return {k: q / [width, height] for k, q in quads.items()}
