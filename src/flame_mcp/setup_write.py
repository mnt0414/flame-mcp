"""Rewrite the named channels of one inner node in a saved Action / GMask Tracer setup, and compare
what Flame saved after the load with what was asked for.

Works on the lines of the channels asked for: every other line stays byte for byte. This is the line
form (`.mask`, `.action`); `setup_write_xml` writes the other one and shares what a change is.
The reading side is `setup_channels`. No Flame here."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import cached_property
from itertools import pairwise
from typing import Any, Final

from flame_mcp import setup_names
from flame_mcp.setup_channels import Channel, Key, SetupFormatError, is_curve_at, number, parse

MAX_CHANNELS: Final[int] = 100
MAX_WRITE_KEYS: Final[int] = 5000
"""Keys of all the channels of one call together."""
REFUSED_CHANNELS: Final[Mapping[str, str]] = {
    name: "its keys belong to the shapes of the mask, so they cannot be written on their own"
    for name in ("shape", "track_shape")
}
UNWRITABLE_FIELDS: Final[Mapping[str, str]] = {
    "Expression": "an expression drives it",
    "Locked": "it is locked in Flame",
}
FRAME_THIRD: Final[float] = 1 / 3
LONE_HANDLE: Final[float] = 0.25
"""Length in frames of the handles of a channel with one key."""
MIN_FRAME_STEP: Final[float] = 1e-3
"""Two keys closer than this are one key asked for twice."""
LEVELS: Final[int] = 255
"""Flame can turn some numbers into 8 bits on a load: the points of a curve, an offset."""
RELATIVE_TOLERANCE: Final[float] = 1e-6
ABSOLUTE_TOLERANCE: Final[float] = 1e-6
"""Flame keeps the numbers in single precision. A frame is compared with `MIN_FRAME_STEP` instead: a
relative tolerance would take two frames of a group that starts at 108000 for one."""
NO_CURVE: Final[str] = "it is not a colour curve: it takes a number, keys or a scale"
NO_VALUE: Final[str] = "it holds no value"
EXTRAPOLATIONS: Final[tuple[str, ...]] = ("constant", "linear")
LARGEST: Final[float] = 3.4e38
"""What fits in single precision."""


@dataclass(frozen=True)
class Constant:
    value: float


@dataclass(frozen=True)
class Switch:
    on: bool


@dataclass(frozen=True)
class Option:
    """A menu entry by its title; `node.write_channels` makes it a `Constant` before the edit."""

    title: str


@dataclass(frozen=True)
class Keys:
    pairs: tuple[tuple[float, float], ...]
    """(frame, value), in the order of the frames."""
    value_lock: bool = False
    """The keys of a mask's `shape` channel: their values number the shapes."""
    extrapolation: str | None = None
    """What the channel does outside its keys; None: as before."""


@dataclass(frozen=True)
class ScaleOffset:
    scale: float
    offset: float


@dataclass(frozen=True)
class Points:
    """A colour curve, from left to right."""

    pairs: tuple[tuple[float, float], ...]


OverTime = Constant | Keys | ScaleOffset
"""What a channel takes that has a value over time."""
Change = Constant | Switch | Keys | ScaleOffset | Points
Asked = Change | Option


@dataclass(frozen=True)
class Verdict:
    mismatched: dict[str, str]
    """Channel -> how its keys or value differ from the ones asked for."""
    normalized: list[str]
    """Channels whose values are as asked and whose handles or modes Flame wrote another way."""
    others: list[str]
    """`<inner node>: <channel>` of every channel that was not asked for and differs."""


def is_number(value: Any) -> bool:
    if not isinstance(value, int | float) or isinstance(value, bool):
        return False
    return -LARGEST <= value <= LARGEST


