"""The address of every element of a setup saved as XML.

A name such as `Amount` can occur several times in one setup, so an element is also named by its
place: the tags below the root, `State/Stretch/StretchAmount/Channel:Amount`. `:Name` is the
attribute `Name`. A tag that occurs more than once below its parent, and the entry of a list, has
its number counted from 1, as in `State/ShaderParameters/Parameter[3]/value`: a Matchbox gives the
parameters of its shader no name.

Some channels are called after the node: `mx1/A2Beauty/Size` in a node just made, and
`scene/mx1/A2Beauty/Size` in the saves of most others. Flame also renames a Matchbox node when it
loads a setup. Both beginnings are written `{node}/` in a place.

Positions are byte offsets into the UTF-8 file, for the writer. No Flame here."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Final
from xml.parsers import expat  # nosec B407 -- no DOCTYPE is read, so no entities to expand

NODE: Final[str] = "{node}"
CHANNEL: Final[str] = "Channel"
FOLDERS: Final[frozenset[str]] = frozenset({"TopChannel", "EffectChannel"})
"""They hold a channel that only heads the others in the channel editor."""
NUMBERED: Final[frozenset[str]] = frozenset(
    {"BrushPattern", "Curve", "InputIndex", "Key", "OpenFX_Input", "Parameter", "PrStamp"}
)
"""Lists: one entry now can be two in the next file, so an entry always has its number."""
SETTING_ROOTS: Final[tuple[str, ...]] = ("State/", "Parameter")
"""Where settings are: the state of a node, and the parameters of an OFX plugin."""
LAYOUT_TAGS: Final[frozenset[str]] = frozenset(
    {
        "CFrame",
        "CWSetup",
        "Format",
        "Frames",
        "InputIndex",
        "KeyVersion",
        "NbPasses",
        "NumOfCtrlPts",
        "PixelFormat",
        "RenderContext",
        "ResUnscaledHeight",
        "ResUnscaledWidth",
        "ScanFormat",
        "Size",
    }
)
"""Numbers that tell Flame how to read the rest of the file, or what comes in."""
SHOWN_CURVE: Final[str] = "Current_Shape"
"""The number of the curve that the panel shows. Flame does not take it from a setup."""
PLUGIN_VERSION: Final[str] = "Parameter:Version/value"
SWITCH_TEXT: Final[Mapping[str, bool]] = {"True": True, "False": False}
_NUMBER: Final[re.Pattern[str]] = re.compile(r"-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?")


class SetupFormatError(ValueError):
    """The text is not what the reader of setups knows how to read."""


@dataclass
class Element:
    tag: str
    attributes: Mapping[str, str]
    start: int
    in_channel: bool = False
    parent_tag: str = ""
    inside: int = 0
    inside_end: int = 0
    end: int = 0
    text: str = ""
    children: list[Element] = field(default_factory=list)

    def child(self, tag: str) -> Element | None:
        return next((c for c in self.children if c.tag == tag), None)


def tree(data: bytes) -> Element:
    parser = expat.ParserCreate()
    parser.buffer_text = True
    top = Element("", {}, 0)
    stack = [top]

    def refuse_doctype(*_args: object) -> None:
        raise SetupFormatError("an XML setup with a DOCTYPE is not read")

    def start(tag: str, attributes: dict[str, str]) -> None:
        at, parent = parser.CurrentByteIndex, stack[-1]
        new = Element(
            tag,
            attributes,
            at,
            in_channel=parent.in_channel or parent.tag == CHANNEL,
            parent_tag=parent.tag,
            inside=_end_of_tag(data, at),
        )
        parent.children.append(new)
        stack.append(new)

    def end(_tag: str) -> None:
        done, at = stack.pop(), parser.CurrentByteIndex
        alone = data[done.inside - 2 : done.inside] == b"/>"
        done.inside_end = done.inside if alone else at
        done.end = done.inside if alone else data.index(b">", at) + 1

    def characters(text: str) -> None:
        stack[-1].text += text

    parser.StartDoctypeDeclHandler = refuse_doctype
    parser.StartElementHandler, parser.EndElementHandler = start, end
    parser.CharacterDataHandler = characters
    try:
        parser.Parse(data, True)
    except expat.ExpatError as exc:
        raise SetupFormatError(f"not an XML setup, or not a whole one ({exc})") from None
    return top.children[0]


def _end_of_tag(data: bytes, at: int) -> int:
    quote = 0
    for index in range(at, len(data)):
        byte = data[index]
        if quote:
            quote = 0 if byte == quote else quote
        elif byte in b"\"'":
            quote = byte
        elif byte == ord(">"):
            return index + 1
    raise SetupFormatError("a tag of the file has no end")


def _own_name(element: Element, node: str | None, only_channel: bool) -> str:
    """A name that begins like the node is one after the node only when its channel is alone in its
    parent: the layers of a Colour Correct (`master/gain`) are together in one."""
    name = element.attributes.get("Name")
    if name is None:
        return element.tag
    if node and element.tag == CHANNEL:
        if element.parent_tag in FOLDERS and name == node:
            name = NODE
        elif name.startswith(f"scene/{node}/"):
            name = f"{NODE}/{name.removeprefix(f'scene/{node}/')}"
        elif only_channel and name.startswith(f"{node}/"):
            name = f"{NODE}/{name.removeprefix(f'{node}/')}"
    return f"{element.tag}:{name}"


def _walk(element: Element, node: str | None, path: str = "") -> Iterator[tuple[str, Element]]:
    only_channel = sum(child.tag == CHANNEL for child in element.children) == 1
    names = [_own_name(child, node, only_channel) for child in element.children]
    count = Counter(names)
    seen: Counter[str] = Counter()
    for name, child in zip(names, element.children, strict=True):
        seen[name] += 1
        numbered = count[name] > 1 or name in NUMBERED
        place = f"{path}{name}[{seen[name]}]" if numbered else f"{path}{name}"
        yield place, child
        yield from _walk(child, node, f"{place}/")


def node_name(root: Element) -> str | None:
    base = root.child("Base")
    name = base.child("NAME") if base else None
    return name.text if name else None


def places(data: bytes) -> dict[str, Element]:
    """Every element by its place, in the order of the file."""
    root = tree(data)
    out: dict[str, Element] = {}
    for place, element in _walk(root, node_name(root)):
        if place in out:
            raise SetupFormatError(f"two elements have the place {place}")
        out[place] = element
    return out


def why_no_setting(place: str, element: Element) -> str | None:
    """Why the element is not a switch or a number that can be written; None when it is one."""
    if element.in_channel:
        return "it is inside a channel: write the channel"
    if not place.startswith(SETTING_ROOTS):
        return "it is not a setting of the node"
    if element.children:
        return "it holds other elements"
    if element.tag in LAYOUT_TAGS or place == PLUGIN_VERSION:
        return "it is part of the layout of the file"
    if element.tag == SHOWN_CURVE:
        return "it is the number of the curve shown on the screen: write the curve"
    if element.text not in SWITCH_TEXT and _NUMBER.fullmatch(element.text) is None:
        return "it holds text, or nothing"
    return None


def setting_value(element: Element) -> bool | float:
    if element.text in SWITCH_TEXT:
        return SWITCH_TEXT[element.text]
    value = float(element.text)
    return int(value) if value.is_integer() else value


def settings(text: str) -> dict[str, bool | float]:
    """The switches, the numbers of menu entries and the plain numbers, by place."""
    return {
        place: setting_value(element)
        for place, element in places(text.encode()).items()
        if element.tag != CHANNEL and why_no_setting(place, element) is None
    }


def replaced(data: bytes, new: Iterable[tuple[Element, bytes]]) -> bytes:
    """The file with each element replaced as a whole. The elements are not inside each other."""
    for element, whole in sorted(new, key=lambda row: row[0].start, reverse=True):
        data = data[: element.start] + whole + data[element.end :]
    return data


def with_inside(data: bytes, element: Element, inside: bytes) -> bytes:
    """The element with its start tag as it is and other content."""
    opening = data[element.start : element.inside]
    if opening.endswith(b"/>"):
        opening = opening[:-2].rstrip() + b">"
    return opening + inside + f"</{element.tag}>".encode()
