"""Read the points of a GMask in a saved `.mask` or `.action` setup.

A point is six numbers, `PointData` lines in a row: the angle and length of the tangent on the way
in, x, y, and the angle and length of the tangent on the way out. A mask has its current shape and,
when the shape is animated, one numbered shape for each key of its `shape` channel. Its gradient
points make the edge soft. The numbers are
given as the file has them. Anything that does not add up raises `ShapeError`: a mask is not
returned with points missing."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Final

from flame_mcp.setup_channels import SetupFormatError, number

Point = tuple[float, ...]

NUMBERS_PER_POINT: Final[int] = 6
NUMBERS_PER_GRADIENT: Final[int] = 2


NEW_MASK: Final[Mapping[str, str]] = {
    "IsLocked": "no",
    "LockSpline": "no",
    "ShapeAnimation": "yes",
    "InterpolationType": "0",
    "EnableKeyer": "no",
    "BlendModel": "3",
    "FlameBlendType": "0",
    "GMaskType": "0",
    "PolysplineHole": "no",
}
"""Settings of a mask that can change its matte, as a new mask has them. No op writes them."""


class ShapeError(SetupFormatError):
    """The mask is not there, or its shape cannot be read."""


@dataclass(frozen=True)
class KeyedShape:
    index: int
    """The value of the `shape` channel's key that shows this shape."""
    frame: float
    points: tuple[Point, ...]


@dataclass(frozen=True)
class GradientPoint:
    """The soft edge at one place of the spline; between two of them the width changes smoothly."""

    at: float
    """The number of a point, with a fraction for a place on the way to the next one."""
    width: float
    """Pixels from the spline to where the matte is 0 (outwards), or to where it is 1 (negative:
    inwards)."""


@dataclass(frozen=True)
class Mask:
    frame_width: float | None
    frame_height: float | None
    frame_ratio: float | None
    """Width by height, held apart from the two."""
    current: tuple[Point, ...]
    shapes: tuple[KeyedShape, ...]
    gradient: tuple[GradientPoint, ...]
    gradient_frames: tuple[float, ...]
    """Where the gradient has keyed shapes of its own."""
    closed: bool
    inverted: bool
    has_offsets: bool
    """Its points are moved one by one, by a second list of shapes (a tracked shape)."""
    other_settings: Mapping[str, str]
    """The settings of `NEW_MASK` that are not as in a new mask."""


class _Lines:
    """The `Key value` lines of one node, taken in order."""

    def __init__(self, lines: list[str]) -> None:
        self._lines: Iterator[str] = iter(lines)

    def take(self, key: str) -> float:
        line = next(self._lines, "").strip()
        head, _, rest = line.partition(" ")
        if head != key:
            raise ShapeError(f"expected a {key} line, found {line!r}")
        try:
            return number(rest)
        except SetupFormatError as exc:
            raise ShapeError(f"{key}: {exc}") from None

    def skip_past(self, wanted: str) -> None:
        for line in self._lines:
            if line.strip() == wanted:
                return
        raise ShapeError(f"the mask has no {wanted} line")


def _points(lines: _Lines) -> tuple[Point, ...]:
    count = int(lines.take("VertexCount"))
    points = tuple(
        tuple(lines.take("PointData") for _ in range(NUMBERS_PER_POINT)) for _ in range(count)
    )
    for _ in range(int(lines.take("IndexesCount"))):
        lines.take("Indexes")
    return points


def _keyed_shape(lines: _Lines) -> KeyedShape:
    lines.take("Shape")
    frame, index = lines.take("Frame"), int(lines.take("Index"))
    return KeyedShape(index=index, frame=frame, points=_points(lines))


def _mask_starts(lines: list[str], name: str) -> list[int]:
    return [
        i
        for i, line in enumerate(lines[:-1])
        if line.rstrip() == "Node GMask" and lines[i + 1].strip() == f"Name {name}"
    ]


def has_mask(text: str, name: str) -> bool:
    return "Node GMask" in text and _mask_starts(text.splitlines(), name) != []