def _keys_of(raw: Any) -> Keys | str:
    if not isinstance(raw, list | tuple) or not raw:
        return "keys must be a list of at least one [frame, value] pair"
    for pair in raw:
        if (
            not isinstance(pair, list | tuple)
            or len(pair) != 2
            or not all(is_number(n) for n in pair)
        ):
            return f"a key is a [frame, value] pair of finite numbers, got {pair!r}"
    pairs = sorted((float(frame), float(value)) for frame, value in raw)
    for (one, _), (two, _) in pairwise(pairs):
        if two - one < MIN_FRAME_STEP:
            return f"frame {two:g} has two keys"
    return Keys(tuple(pairs))


def _points_of(raw: Any) -> Points | str:
    """Flame can turn a point into 8 bits, and two within one level would be one."""
    keys = _keys_of(raw)
    if isinstance(keys, str):
        return keys.replace("keys must be", "points must be").replace("[frame, value]", "[x, y]")
    if keys.pairs[0][0] < 0 or keys.pairs[-1][0] > 1:
        return "x of a point is from 0 to 1"
    if len(keys.pairs) < 2:
        return "a curve has two points or more"
    if any(level(a) == level(b) for (a, _), (b, _) in pairwise(keys.pairs)):
        return "two points are less than 1/255 apart"
    return Points(keys.pairs)


def level(value: float) -> int:
    return math.floor(value * LEVELS + 0.5)


def _change_of(raw: Any) -> Asked | str:
    if not isinstance(raw, Mapping):
        return "a change is an object: {value}, {option}, {keys}, {scale, offset} or {points}"
    names = set(raw)
    if names == {"value"}:
        value = raw["value"]
        if isinstance(value, bool):
            return Switch(value)
        return Constant(float(value)) if is_number(value) else "value must be a finite number"
    if names == {"option"}:
        title = raw["option"]
        is_title = isinstance(title, str) and title.strip() != ""
        return Option(title) if is_title else "option must be the title of a menu entry"
    if names == {"points"}:
        return _points_of(raw["points"])
    if "keys" in names and names <= {"keys", "extrapolation"}:
        keys = _keys_of(raw["keys"])
        outside = raw.get("extrapolation")
        if isinstance(keys, str) or outside is None:
            return keys
        if outside not in EXTRAPOLATIONS:
            return f"extrapolation is one of {list(EXTRAPOLATIONS)}"
        return replace(keys, extrapolation=outside)
    if names and names <= {"scale", "offset"}:
        scale, offset = raw.get("scale", 1), raw.get("offset", 0)
        if not is_number(scale) or not is_number(offset):
            return "scale and offset must be finite numbers"
        return ScaleOffset(float(scale), float(offset))
    given = sorted(map(str, names))
    return f"give exactly one of value, option, keys, points, or scale / offset (got {given})"


def read_changes(raw: Any) -> tuple[dict[str, Change], list[str]]:
    """The changes asked for by channel name, and what is wrong with the argument."""
    asked, problems = read_asked(raw)
    changes = {name: change for name, change in asked.items() if not isinstance(change, Option)}
    titled = sorted(asked.keys() - changes.keys())
    if titled:
        problems.append(f"option is for a setting of a node, not for {titled}")
    return changes, problems


def read_asked(raw: Any) -> tuple[dict[str, Asked], list[str]]:
    """As `read_changes`, with the menu entries that are given by their title."""
    if not isinstance(raw, Mapping) or not 1 <= len(raw) <= MAX_CHANNELS:
        return {}, [f"channels must be an object of 1 to {MAX_CHANNELS} channels"]
    changes: dict[str, Asked] = {}
    problems = []
    for name, asked in raw.items():
        change = REFUSED_CHANNELS.get(name) or _change_of(asked)
        if isinstance(change, str):
            problems.append(f"{name}: {change}")
        else:
            changes[name] = change
    total = sum(len(c.pairs) for c in changes.values() if isinstance(c, Keys | Points))
    if total > MAX_WRITE_KEYS:
        problems.append(f"{total} keys in all; one call writes at most {MAX_WRITE_KEYS}")
    return changes, problems


