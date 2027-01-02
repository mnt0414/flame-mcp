"""Rewrite the points of one GMask in a saved `.mask` or `.action` setup, and compare what Flame
saved after the load with what was asked for.

A keyed shape is held in three places that must agree: the numbered shapes, the keys of the `shape`
channel, whose values are those numbers, and the count of the points. They are always written
together. The reading side is `setup_shapes`; the channel is written by `setup_write`. No Flame
here."""

from __future__ import annotations

import math
import re
import struct
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import pairwise
from typing import Any, Final

from flame_mcp import setup_write
from flame_mcp.setup_channels import SetupFormatError, number
from flame_mcp.setup_shapes import (
    NUMBERS_PER_GRADIENT,
    NUMBERS_PER_POINT,
    GradientPoint,
    Mask,
    Point,
    mask_span,
    read_mask,
)
from flame_mcp.setup_write import MIN_FRAME_STEP, as_text, close, is_number

MIN_POINTS: Final[int] = 2
"""Two points with tangents are an outline."""
MAX_WRITE_POINTS: Final[int] = 5000
"""Points of all the shapes of one call together."""
SHAPE_CHANNEL: Final[str] = "shape"
ANGLE_TOLERANCE: Final[float] = 1e-3
_LOCKS: Final[tuple[str, ...]] = ("IsLocked yes", "LockSpline yes")
_WRITTEN: Final[Mapping[str, str]] = {
    "DegreeAngles yes": "the angles are not read as degrees",
    "Closure 1": "the spline is open",
}
"""Written with the points: a new GMask has 0 for the second. The first is `no` until Flame has
loaded the mask once; the angles are degrees either way. The reason is for when it does not hold."""
_CAMERA_CHANNELS: Final[tuple[str, ...]] = ("position/z", "near", "far")
MAX_GRADIENT: Final[int] = 200
AT_TOLERANCE: Final[float] = 1e-5
_POINT_FIELDS: Final[frozenset[str]] = frozenset({"x", "y", "in", "out"})


@dataclass(frozen=True)
class Outline:
    """The shape asked for: one that does not change (`frame` is None), or one for each key."""

    shapes: tuple[tuple[float | None, tuple[Point, ...]], ...]
    gradient: tuple[GradientPoint, ...] | None = None
    """None: the one the mask has."""

    @property
    def points(self) -> tuple[Point, ...]:
        return self.shapes[0][1]


def _tangent(raw: Any) -> tuple[float, float] | None:
    if not isinstance(raw, list | tuple) or len(raw) != 2 or not all(is_number(n) for n in raw):
        return None
    angle, length = raw
    return (float(angle), float(length)) if length >= 0 else None


def _point(raw: Any) -> Point | str:
    if not isinstance(raw, Mapping) or not {"x", "y"} <= set(raw) <= _POINT_FIELDS:
        return "a point is {x, y} with in and out as [angle, length] if it is curved"
    if not is_number(raw["x"]) or not is_number(raw["y"]):
        return "x and y must be finite numbers"
    before, after = _tangent(raw.get("in", (0, 0))), _tangent(raw.get("out", (0, 0)))
    if before is None or after is None:
        return "in and out are [angle, length], the length not negative"
    return (*before, float(raw["x"]), float(raw["y"]), *after)


def _points(raw: Any, where: str) -> tuple[tuple[Point, ...], list[str]]:
    if not isinstance(raw, list | tuple) or len(raw) < MIN_POINTS:
        return (), [f"{where} must be a list of at least {MIN_POINTS} points"]
    points: list[Point] = []
    for index, item in enumerate(raw):
        point = _point(item)
        if isinstance(point, str):
            return (), [f"{where}[{index}]: {point}"]
        points.append(point)
    return tuple(points), []


