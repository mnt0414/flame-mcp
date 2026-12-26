"""Read the named channels (values and keys) of a saved Batch node setup.

Flame writes a node's values as channels with a name such as `position/x` or `master/gain`, in one
of two forms. The line form (`.mask`, `.action`) has one `Key value` a line and says which inner
node a channel belongs to; the XML form (`.correct_node`, `.blur_node` ...) has `<Channel Name=...>`
elements. Both give the same `SetupText` here.

A channel that does not add up (fewer keys than its `Size`, a key without a frame, a value that is
not a number) is named in `unparsed` with the reason: it is never read as a channel without keys. A
file that stops in the middle is refused as a whole (`SetupFormatError`).

This runs in the server, because an Action setup can be tens of
megabytes and Flame's main thread should not wait for it."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Final

from flame_mcp import setup_places
from flame_mcp.setup_places import Element
from flame_mcp.setup_places import SetupFormatError as SetupFormatError

Pair = tuple[float, float]


@dataclass(frozen=True)
class Key:
    frame: float
    value: float
    curve: str | None
    order: str | None
    tangent: str | None
    left: Pair | None
    right: Pair | None


@dataclass(frozen=True)
class Channel:
    name: str
    inner: str | None
    """The inner node (Action / GMask Tracer) the channel belongs to; None outside of one."""
    section: str | None
    """The XML element around the channel, which tells channels of one name apart."""
    value: float | None
    """None when the file does not have it (the XML form leaves some values out)."""
    extrapolation: str | None
    expression: str | None
    keys: tuple[Key, ...]
    place: str | None = None
    """Where it is in an XML setup (`setup_places`)."""
    is_curve: bool = False
    """A colour curve: its keys are points, from 0 to 1 across, and the two end ones stay."""


@dataclass(frozen=True)
class InnerNode:
    name: str
    type: str
    tracking_mode: int | None
    hidden: bool = False


@dataclass(frozen=True)
class Unparsed:
    name: str
    inner: str | None
    reason: str
    place: str | None = None


@dataclass(frozen=True)
class SetupText:
    channels: tuple[Channel, ...]
    nodes: tuple[InnerNode, ...]
    unparsed: tuple[Unparsed, ...]


_LINE_CHANNEL: Final[re.Pattern[str]] = re.compile(r"^[ \t]*Channel(?: |$)", re.MULTILINE)
_XML_SETUP: Final[re.Pattern[str]] = re.compile(r"\s*<Setup\b|.*?<Channel\s+Name=", re.DOTALL)


def number(text: str) -> float:
    """The number a setup holds as text: an int when it is whole. Raises `SetupFormatError`."""
    try:
        value = float(text)
    except ValueError:
        raise SetupFormatError(f"{text!r} is not a number") from None
    if not math.isfinite(value):
        raise SetupFormatError(f"{text!r} is not a finite number")
    return int(value) if value.is_integer() else value


def _pair(fields: Mapping[str, str], side: str) -> Pair | None:
    x, y = fields.get(f"{side}Handle_dX"), fields.get(f"{side}Handle_dY")
    return None if x is None or y is None else (number(x), number(y))


def _key(fields: Mapping[str, str]) -> Key:
    if "Frame" not in fields or "Value" not in fields:
        raise SetupFormatError("a key has no Frame or Value")
    return Key(
        frame=number(fields["Frame"]),
        value=number(fields["Value"]),
        curve=fields.get("CurveMode"),
        order=fields.get("CurveOrder"),
        tangent=fields.get("TangentMode"),
        left=_pair(fields, "L"),
        right=_pair(fields, "R"),
    )


def _channel(
    name: str,
    inner: str | None,
    section: str | None,
    fields: Mapping[str, str],
    keys: Sequence[Mapping[str, str]],
) -> Channel:
    size = int(number(fields.get("Size", "0")))
    if size != len(keys):
        raise SetupFormatError(f"the channel says {size} keys and has {len(keys)}")
    return Channel(
        name=name,
        inner=inner,
        section=section,
        value=number(fields["Value"]) if "Value" in fields else None,
        extrapolation=fields.get("Extrapolation", fields.get("Extrap")),
        expression=fields.get("Expression"),
        keys=tuple(_key(k) for k in keys),
    )


def _field(line: str) -> tuple[str, str]:
    head, _, rest = line.strip().partition(" ")
    return head, rest


def is_curve_at(lines: Sequence[str], at: int) -> bool:
    """The `Channel` line at `at` begins a colour curve: the number of the shown one is above it."""
    return at > 0 and _field(lines[at - 1])[0] == setup_places.SHOWN_CURVE


class _LineReader:
    def __init__(self, text: str) -> None:
        self.lines = text.splitlines()
        self.at = 0
        self.inner: InnerNode | None = None
        self.channels: list[Channel] = []
        self.nodes: list[InnerNode] = []
        self.unparsed: list[Unparsed] = []

    def read(self) -> SetupText:
        while self.at < len(self.lines):
            line = self.lines[self.at]
            self.at += 1
            if line.startswith("Node "):
                self._open_node(line[len("Node ") :].strip())
            elif line.rstrip() == "End":
                self._close_node()
            else:
                self._inside(line)
        if self.inner is not None:
            raise SetupFormatError(f"the file ends inside the node {self.inner.name!r}")
        return SetupText(tuple(self.channels), tuple(self.nodes), tuple(self.unparsed))

    def _inside(self, line: str) -> None:
        head, rest = _field(line)
        if head == "Channel":
            self._read_channel(rest)
        elif head == "TrackingMode" and self.inner is not None:
            self.inner = replace(self.inner, tracking_mode=int(number(rest)))
        elif line.startswith("\tFlags ") and self.inner is not None:  # deeper ones are others
            self.inner = replace(self.inner, hidden="HIDDEN" in rest.split("&"))

    def _open_node(self, node_type: str) -> None:
        self._close_node()
        head, name = _field(self.lines[self.at]) if self.at < len(self.lines) else ("", "")
        if head != "Name":
            raise SetupFormatError(f"line {self.at}: a {node_type} node is not followed by a Name")
        self.inner = InnerNode(name, node_type, None)

    def _close_node(self) -> None:
        if self.inner is not None:
            self.nodes.append(self.inner)
            self.inner = None

    def _read_channel(self, name: str) -> None:
        inner = None if self.inner is None else self.inner.name
        is_curve = inner is None and is_curve_at(self.lines, self.at - 1)
        fields: dict[str, str] = {}
        keys: list[dict[str, str]] = []
        current = fields
        while self.at < len(self.lines):
            head, rest = _field(self.lines[self.at])
            if head == "Channel":
                self.unparsed.append(Unparsed(name, inner, "it has no End"))
                return
            self.at += 1
            if head == "Key":
                current = {}
                keys.append(current)
            elif head == "End" and current is fields:
                self._add(name, inner, fields, keys, is_curve)
                return
            elif head == "End":
                current = fields
            else:
                current[head] = rest
        raise SetupFormatError(f"the file ends inside the channel {name!r}")

    def _add(
        self,
        name: str,
        inner: str | None,
        fields: dict[str, str],
        keys: list[dict[str, str]],
        is_curve: bool,
    ) -> None:
        if "Extrapolation" not in fields and "Value" not in fields and not keys:
            return  # a folder of the channel editor, which holds no value of its own
        try:
            channel = _channel(name, inner, None, fields, keys)
            self.channels.append(replace(channel, is_curve=is_curve))
        except SetupFormatError as exc:
            self.unparsed.append(Unparsed(name, inner, str(exc)))


def _scalars(element: Element) -> dict[str, str]:
    return {child.tag: child.text for child in element.children if not child.children}


def _parse_xml(text: str) -> SetupText:
    channels: list[Channel] = []
    unparsed: list[Unparsed] = []
    for place, element in setup_places.places(text.encode()).items():
        if element.tag != setup_places.CHANNEL or "Name" not in element.attributes:
            continue
        name = element.attributes["Name"]
        frames = element.child("KFrames")
        keys = [_scalars(key) for key in (frames.children if frames else []) if key.tag == "Key"]
        fields = {k: v for k, v in _scalars(element).items() if v}
        try:
            channel = _channel(name, None, element.parent_tag, fields, keys)
        except SetupFormatError as exc:
            unparsed.append(Unparsed(name, None, str(exc), place))
        else:
            is_curve = any("DeleteLock" in key for key in keys)
            channels.append(replace(channel, place=place, is_curve=is_curve))
    return SetupText(tuple(channels), (), tuple(unparsed))


def parse(text: str) -> SetupText | None:
    """The channels of one setup file; None when the file holds none in either form. Raises
    `SetupFormatError` for a file that stops in the middle."""
    if _XML_SETUP.match(text) is not None:
        found = _parse_xml(text)
        return found if found.channels or found.unparsed else None
    if _LINE_CHANNEL.search(text) is not None:
        return _LineReader(text).read()
    return None