def as_text(value: float) -> str:
    if not is_number(value):
        raise SetupFormatError(f"{value:g} is too large for Flame")
    return str(int(value)) if value.is_integer() else f"{value:.9f}"


def inner_span(lines: Sequence[str], inner: str) -> tuple[int, int]:
    starts = [
        i
        for i, line in enumerate(lines[:-1])
        if line.startswith("Node ") and lines[i + 1].strip() == f"Name {inner}"
    ]
    if len(starts) != 1:
        raise SetupFormatError(f"the setup has {len(starts)} inner nodes named {inner!r}, not one")
    for end in range(starts[0], len(lines)):
        if lines[end].rstrip() == "End":
            return starts[0], end
    raise SetupFormatError(f"the file ends inside the node {inner!r}")


def _channel_span(lines: Sequence[str], span: tuple[int, int], name: str) -> tuple[int, int]:
    found = [i for i in range(*span) if lines[i].strip() == f"Channel {name}"]
    if not found:
        raise SetupFormatError(f"there is no channel {name!r}")
    if len(found) > 1:
        raise SetupFormatError(f"{len(found)} channels are named {name!r}")
    end = _end_of_channel(lines, found[0], span[1])
    if end is None:
        raise SetupFormatError(f"the channel {name!r} has no End")
    return found[0], end


def _end_of_channel(lines: Sequence[str], start: int, stop: int) -> int | None:
    last = f"{_indent(lines[start])}\tEnd"
    return next((at for at in range(start, stop) if lines[at].rstrip() == last), None)


def _indent(line: str) -> str:
    return line[: len(line) - len(line.lstrip())]


def _head(line: str) -> str:
    return line.split(maxsplit=1)[0] if line.strip() else ""


def _split_block(body: Sequence[str]) -> tuple[list[str], list[str]]:
    """(the channel's own lines, the lines of its keys) of the lines between Channel and End."""
    own: list[str] = []
    keys: list[str] = []
    inside = False
    for line in body:
        inside = inside or _head(line) == "Key"
        (keys if inside else own).append(line)
        if inside and _head(line) == "End":
            inside = False
    return own, keys


def key_rows(index: int, change: Keys) -> list[tuple[str, str]]:
    """(field, value) of a key with straight lines to its neighbours, in the form Flame saves one: a
    handle with no key on its side is flat and as long as the other one."""
    pairs = change.pairs
    frame, value = pairs[index]

    def handle(other: int) -> tuple[float, float] | None:
        if not 0 <= other < len(pairs):
            return None
        return (pairs[other][0] - frame) * FRAME_THIRD, (pairs[other][1] - value) * FRAME_THIRD

    after, before = handle(index + 1), handle(index - 1)
    right = after or (-before[0] if before else LONE_HANDLE, 0.0)
    left = before or (-after[0] if after else -LONE_HANDLE, 0.0)
    return [
        ("Frame", as_text(frame)),
        ("Value", as_text(value)),
        ("RHandle_dX", f"{right[0]:.9f}"),
        ("RHandle_dY", f"{right[1]:.9f}"),
        ("LHandle_dX", f"{left[0]:.9f}"),
        ("LHandle_dY", f"{left[1]:.9f}"),
        *([("ValueLock", "yes")] if change.value_lock else []),
        ("CurveMode", "hermite"),
        ("CurveOrder", "linear"),
    ]