def read_keyed(raw: Any) -> tuple[Outline | None, list[str]]:
    if not isinstance(raw, list | tuple) or not raw:
        return None, ["shapes must be a list of at least one {frame, points}"]
    shapes: list[tuple[float, tuple[Point, ...]]] = []
    problems = []
    for index, item in enumerate(raw):
        where = f"shapes[{index}]"
        if not isinstance(item, Mapping) or set(item) - {"index"} != {"frame", "points"}:
            problems.append(f"{where} must be {{frame, points}}")
        elif not is_number(item["frame"]):
            problems.append(f"{where}: frame must be a finite number")
        else:
            points, wrong = _points(item["points"], f"{where}.points")
            problems += wrong
            shapes.append((float(item["frame"]), points))
    if problems:
        return None, problems
    shapes.sort(key=lambda shape: shape[0])
    problems += [
        f"frame {two:g} has two shapes"
        for (one, _), (two, _) in pairwise(shapes)
        if two - one < MIN_FRAME_STEP
    ]
    counts = sorted({len(points) for _frame, points in shapes})
    if len(counts) > 1:
        problems.append(f"every shape needs the same number of points, got {counts}")
    return Outline(tuple(shapes)), problems


def _same_place(a: float, b: float) -> bool:
    """Flame holds the place in single precision, so what it says back is off by its size."""
    return math.isclose(a, b, rel_tol=1e-6, abs_tol=AT_TOLERANCE)


def _gradient(raw: Any, count: int) -> tuple[tuple[GradientPoint, ...], list[str]]:
    if not isinstance(raw, list | tuple) or len(raw) > MAX_GRADIENT:
        return (), [f"gradient must be a list of at most {MAX_GRADIENT} {{at, width}}"]
    points = []
    for index, item in enumerate(raw):
        if (
            not isinstance(item, Mapping)
            or set(item) != {"at", "width"}
            or not all(is_number(number) for number in item.values())
        ):
            return (), [f"gradient[{index}] must be {{at, width}}, two finite numbers"]
        if not -count <= item["at"] <= 2 * count:
            return (), [f"gradient[{index}]: at is the number of one of the {count} points"]
        at = float(item["at"]) % count
        round_again = _same_place(at, count)
        points.append(GradientPoint(0.0 if round_again else at, float(item["width"])))
    points.sort(key=lambda point: point.at)
    problems = [
        f"gradient has two points at {two.at:g}"
        for one, two in pairwise(points)
        if _same_place(one.at, two.at)
    ]
    return tuple(points), problems


def read_outline(
    points: Any, shapes: Any, gradient: Any = None
) -> tuple[Outline | None, list[str]]:
    """The shape asked for, and what is wrong with the arguments."""
    if (points is None) == (shapes is None):
        return None, ["give exactly one of points and shapes"]
    if shapes is not None:
        outline, problems = read_keyed(shapes)
    else:
        read, problems = _points(points, "points")
        outline = Outline(((None, read),))
    if outline is not None:
        total = sum(len(shape) for _frame, shape in outline.shapes)
        if total > MAX_WRITE_POINTS:
            problems.append(f"{total} points in all; one call writes at most {MAX_WRITE_POINTS}")
    if outline is not None and not problems and gradient is not None:
        soft, problems = _gradient(gradient, len(outline.points))
        outline = replace(outline, gradient=soft)
    return (None if problems else outline), problems


def _find(lines: Sequence[str], span: tuple[int, int], head: str) -> int:
    for index in range(*span):
        if lines[index].split(" ", 1)[0].strip() == head:
            return index
    raise SetupFormatError(f"the mask has no {head} line")


def _sections(lines: Sequence[str], span: tuple[int, int]) -> list[tuple[int, int]]:
    """The first two shape sections, `CurrentShape` to `InterpolationType`, both included: the
    points, and the offsets added to them."""
    out: list[tuple[int, int]] = []
    at = span[0]
    for _ in range(2):
        start = _find(lines, (at, span[1]), "CurrentShape")
        at = _find(lines, (start, span[1]), "InterpolationType") + 1
        out.append((start, at))
    return out


def _gradient_span(lines: Sequence[str], span: tuple[int, int]) -> tuple[int, int]:
    """The ValueCount line of the third section and its Value lines."""
    start = _find(lines, (_sections(lines, span)[1][1], span[1]), "ValueCount")
    return start, _find(lines, (start, span[1]), "Shapes")


