"""Split the keyed shapes of a mask into one shape and its motion: a position, a turn and one size
for each key.

A point is as in `setup_shapes`: angle and length of the tangent in, x, y, angle and length of the
tangent out, around the centre of the frame, y up. A tangent is where its Bezier handle is, seen
from the point. Degrees are counter-clockwise. The outline is closed. Shapes are compared at places
spread along the outline, not at the ends of the handles, which move the outline less than they
move themselves. No Flame here."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import Any, Final

from flame_mcp.setup_shapes import Point

XY = tuple[float, float]

DEFAULT_MAX_ERROR: Final[float] = 1.5
"""Pixels between a shape and the one shape in motion that still count as the same."""
SAMPLES_PER_SEGMENT: Final[int] = 8
MAX_FRAMES_BETWEEN: Final[int] = 64
"""Frames compared between two keys; of a longer gap, that many spread over it."""
MAX_FRAMES_LISTED: Final[int] = 20
_ONE_PLACE: Final[float] = 1e-3
"""Pixels: an outline whose places are all this close to their middle has no turn and no size."""
_DIGITS: Final[int] = 9
"""Decimals kept: below them is the noise of the arithmetic, and equal keys must be equal."""


class DegenerateShape(ValueError):
    """The first shape is all in one place: nothing can be measured against it."""


@dataclass(frozen=True)
class Motion:
    """Where the one shape is at a frame: its pivot moved by (dx, dy), turned and resized there."""

    frame: float
    dx: float = 0.0
    dy: float = 0.0
    rotation: float = 0.0
    scale: float = 1.0


@dataclass(frozen=True)
class Between:
    """The frame between two keys where the motion and the straight line between the two shapes
    are furthest apart."""

    max_difference: float
    frame: int


@dataclass(frozen=True)
class Fit:
    base: tuple[Point, ...]
    """The first shape with the pivot as its origin."""
    pivot: XY
    motion: tuple[Motion, ...]
    errors: tuple[float, ...]
    """Pixels, for each frame of `motion`."""
    between: Between | None
    """None: no frame lies between two keys."""

    @property
    def max_error(self) -> float:
        return max(self.errors)

    def report(self, worst_above: float | None = None) -> dict[str, Any]:
        """What an op answers of the fit. With `worst_above`: `worst`, the frames further than
        that many pixels, the furthest first."""
        out: dict[str, Any] = {"maxError": round(self.max_error, 3)}
        if worst_above is not None:
            frames = (m.frame for m in self.motion)
            rows = sorted(zip(self.errors, frames, strict=True), key=lambda row: -row[0])
            out["worst"] = [
                {"frame": frame, "error": round(error, 3)}
                for error, frame in rows
                if error > worst_above
            ][:MAX_FRAMES_LISTED]
        if self.between is not None:
            apart = round(self.between.max_difference, 3)
            out["betweenKeys"] = {"maxDifference": apart, "frame": self.between.frame}
        return out


def is_one_place(places: Sequence[XY]) -> bool:
    middle = _mean(places)
    return all(math.dist(place, middle) <= _ONE_PLACE for place in places)


def sample(points: Sequence[Point]) -> list[XY]:
    """`SAMPLES_PER_SEGMENT` places of each segment of the closed outline, from its first point."""
    out: list[XY] = []
    for index, start in enumerate(points):
        end = points[(index + 1) % len(points)]
        x0, y0, x3, y3 = start[2], start[3], end[2], end[3]
        x1, y1 = _handle(start, start[4], start[5])
        x2, y2 = _handle(end, end[0], end[1])
        for step in range(SAMPLES_PER_SEGMENT):
            t = step / SAMPLES_PER_SEGMENT
            s = 1 - t
            a, b, c, d = s**3, 3 * s * s * t, 3 * s * t * t, t**3
            out.append((a * x0 + b * x1 + c * x2 + d * x3, a * y0 + b * y1 + c * y2 + d * y3))
    return out


def fit(shapes: Sequence[tuple[float, Sequence[Point]]], pivot: XY | None = None) -> Fit:
    """The first shape and the motion that comes closest to each of `shapes`, (frame, points) with
    the same number of points. The pivot is the mean of the first shape's points if not given.
    Raises `DegenerateShape`."""
    ordered = sorted(shapes, key=lambda shape: shape[0])
    first = ordered[0][1]
    if pivot is None:
        pivot = _mean([(point[2], point[3]) for point in first])
    base = tuple(
        (a, b, x - pivot[0], y - pivot[1], c, d) for a, b, x, y, c, d in (p[:6] for p in first)
    )
    around = sample(base)
    if is_one_place(around):
        raise DegenerateShape("the points of the first shape are all in one place")
    outlines = [sample(points) for _frame, points in ordered]
    motion: list[Motion] = []
    errors = []
    turned = 0.0
    for (frame, _points), outline in zip(ordered, outlines, strict=True):
        found = _closest(frame, around, outline, pivot, turned)
        turned = found.rotation
        motion.append(found)
        errors.append(_apart(_placed(around, found, pivot), outline))
    between = _between(around, pivot, motion, outlines)
    return Fit(base, pivot, tuple(motion), tuple(errors), between)


def axis_values(motion: Sequence[Motion], pivot: XY) -> dict[str, tuple[tuple[float, float], ...]]:
    """(frame, value) for each Axis channel that carries the motion of a shape written around
    `pivot`. The turn is counter-clockwise; the sign Flame wants is the caller's."""
    size = tuple((m.frame, 100 * m.scale) for m in motion)
    return {
        "position/x": tuple((m.frame, pivot[0] + m.dx) for m in motion),
        "position/y": tuple((m.frame, pivot[1] + m.dy) for m in motion),
        "rotation/z": tuple((m.frame, m.rotation) for m in motion),
        "scaling/x": size,
        "scaling/y": size,
    }