def point_rows(index: int, points: Sequence[tuple[float, float]]) -> list[tuple[str, str]]:
    """(field, value) of a point of a colour curve with the handles Flame gives it: a third of the
    way to the next point, along the line through the two neighbours. Measured on 66 curves."""
    x, y = points[index]
    before, after = points[max(index - 1, 0)], points[min(index + 1, len(points) - 1)]
    slope = (after[1] - before[1]) / (after[0] - before[0])
    to_right, to_left = (after[0] - x) * FRAME_THIRD, (before[0] - x) * FRAME_THIRD
    to_right, to_left = to_right or -to_left, to_left or -to_right
    return [
        ("Frame", as_text(x)),
        ("Value", as_text(y)),
        ("RHandle_dX", f"{to_right:.9f}"),
        ("RHandle_dY", f"{to_right * slope:.9f}"),
        ("LHandle_dX", f"{to_left:.9f}"),
        ("LHandle_dY", f"{to_left * slope:.9f}"),
        *([("DeleteLock", "True")] if index in (0, len(points) - 1) else []),
        ("CurveMode", "bezier"),
        ("CurveOrder", "cubic"),
        ("TangentMode", "smooth"),
    ]


def _key_lines(tab: str, index: int, change: Keys | Points) -> list[str]:
    fields = (
        key_rows(index, change) if isinstance(change, Keys) else point_rows(index, change.pairs)
    )
    # the line form does not lock the two ends of a curve
    rows = [f"{field} {value}" for field, value in fields if field != "DeleteLock"]
    return [f"{tab}Key {index}", *(f"{tab}\t{row}" for row in (*rows, "End"))]


def _scaled(lines: Sequence[str], change: ScaleOffset) -> list[str]:
    out = []
    for line in lines:
        head = _head(line)
        if head in ("Value", "RHandle_dY", "LHandle_dY"):
            new = number(line.strip().removeprefix(head).strip()) * change.scale
            new += change.offset if head == "Value" else 0
            line = f"{_indent(line)}{head} {as_text(float(new))}"
        out.append(line)
    return out


def _new_block(block: Sequence[str], change: OverTime | Points) -> list[str]:
    """The lines of one channel, `Channel` and `End` included, after the change."""
    if isinstance(change, ScaleOffset):
        return _scaled(block, change)
    own, _old = _split_block(block[1:-1])
    tab = _indent(block[0]) + "\t"
    if isinstance(change, Points):  # the value beside the points stays
        new = [line for line in own if _head(line) == "Value"]
    else:
        value = change.value if isinstance(change, Constant) else change.pairs[0][1]
        new = [f"{tab}Value {as_text(value)}"]
    if not isinstance(change, Constant):
        new += [f"{tab}Size {len(change.pairs)}", f"{tab}KeyVersion 2"]
        for index in range(len(change.pairs)):
            new += _key_lines(tab, index, change)
    out = [block[0]]
    if isinstance(change, Keys) and change.extrapolation:
        if not any(_head(line) == "Extrapolation" for line in own):
            own.insert(0, f"{tab}Extrapolation {change.extrapolation}")
    for line in own:
        if _head(line) == "Value":
            out += new
        elif _head(line) == "Extrapolation" and isinstance(change, Keys) and change.extrapolation:
            out.append(f"{tab}Extrapolation {change.extrapolation}")
        elif _head(line) not in ("Size", "KeyVersion"):
            out.append(line)
    return [*out, block[-1]]


def _own_fields(block: Sequence[str]) -> set[str]:
    return {_head(line) for line in _split_block(block[1:-1])[0]}


def _why_not(own: Collection[str], is_curve: bool, change: Change) -> str | None:
    """`own`: the fields of the channel."""
    if is_curve != isinstance(change, Points):
        if is_curve:
            return "it is a colour curve: give its points"
        return NO_CURVE
    if isinstance(change, Switch):
        return "it takes a number, keys or a scale"
    why = [reason for field, reason in UNWRITABLE_FIELDS.items() if field in own]
    if "Value" not in own:
        why.append(NO_VALUE)
    return " and ".join(why) or None