def mask_span(lines: list[str], name: str) -> tuple[int, int]:
    """The first line of the GMask and the line of its End. Raises `ShapeError`."""
    starts = _mask_starts(lines, name)
    if not starts:
        raise ShapeError(f"there is no GMask named {name!r} in the setup")
    if len(starts) > 1:
        raise ShapeError(f"there are {len(starts)} GMask nodes named {name!r} in the setup")
    start = starts[0]
    end = next((i for i in range(start, len(lines)) if lines[i].rstrip() == "End"), len(lines))
    return start, end


def _gradient_values(lines: _Lines) -> tuple[GradientPoint, ...]:
    count = int(lines.take("ValueCount"))
    if count % NUMBERS_PER_GRADIENT:
        raise ShapeError(f"the gradient has {count} numbers")
    pairs = [(lines.take("Value"), lines.take("Value")) for _ in range(count // 2)]
    return tuple(GradientPoint(at, width) for at, width in pairs)


def _read_gradient(lines: list[str]) -> tuple[tuple[GradientPoint, ...], tuple[float, ...]]:
    """The third section of a mask: the current gradient and the frames of its keyed shapes."""
    reader = _Lines(lines)
    for _ in range(3):
        reader.skip_past("CurrentShape")
    current = _gradient_values(reader)
    frames = []
    for _ in range(int(reader.take("Shapes"))):
        reader.take("Shape")
        frames.append(reader.take("Frame"))
        reader.take("Index")
        _gradient_values(reader)
    if f"GradientCount {len(current)}" not in (line.strip() for line in lines):
        raise ShapeError(f"the gradient has {len(current)} points and not its GradientCount")
    return current, tuple(frames)


def _header_number(lines: list[str], key: str) -> float | None:
    for line in lines:
        if line.startswith("Node "):
            return None
        if line.startswith(key + " "):
            return number(line[len(key) + 1 :])
    return None


def has_points(text: str) -> bool:
    """Whether any mask of a line-form setup has points."""
    counts = (line.split() for line in text.splitlines() if line.strip().startswith("VertexCount "))
    return any(count[1] != "0" for count in counts)


def read_points(lines: list[str]) -> tuple[tuple[Point, ...], tuple[KeyedShape, ...]]:
    """The current points and the keyed shapes of the first shape section in `lines`."""
    reader = _Lines(lines)
    reader.skip_past("CurrentShape")
    current = _points(reader)
    shapes = tuple(_keyed_shape(reader) for _ in range(int(reader.take("Shapes"))))
    reader.take("InterpolationType")
    return current, shapes


def _has_offsets(block: list[str]) -> bool:
    first = next(i for i, line in enumerate(block) if line.strip() == "CurrentShape")
    offsets, shapes = read_points(block[first + 1 :])
    return shapes != () or any(n != 0 for point in offsets for n in point)


def read_mask(text: str, name: str) -> Mask:
    """The GMask `name` of a line-form setup. Raises `ShapeError`."""
    lines = text.splitlines()
    start, end = mask_span(lines, name)
    block = lines[start:end]
    if f"VertexTupleSize {NUMBERS_PER_POINT}" not in (line.strip() for line in block):
        raise ShapeError(f"the mask does not have {NUMBERS_PER_POINT} numbers a point")
    current, shapes = read_points(block)
    gradient, gradient_frames = _read_gradient(block)
    settings = [line.split(maxsplit=1) for line in block if len(line.split()) == 2]
    held = {head: value.strip() for head, value in reversed(settings)}
    return Mask(
        frame_width=_header_number(lines, "FrameWidth"),
        frame_height=_header_number(lines, "FrameHeight"),
        frame_ratio=_header_number(lines, "FrameAspectRatio"),
        current=current,
        shapes=shapes,
        gradient=gradient,
        gradient_frames=gradient_frames,
        closed=held.get("Closure") != "0",
        inverted=held.get("Invert") == "yes",
        has_offsets=_has_offsets(block),
        other_settings={
            head: held[head] for head, new in NEW_MASK.items() if held.get(head, new) != new
        },
    )