def _with_gradient(lines: list[str], name: str, gradient: Sequence[GradientPoint]) -> list[str]:
    span = mask_span(lines, name)
    start, end = _gradient_span(lines, span)
    tab = lines[start].split("ValueCount")[0]
    values = [f"{tab}Value {as_text(n)}" for point in gradient for n in (point.at, point.width)]
    count = f"{tab}ValueCount {NUMBERS_PER_GRADIENT * len(gradient)}"
    out = [*lines[:start], count, *values, *lines[end:]]
    out[_find(out, span, "GradientCount")] = f"{tab}GradientCount {len(gradient)}"
    return out


def _point_lines(tab: str, points: Sequence[Point]) -> list[str]:
    return [
        f"{tab}VertexCount {len(points)}",
        *(f"{tab}PointData {as_text(float(n))}" for point in points for n in point),
        f"{tab}IndexesCount {len(points)}",
        *(f"{tab}Indexes {2 * index + 1}" for index in range(len(points))),
    ]


def _section_lines(
    tab: str, current: Sequence[Point], keyed: Sequence[tuple[float, Sequence[Point]]]
) -> list[str]:
    out = [f"{tab}CurrentShape", *_point_lines(tab, current), f"{tab}Shapes {len(keyed)}"]
    for index, (frame, points) in enumerate(keyed):
        out += [
            f"{tab}\tShape {index}",
            f"{tab}\t\tFrame {as_text(frame)}",
            f"{tab}\t\tIndex {index}",
            *_point_lines(f"{tab}\t\t", points),
        ]
    return [*out, f"{tab}InterpolationType 0"]


def _why_not(
    lines: Sequence[str], span: tuple[int, int], mask: Mask, count: int, overwrite: bool
) -> str | None:
    """Why the points of the mask are not replaced."""
    block = [line.strip() for line in lines[span[0] : span[1]]]
    locked = [lock.split()[0] for lock in _LOCKS if lock in block]
    if locked:
        return f"the mask is locked in Flame ({', '.join(locked)})"
    if "ShapeAnimation no" in block:
        return "the animation of the shape is turned off in Flame (ShapeAnimation)"
    if not mask.current and not mask.shapes:
        return None
    if not overwrite:
        return (
            f"the mask already has {len(mask.current)} points and {len(mask.shapes)} keyed "
            "shapes: make a new GMask, or pass overwrite=true to replace them"
        )
    if len(mask.current) != count or any(len(shape.points) != count for shape in mask.shapes):
        return (
            f"the mask has {len(mask.current)} points and {count} were given: the number of points "
            "of a mask that has some is not changed. Make a new GMask"
        )
    if any(line.startswith("InterpolationType ") and line[-2:] != " 0" for line in block):
        return "its shapes are not interpolated in a straight line (InterpolationType)"
    if mask.gradient_frames:
        return "its gradient has keyed shapes of its own"
    if mask.has_offsets:
        return "the mask has offsets on its points (a tracked shape)"
    return None


def _held_outside(text: str, name: str) -> str:
    """The first and the last shape hold before and after the keys. `linear` does the same with
    whole shapes; a channel that repeats is not changed without being asked."""
    lines = text.split("\n")
    span = mask_span(lines, name)
    start = next(i for i in range(*span) if lines[i].strip() == f"Channel {SHAPE_CHANNEL}")
    at = _find(lines, (start, span[1]), "Extrapolation")
    tab, _, value = lines[at].partition("Extrapolation ")
    if value.strip() not in ("constant", "linear"):
        raise SetupFormatError(f"the shapes repeat outside their keys (Extrapolation {value})")
    lines[at] = f"{tab}Extrapolation constant"
    return "\n".join(lines)


def _single(value: float) -> str:
    """The number as Flame saves it: single precision, nine decimals."""
    (single,) = struct.unpack("f", struct.pack("f", value))
    return f"{single:.9f}"