class _Writable:
    """The channels of one node that can be asked for by name. For the refusals only."""

    def __init__(self, lines: Sequence[str], span: tuple[int, int], inner: str | None) -> None:
        self.lines = lines
        self.span = span
        self.inner = inner

    @cached_property
    def there(self) -> Counter[str]:
        return Counter(name for _at, name in self._heads())

    @cached_property
    def curves(self) -> list[str]:
        return self._names(Points(()))

    @cached_property
    def channels(self) -> list[str]:
        """Those with a value over time."""
        return self._names(Constant(0))

    def _heads(self) -> Iterator[tuple[int, str]]:
        for at in range(*self.span):
            if _head(self.lines[at]) == "Channel":
                yield at, self.lines[at].strip().removeprefix("Channel").strip()

    def _names(self, probe: Change) -> list[str]:
        out = []
        for at, name in self._heads():
            end = _end_of_channel(self.lines, at, self.span[1])
            if end is None or self.there[name] > 1 or name in REFUSED_CHANNELS:
                continue
            is_curve = self.inner is None and is_curve_at(self.lines, at)
            if _why_not(_own_fields(self.lines[at : end + 1]), is_curve, probe) is None:
                out.append(name)
        return out

    def like(self, name: str, change: Change, settings: Collection[str]) -> str:
        """The names most like `name` that take the change, when there is none of that name."""
        if self.there[name]:
            return ""
        if isinstance(change, Points):
            return setup_names.did_you_mean(name, self.curves) or setup_names.the_curves(
                self.curves
            )
        names = [] if isinstance(change, Switch) else [*self.channels]
        names += [] if isinstance(change, Keys | ScaleOffset) else settings
        return setup_names.did_you_mean(name, names)

    def instead(self, name: str, why: str) -> str:
        """The channels to give after a refusal of `name`, or nothing."""
        if why == NO_VALUE:
            return setup_names.one_inside(n for n in self.channels if n.startswith(f"{name}/"))
        return setup_names.the_curves(self.curves) if why == NO_CURVE else ""


def edit(
    text: str,
    inner: str | None,
    changes: Mapping[str, Change],
    settings: Collection[str] = (),
) -> str:
    """`text` with the channels of the inner node changed, or those of a node without inner ones
    (None). Raises `SetupFormatError` and names every channel that cannot be written. `settings`:
    what else the caller takes, to offer when a name is not there."""
    lines = text.split("\n")
    span = (0, len(lines)) if inner is None else inner_span(lines, inner)
    blocks: dict[tuple[int, int], list[str]] = {}
    problems: list[str] = []
    writable = _Writable(lines, span, inner)
    for name, change in changes.items():
        hints = len(problems) < setup_names.MAX_HINTS
        try:
            start, end = _channel_span(lines, span, name)
        except SetupFormatError as exc:
            like = writable.like(name, change, settings) if hints else ""
            problems.append(f"{exc}{like}")
            continue
        block = lines[start : end + 1]
        own = _own_fields(block)
        is_curve = inner is None and is_curve_at(lines, start)
        why = _why_not(own, is_curve, change)
        if why is not None:
            instead = writable.instead(name, why) if hints else ""
            problems.append(f"{name!r} cannot be written: {why}{instead}")
        else:
            assert not isinstance(change, Switch)
            blocks[start, end] = _new_block(block, change)
    if problems:
        raise SetupFormatError("; ".join(problems))
    for (start, end), block in sorted(blocks.items(), reverse=True):
        lines[start : end + 1] = block
    return "\n".join(lines)


def close(a: float | None, b: float | None) -> bool:
    if a is None or b is None:
        return a is b
    return math.isclose(a, b, rel_tol=RELATIVE_TOLERANCE, abs_tol=ABSOLUTE_TOLERANCE)


def _same_key_shape(a: Key, b: Key) -> bool:
    if (a.curve, a.order, a.tangent) != (b.curve, b.order, b.tangent):
        return False
    if a.order == "linear":  # its handles are not used, and Flame rewrites those of the end keys
        return True
    for one, two in ((a.left, b.left), (a.right, b.right)):
        if one is None or two is None:
            if one is not two:
                return False
        elif not (close(one[0], two[0]) and close(one[1], two[1])):
            return False
    return True


