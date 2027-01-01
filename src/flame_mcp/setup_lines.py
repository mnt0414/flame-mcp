"""The setup of a node that saves itself in the line form: a Matte Blend or Colour Blend
(`.blend_node`), with its layers one after the other.

Its channels are named by layer (`LayerOpacity_1`) and are written by `setup_write`. Here are its
settings, by a place such as `Layer[2]/BlendingMode`. `form_of` picks this form or the XML one, with
the same functions for both. No Flame here."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Final

from flame_mcp import setup_places, setup_write, setup_write_xml
from flame_mcp.setup_channels import Channel, SetupFormatError, number
from flame_mcp.setup_write import Asked, Change, Constant, Place, Switch, as_text

SETTINGS: Final[tuple[str, ...]] = ("HiddenFlag", "BlendingMode", "OpType")
"""The lines of a layer that are a switch or a menu; the others name it and its inputs."""
SWITCHES: Final[tuple[str, ...]] = ("HiddenFlag",)


def _setting_lines(lines: Iterable[str]) -> dict[str, int]:
    """Place -> the number of its line."""
    found = {}
    layer = 0
    for at, line in enumerate(lines):
        head, _, rest = line.strip().partition(" ")
        if head == "Layer" and not rest:
            layer += 1
        elif head in SETTINGS and layer:
            found[f"Layer[{layer}]/{head}"] = at
    return found


def settings(text: str) -> dict[str, bool | float]:
    lines = text.split("\n")
    return {
        place: number(lines[at].split(maxsplit=1)[-1])
        for place, at in _setting_lines(lines).items()
    }


def resolve(text: str, asked: Mapping[str, Asked]) -> dict[str, str]:
    """A name is its own place here."""
    return {name: name for name in asked}


def _new_setting(place: str, change: Change) -> str:
    """The number to write. Raises `SetupFormatError` when the setting does not take the change."""
    if isinstance(change, Switch):
        value = float(change.on)
    elif isinstance(change, Constant):
        value = change.value
    else:
        raise SetupFormatError("it is a setting with one value: give {'value': n}")
    is_switch = place.endswith(SWITCHES)
    if is_switch and value not in (0, 1):
        raise SetupFormatError("it is a switch: 0 or 1")
    if not is_switch and (isinstance(change, Switch) or not value.is_integer()):
        raise SetupFormatError("it is the number of a menu entry: a whole number")
    return as_text(value)


def edit(text: str, changes: Mapping[str, Change]) -> str:
    """`text` with the channels and settings changed. Raises `SetupFormatError` and names every one
    that cannot be written."""
    lines = text.split("\n")
    places = _setting_lines(lines)
    problems = []
    for place in places.keys() & changes.keys():
        line = lines[places[place]]
        try:
            new = _new_setting(place, changes[place])
        except SetupFormatError as exc:
            problems.append(f"{place!r} cannot be written: {exc}")
            continue
        lines[places[place]] = f"{line[: line.index(line.strip())]}{line.split()[0]} {new}"
    channels = {name: change for name, change in changes.items() if name not in places}
    edited = "\n".join(lines)
    try:
        edited = setup_write.edit(edited, None, channels, places)
    except SetupFormatError as exc:
        problems.append(str(exc))
    if problems:
        raise SetupFormatError("; ".join(problems))
    return edited


def by_place(text: str, names: Iterable[str]) -> dict[Place, Channel | None]:
    """Every channel, and the settings among `names`, each as a channel with one value."""
    out = setup_write.by_place(text)
    here = settings(text)
    for place in names:
        if place in here:
            out[None, place, 0] = Channel(place, None, None, here[place], None, None, (), place)
    return out


def outside(text: str, asked: Iterable[str]) -> str:
    """The lines that are in no channel, without the numbers of the settings `asked`."""
    lines = text.split("\n")
    places = _setting_lines(lines)
    for place in places.keys() & set(asked):
        lines[places[place]] = place
    return setup_write.outside_channels("\n".join(lines))


@dataclass(frozen=True)
class Form:
    """How one form of a node's own setup is read and rewritten."""

    edit: Callable[[str, Mapping[str, Change]], str]
    resolve: Callable[[str, Mapping[str, Asked]], dict[str, str]]
    by_place: Callable[[str, Iterable[str]], dict[Place, Channel | None]]
    settings: Callable[[str], dict[str, bool | float]]
    outside: Callable[[str, Iterable[str]], str]


LINES: Final[Form] = Form(edit, resolve, by_place, settings, outside)
XML: Final[Form] = Form(
    setup_write_xml.edit,
    setup_write_xml.resolve,
    setup_write_xml.by_place,
    setup_places.settings,
    setup_write_xml.outside,
)


def form_of(text: str) -> Form:
    return XML if text.lstrip("\ufeff \r\n\t").startswith("<") else LINES