def with_frame(text: str, width: int, height: int) -> str:
    """`text` with the frame in its header set to a picture of square pixels, and the cameras with
    it. The three of the header belong together: with the ratio of another frame Flame moves the
    points when it renders. A camera stands where the height of the frame fills its view: one that
    stays where it was draws everything larger or smaller, by the ratio of the two heights."""
    head, node, rest = text.partition("\nNode ")
    before = re.search(r"(?m)^FrameHeight (\S+)", head)
    if before is None or not number(before[1]) > 0:
        raise SetupFormatError("the header of the saved setup has no FrameHeight above 0")
    frame = {
        "FrameWidth": str(width),
        "FrameHeight": str(height),
        "FrameAspectRatio": _single(width / height),
    }
    for key, value in frame.items():
        head, count = re.subn(rf"(?m)^{key} .*$", f"{key} {value}", head)
        if count != 1:
            raise SetupFormatError(f"the header of the saved setup has {count} {key}, not one")
    return head + _with_cameras(node + rest, height / number(before[1]))


def _with_cameras(nodes: str, ratio: float) -> str:
    """The distance and the two ends of the view of every camera, times `ratio`."""
    if ratio == 1:
        return nodes
    parts = re.split(r"(?m)^(?=Node )", nodes)
    cameras = [i for i, part in enumerate(parts) if re.match(r"Node Camera\s*\n", part)]
    if not cameras:
        raise SetupFormatError("the saved setup has no camera to fit to another frame")
    for index in cameras:
        for channel in _CAMERA_CHANNELS:
            parts[index] = _scaled_constant(parts[index], channel, ratio)
    return "".join(parts)


def _scaled_constant(node: str, channel: str, ratio: float) -> str:
    start = rf"(?m)^[ \t]*Channel {channel}[ \t]*\n"
    spans = [(m.end(), node.find("End", m.end())) for m in re.finditer(start, node)]
    body = node[slice(*spans[0])] if len(spans) == 1 else ""
    values = re.findall(r"(?m)^[ \t]*Value (\S+)", body)
    if len(values) != 1 or re.search(r"(?m)^[ \t]*Size ", body):
        raise SetupFormatError(
            f"a camera of the saved setup has no single constant {channel}, so the frame cannot be "
            "changed"
        )
    scaled = body.replace(f"Value {values[0]}", f"Value {_single(number(values[0]) * ratio)}")
    return node[: spans[0][0]] + scaled + node[spans[0][1] :]


def frame_differs(wanted: Mask, got: Mask) -> str | None:
    """Why the frame Flame saved is not the one that was loaded."""
    asked, held = (
        (mask.frame_width, mask.frame_height, mask.frame_ratio) for mask in (wanted, got)
    )
    if all(a == b or (a and b and close(a, b)) for a, b in zip(asked, held, strict=True)):
        return None
    return f"width, height and aspect ratio are {list(held)}, asked for {list(asked)}"


def edit(text: str, name: str, outline: Outline, overwrite: bool = False) -> str:
    """`text` with the points of the GMask replaced, its spline closed and the keys of its `shape`
    channel made to match. Raises `SetupFormatError`."""
    before = read_mask(text, name)
    lines = text.split("\n")
    span = mask_span(lines, name)
    count = len(outline.points)
    why = _why_not(lines, span, before, count, overwrite)
    if why is not None:
        raise SetupFormatError(why)
    zeros: Point = (0.0,) * NUMBERS_PER_POINT
    keyed = [(frame, points) for frame, points in outline.shapes if frame is not None]
    blocks: list[tuple[Sequence[Point], list[tuple[float, tuple[Point, ...]]]]] = [
        (outline.points, keyed),
        ([zeros] * count, []),
    ]
    sections = _sections(lines, span)
    for wanted in (f"VertexCount {count}", *_WRITTEN):
        head = wanted.split()[0]
        at = _find(lines, span, head)
        lines[at] = f"{lines[at].split(head)[0]}{wanted}"
    for (start, end), block in reversed(list(zip(sections, blocks, strict=True))):
        lines[start:end] = _section_lines(lines[start].split("CurrentShape")[0], *block)
    if outline.gradient is not None:
        lines = _with_gradient(lines, name, outline.gradient)
    keys = tuple((frame, float(index)) for index, (frame, _points) in enumerate(keyed))
    change = setup_write.Keys(keys, value_lock=True) if keys else setup_write.Constant(0.0)
    edited = setup_write.edit("\n".join(lines), name, {SHAPE_CHANNEL: change})
    if keyed:
        edited = _held_outside(edited, name)
    if _says(text, name, "Closure 1") and not _differences(before, read_mask(edited, name)):
        raise SetupFormatError("nothing to change: the mask already is as asked")
    return edited