def _values_differ(wanted: Channel, got: Channel) -> str | None:
    """How the numbers differ. On a channel with keys the value beside them is not compared: it is
    the one of the frame Flame was on."""
    if len(wanted.keys) != len(got.keys):
        return f"it has {len(got.keys)} keys, asked for {len(wanted.keys)}"
    if not wanted.keys and not close(wanted.value, got.value):
        return f"it is {got.value}, asked for {wanted.value}"
    if wanted.keys and wanted.extrapolation != got.extrapolation:
        return f"it is {got.extrapolation} outside its keys, asked for {wanted.extrapolation}"
    for a, b in zip(wanted.keys, got.keys, strict=True):
        if abs(a.frame - b.frame) >= MIN_FRAME_STEP or not close(a.value, b.value):
            return f"it has {b.value} at frame {b.frame}, asked for {a.value} at frame {a.frame}"
    return None


def _same_form(a: Channel, b: Channel) -> bool:
    """The rest of two channels whose numbers agree."""
    return (a.extrapolation, a.expression) == (b.extrapolation, b.expression) and all(
        _same_key_shape(x, y) for x, y in zip(a.keys, b.keys, strict=True)
    )


Place = tuple[str | None, str, int]
"""(inner node, channel, how many channels of that name came before it)."""
Channels = Mapping[Place, Channel | None]


def by_place(text: str) -> dict[Place, Channel | None]:
    """Every channel of the setup; None for one that does not add up."""
    found = parse(text)
    if found is None:
        raise SetupFormatError("the setup holds no channel")
    out: dict[Place, Channel | None] = {}
    rows: list[tuple[str | None, str, Channel | None]] = [
        *((c.inner, c.name, c) for c in found.channels),
        *((u.inner, u.name, None) for u in found.unparsed),
    ]
    for inner, name, channel in rows:
        count = 0
        while (inner, name, count) in out:
            count += 1
        out[inner, name, count] = channel
    return out


def _differs(a: Channel | None, b: Channel | None) -> bool:
    if a is None or b is None:
        return a is not b
    return _values_differ(a, b) is not None or not _same_form(a, b)


def is_same(one: Channels, two: Channels, inner: str | None, names: Iterable[str]) -> bool:
    """The named channels are the same in both setups."""
    return not any(_differs(one.get((inner, n, 0)), two.get((inner, n, 0))) for n in names)


def judge(wanted: Channels, got: Channels, inner: str | None, names: Iterable[str]) -> Verdict:
    """What Flame saved after the load (`got`) against what was loaded."""
    asked = {(inner, name, 0) for name in names}
    mismatched: dict[str, str] = {}
    normalized = []
    for place in sorted(asked):
        a, b = wanted[place], got.get(place)
        why = "it could not be read back" if a is None or b is None else _values_differ(a, b)
        if why is not None:
            mismatched[place[1]] = why
        elif _differs(a, b):
            normalized.append(place[1])
    others = [
        f"{place[0] or '(node)'}: {place[1]}"
        for place in {**wanted, **got}
        if place not in asked
        and ((place in wanted) != (place in got) or _differs(wanted.get(place), got.get(place)))
    ]
    return Verdict(mismatched, normalized, others)


def summary(channel: Channel | None) -> dict[str, Any] | None:
    """The state of one channel, short enough to list before and after a write."""
    if channel is None:
        return None
    if not channel.keys:
        return {"value": channel.value, "keyCount": 0}
    first, last = channel.keys[0], channel.keys[-1]
    return {
        "keyCount": len(channel.keys),
        "first": [first.frame, first.value],
        "last": [last.frame, last.value],
    }


def outside_channels(text: str) -> str:
    """The lines that belong to no channel: the points of the masks, the links, the header."""
    out, end = [], None
    for line in text.split("\n"):
        if end is not None:
            end = None if line.rstrip() == end else end
        elif _head(line) == "Channel":
            end = f"{_indent(line)}\tEnd"
        else:
            out.append(line)
    return "\n".join(out)