def _handle(point: Point, angle: float, length: float) -> XY:
    radians = math.radians(angle)
    return point[2] + length * math.cos(radians), point[3] + length * math.sin(radians)


def _mean(places: Sequence[XY]) -> XY:
    return (
        math.fsum(x for x, _ in places) / len(places),
        math.fsum(y for _, y in places) / len(places),
    )


def _closest(
    frame: float, around: Sequence[XY], outline: Sequence[XY], pivot: XY, previous: float
) -> Motion:
    """The least squares position, turn and size that take `around` to `outline`. The turn is the
    one within half a turn of `previous`."""
    (ux, uy), (vx, vy) = _mean(around), _mean(outline)
    along, across, spread = 0.0, 0.0, 0.0
    for (x, y), (p, q) in zip(around, outline, strict=True):
        x, y, p, q = x - ux, y - uy, p - vx, q - vy
        along += x * p + y * q
        across += x * q - y * p
        spread += x * x + y * y
    scale = math.hypot(along, across) / spread
    rotation = previous
    if round(scale, _DIGITS):
        angle = math.degrees(math.atan2(across, along))
        rotation = angle + 360 * round((previous - angle) / 360)
    ((x, y),) = _turned([(ux, uy)], rotation, scale)
    values = (vx - x - pivot[0], vy - y - pivot[1], rotation, scale)
    return Motion(frame, *(round(value, _DIGITS) for value in values))


def _turned(places: Sequence[XY], rotation: float, scale: float) -> list[XY]:
    radians = math.radians(rotation)
    cos, sin = scale * math.cos(radians), scale * math.sin(radians)
    return [(x * cos - y * sin, x * sin + y * cos) for x, y in places]


def _placed(around: Sequence[XY], motion: Motion, pivot: XY) -> list[XY]:
    x, y = pivot[0] + motion.dx, pivot[1] + motion.dy
    return [(x + p, y + q) for p, q in _turned(around, motion.rotation, motion.scale)]


def _apart(one: Sequence[XY], two: Sequence[XY]) -> float:
    return max(math.dist(a, b) for a, b in zip(one, two, strict=True))


def _frames_between(first: float, last: float) -> list[int]:
    low, high = math.floor(first) + 1, math.ceil(last) - 1
    count = high - low + 1
    if count <= MAX_FRAMES_BETWEEN:
        return list(range(low, high + 1))
    step = (count - 1) / (MAX_FRAMES_BETWEEN - 1)
    return [low + round(index * step) for index in range(MAX_FRAMES_BETWEEN)]


def _mix(a: float, b: float, share: float) -> float:
    return a + (b - a) * share


def _between(
    around: Sequence[XY],
    pivot: XY,
    motion: Sequence[Motion],
    outlines: Sequence[Sequence[XY]],
) -> Between | None:
    """With the keys of the motion and the shapes both interpolated in a straight line."""
    worst: Between | None = None
    for (one, first), (two, second) in pairwise(zip(motion, outlines, strict=True)):
        for frame in _frames_between(one.frame, two.frame):
            share = (frame - one.frame) / (two.frame - one.frame)
            moved = Motion(
                frame,
                _mix(one.dx, two.dx, share),
                _mix(one.dy, two.dy, share),
                _mix(one.rotation, two.rotation, share),
                _mix(one.scale, two.scale, share),
            )
            shape = [
                (_mix(x, p, share), _mix(y, q, share))
                for (x, y), (p, q) in zip(first, second, strict=True)
            ]
            apart = round(_apart(_placed(around, moved, pivot), shape), _DIGITS)
            if worst is None or apart > worst.max_difference:
                worst = Between(apart, frame)
    return worst