def _same_angle(a: float, b: float) -> bool:
    return abs((a - b + 180) % 360 - 180) <= ANGLE_TOLERANCE


def _same_point(a: Point, b: Point) -> bool:
    if not all(close(a[i], b[i]) for i in (1, 2, 3, 5)):
        return False
    return all(a[length] == 0 or _same_angle(a[at], b[at]) for at, length in ((0, 1), (4, 5)))


def _points_differ(wanted: Sequence[Point], got: Sequence[Point]) -> str | None:
    if len(wanted) != len(got):
        return f"it has {len(got)} points, asked for {len(wanted)}"
    for index, (a, b) in enumerate(zip(wanted, got, strict=True)):
        if not _same_point(a, b):
            return f"point {index} is {list(b)}, asked for {list(a)}"
    return None


def _gradient_differs(wanted: Mask, got: Mask) -> str | None:
    if len(wanted.gradient) != len(got.gradient):
        return f"it has {len(got.gradient)} gradient points, asked for {len(wanted.gradient)}"
    for index, (a, b) in enumerate(zip(wanted.gradient, got.gradient, strict=True)):
        if not _same_place(a.at, b.at) or not close(a.width, b.width):
            return f"gradient point {index} is {[b.at, b.width]}, asked for {[a.at, a.width]}"
    return None


def _differences(wanted: Mask, got: Mask) -> dict[str, str]:
    """How `got` differs. The current shape of a mask with keyed shapes is the one of the frame
    Flame is on, so only the number of its points is compared."""
    out: dict[str, str] = {}
    if len(wanted.shapes) != len(got.shapes):
        return {"shapes": f"it has {len(got.shapes)} shapes, asked for {len(wanted.shapes)}"}
    soft = _gradient_differs(wanted, got)
    if soft:
        out["gradient"] = soft
    if not wanted.shapes:
        why = _points_differ(wanted.current, got.current)
        return out | ({"points": why} if why else {})
    if len(wanted.current) != len(got.current):
        out["points"] = f"it has {len(got.current)} points, asked for {len(wanted.current)}"
    for a, b in zip(wanted.shapes, got.shapes, strict=True):
        why = _points_differ(a.points, b.points)
        if a.index != b.index or abs(a.frame - b.frame) >= MIN_FRAME_STEP:
            why = f"it is shape {b.index} at frame {b.frame}, asked for shape {a.index}"
        if why:
            out[f"frame {a.frame}"] = why
    return out


def _says(text: str, name: str, wanted: str) -> bool:
    """The mask has the line `wanted`, the first one that starts with its first word."""
    lines = text.split("\n")
    return lines[_find(lines, mask_span(lines, name), wanted.split()[0])].strip() == wanted


def judge(edited: str, after: str, name: str) -> setup_write.Verdict:
    """What Flame saved after the load against what was loaded, the `shape` channel included."""
    verdict = setup_write.judge(
        setup_write.by_place(edited), setup_write.by_place(after), name, [SHAPE_CHANNEL]
    )
    wrong = _differences(read_mask(edited, name), read_mask(after, name))
    for wanted, why in _WRITTEN.items():
        if not _says(after, name, wanted):
            wrong[wanted.split()[0]] = why
    return setup_write.Verdict({**verdict.mismatched, **wrong}, verdict.normalized, verdict.others)


def summary(mask: Mask) -> dict[str, Any]:
    """The state of a mask, short enough to answer before and after a write."""
    return {
        "pointCount": len(mask.current),
        "shapeFrames": [shape.frame for shape in mask.shapes],
        "gradientPoints": len(mask.gradient),
    }


def outside_shape(text: str, name: str) -> str:
    """The lines that belong to no channel and not to the points or the gradient of this mask."""
    lines = text.split("\n")
    span = mask_span(lines, name)
    start, end = _sections(lines, span)[0]
    first, last = _gradient_span(lines, span)
    kept = [*lines[:start], *lines[end:first], *lines[last:]]
    return setup_write.outside_channels("\n".join(kept))
