"""Rewrite channels and settings of a saved setup in the XML form (`.correct_node`,
`.matchbox_node`, the `.params.xml` of an OFX ...).

An element is asked for by its name, when only one channel has it, or by its place
(`setup_places`). Every other byte of the file stays. What a change is, and how the result is
judged, is `setup_write`. No Flame here."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import replace
from functools import cached_property
from typing import Final
from xml.sax.saxutils import quoteattr

from flame_mcp import setup_names, setup_places
from flame_mcp.setup_channels import Channel, SetupFormatError, number, parse
from flame_mcp.setup_places import CHANNEL, FOLDERS, Element
from flame_mcp.setup_ranges import Range, range_of
from flame_mcp.setup_unwritable import why_refused
from flame_mcp.setup_write import (
    LEVELS,
    UNWRITABLE_FIELDS,
    Asked,
    Change,
    Constant,
    Keys,
    Option,
    Place,
    Points,
    ScaleOffset,
    Switch,
    as_text,
    close,
    key_rows,
    level,
    point_rows,
)

OFX_PARAMETERS: Final[str] = "params.xml"
"""The file with the parameters of an OFX node; loading `OFX_NODE` reads it."""
OFX_NODE: Final[str] = "openfx_node"
RENDER_NODE: Final[str] = "output_node"
"""The file of a Render to load; Flame then reads the other two beside it."""
RENDER_FILES: Final[tuple[str, ...]] = ("lut_node", RENDER_NODE, "resize_node")
_KEYS: Final[re.Pattern[str]] = re.compile(r"<KFrames>.*?</KFrames>|<KFrames\s*/>", re.DOTALL)
_KEY_FIELDS: Final[re.Pattern[str]] = re.compile(r"<(Size|KeyVersion)>[^<]*</\1>")
_VALUE: Final[re.Pattern[str]] = re.compile(r"<Value>[^<]*</Value>|<Value\s*/>")
_EXTRAP: Final[re.Pattern[str]] = re.compile(r"<Extrap>[^<]*</Extrap>")
_SCALED: Final[re.Pattern[str]] = re.compile(r"<(Value|[RL]Handle_dY)>([^<]*)</\1>")
_TAG: Final[re.Pattern[str]] = re.compile(r"<(\w+)")
_EIGHT_BIT: Final[re.Pattern[str]] = re.compile(
    r"State/ColourCorrection/(?:CorrectionCurves/.*"
    r"|CorrectionLayers/Channel:(?:.*/offset|.*/histogram/.*))"
    r"|State/Selective\d/LumrChnl/Channel:.*"
)
"""Measured on a Colour Correct, which turned 0.05 into 13/255 when the node was open on the screen
and kept it in a load without a screen, and on a Colour Warper."""
SHAPE_CHANNELS: Final[str] = "ShapeChnl"
"""How the tag around a channel ends when its values number the shapes of a Colour Warper."""
RESIZE_CHANNELS: Final[str] = f"State/ResizeChannels/{CHANNEL}:"
SOURCE_SIZE: Final[tuple[str, ...]] = ("State/SavedWidth", "State/SavedHeight")
NO_SOURCE_SIZE: Final[str] = (
    f"the size of the source ({' and '.join(SOURCE_SIZE)}) is 0 in this setup, and Flame then "
    "drops the numbers of these channels on the load. Add these two settings to the call, with the "
    "width and height of the source clip in pixels"
)
MAX_PLACES_NAMED: Final[int] = 5
A_FOLDER: Final[str] = "it is a folder of other channels"
NO_CURVE: Final[str] = "it is not a colour curve"


def own_files(names: Iterable[str], has_channels: Callable[[str], bool]) -> list[str]:
    """The files of a setup (by extension) that can hold what a node saves itself."""
    names = sorted(names)
    if RENDER_NODE in names:
        return [name for name in names if name in RENDER_FILES]
    if OFX_PARAMETERS in names and OFX_NODE in names:
        return [OFX_PARAMETERS]
    nodes = [name for name in names if name.endswith("_node")]
    return [name for name in nodes if has_channels(name)] or nodes


# --- what is asked for


class _Writable:
    """What a call could write in this setup, by the name to ask for. For the refusals only."""

    def __init__(self, data: bytes, places: Mapping[str, Element]) -> None:
        self.data = data
        self.places = places

    @cached_property
    def headings(self) -> frozenset[str]:
        return _headings(self.places)

    @cached_property
    def curves(self) -> dict[str, str]:
        """Name -> place."""
        return self._channels(Points(()))

    @cached_property
    def channels(self) -> dict[str, str]:
        """As `curves`, those with a value over time."""
        return self._channels(Constant(0))

    @cached_property
    def settings(self) -> list[str]:
        return [
            place
            for place, element in self.places.items()
            if element.tag != CHANNEL
            and setup_places.why_no_setting(place, element) is None
            and why_refused(place, self.places) is None
        ]

    def _channels(self, probe: Change) -> dict[str, str]:
        channels = {p: e for p, e in self.places.items() if e.tag == CHANNEL}
        count = Counter(e.attributes.get("Name") for e in channels.values())
        out = {}
        for place, element in channels.items():
            body = self.data[element.inside : element.inside_end].decode()
            why = _why_not(place, body, probe, self.places, self.headings)
            if why or why_refused(place, self.places):
                continue
            name = element.attributes.get("Name")
            out[name if name and count[name] == 1 else place] = place
        return out

    def like(self, name: str, asked: Asked) -> str:
        """The names most like `name` that take what was asked for."""
        if isinstance(asked, Points):
            curves = list(self.curves)
            return setup_names.did_you_mean(name, curves) or setup_names.the_curves(curves)
        names = [] if isinstance(asked, Switch | Option) else list(self.channels)
        names += [] if isinstance(asked, Keys | ScaleOffset) else self.settings
        return setup_names.did_you_mean(name, names)

    def instead(self, place: str, why: str) -> str:
        """The channels to give after a refusal of the one at `place`, or nothing."""
        if why == A_FOLDER:
            inside = [n for n, p in self.channels.items() if p.startswith(f"{place}/")]
            return setup_names.one_inside(inside)
        return setup_names.the_curves(self.curves) if why == NO_CURVE else ""


def _headings(places: Mapping[str, Element]) -> frozenset[str]:
    """Every place that a channel is under."""
    out: set[str] = set()
    for place, element in places.items():
        above = place.rpartition("/")[0] if element.tag == CHANNEL else ""
        while above and above not in out:
            out.add(above)
            above = above.rpartition("/")[0]
    return frozenset(out)


def _find(name: str, places: Mapping[str, Element]) -> str:
    if name in places:
        return name
    named = [
        place
        for place, element in places.items()
        if element.tag == CHANNEL and element.attributes.get("Name") == name
    ]
    if len(named) == 1:
        return named[0]
    if named:
        listed = ", ".join(named[:MAX_PLACES_NAMED])
        raise SetupFormatError(
            f"{len(named)} channels are named {name!r}: give the place of one ({listed})"
        )
    what = "channel or setting at the place" if "/" in name and ":" in name else "channel"
    raise SetupFormatError(f"there is no {what} {name!r}")


def _resolve(asked: Mapping[str, Asked], writable: _Writable) -> tuple[dict[str, str], list[str]]:
    places = writable.places
    found: dict[str, str] = {}
    problems: list[str] = []
    for name in asked:
        try:
            place = _find(name, places)
        except SetupFormatError as exc:
            known = any(e.attributes.get("Name") == name for e in places.values())
            many = known or len(problems) >= setup_names.MAX_HINTS
            like = "" if many else writable.like(name, asked[name])
            problems.append(f"{exc}{like}")
            continue
        if place in found.values():
            problems.append(f"{name!r} is the same element as another one asked for")
        found[name] = place
    return found, problems


def resolve(text: str, asked: Mapping[str, Asked]) -> dict[str, str]:
    """The place of each name. Raises `SetupFormatError` and names every one without one."""
    data = text.encode()
    found, problems = _resolve(asked, _Writable(data, setup_places.places(data)))
    if problems:
        raise SetupFormatError("; ".join(problems))
    return found


# --- the new content


def _numbers(rows: Iterable[tuple[str, str]]) -> str:
    return "".join(f"<{tag}>{value}</{tag}>" for tag, value in rows)


def _key_elements(change: Keys | Points) -> str:
    rows = [
        key_rows(i, change) if isinstance(change, Keys) else point_rows(i, change.pairs)
        for i in range(len(change.pairs))
    ]
    keys = "".join(f'<Key Index="{i}">{_numbers(row)}</Key>' for i, row in enumerate(rows))
    return f"<Size>{len(rows)}</Size><KeyVersion>2</KeyVersion><KFrames>{keys}</KFrames>"


def _scaled(body: str, change: ScaleOffset) -> str:
    def scaled(match: re.Match[str]) -> str:
        new = number(match[2]) * change.scale
        new += change.offset if match[1] == "Value" else 0
        return f"<{match[1]}>{as_text(float(new))}</{match[1]}>"

    return _SCALED.sub(scaled, body)


def _new_body(body: str, change: Constant | Keys | ScaleOffset | Points) -> str:
    if isinstance(change, ScaleOffset):
        return _scaled(body, change)
    own = _KEY_FIELDS.sub("", _KEYS.sub("", body))
    if isinstance(change, Points):  # the value beside the points stays
        found = _VALUE.search(own)
        new = found[0] if found else ""
    else:
        value = change.value if isinstance(change, Constant) else change.pairs[0][1]
        new = f"<Value>{as_text(value)}</Value>"
    if not isinstance(change, Constant):
        new += _key_elements(change)
    outside = change.extrapolation if isinstance(change, Keys) else None
    if _EXTRAP.search(own) is None:
        new = f"<Extrap>{outside or 'constant'}</Extrap>" + new
    elif outside is not None:
        own = _EXTRAP.sub(f"<Extrap>{outside}</Extrap>", own)
    if _VALUE.search(own) is not None:
        return _VALUE.sub(lambda _match: new, own)
    after = _EXTRAP.search(own)
    at = after.end() if after else 0
    return own[:at] + new + own[at:]


def _why_not(
    place: str,
    body: str,
    change: Change,
    places: Mapping[str, Element],
    headings: Collection[str],
) -> str | None:
    if "<!--" in body or "<![CDATA[" in body:
        return "it is not laid out as this op knows it"
    own = _KEYS.sub("", body)
    held = [why for field, why in UNWRITABLE_FIELDS.items() if field in _TAG.findall(own)]
    if held:
        return " and ".join(held)
    if places[place].parent_tag in FOLDERS or place in headings:
        return A_FOLDER
    if places[place].parent_tag.endswith(SHAPE_CHANNELS):
        return "its values number the shapes of a curve or a matrix, they are not the setting"
    is_curve = "<DeleteLock>" in body
    if is_curve and not isinstance(change, Points):
        return "it is a colour curve: give its points"
    if isinstance(change, Points) and not is_curve:
        return NO_CURVE
    if isinstance(change, Switch):
        return "it takes a number, not true or false"
    if len(_VALUE.findall(own)) > 1:
        return "it holds more than one value"
    if isinstance(change, ScaleOffset) and _VALUE.search(own) is None and "<KFrames>" not in body:
        return "Flame left its value out of the file, so there is no number to scale"
    return None


def _out_of_range(body: str, change: Change, limits: Range) -> str | None:
    if isinstance(change, Points):
        return None
    values = [float(match[1]) for match in re.finditer(r"<Value>([^<]+)</Value>", body)]
    return next((why for why in map(limits.why_not, values) if why), None)


def _new_channel(writable: _Writable, place: str, change: Change) -> bytes | str:
    """The channel as it will be, or why it cannot be written."""
    data, places = writable.data, writable.places
    element = places[place]
    body = data[element.inside : element.inside_end].decode()
    why = _why_not(place, body, change, places, writable.headings)
    if why is not None:
        return why
    assert not isinstance(change, Switch)
    new = _new_body(body, change)
    why = _out_of_range(new, change, range_of(place, places))
    return why or setup_places.with_inside(data, element, new.encode())


def _new_setting(writable: _Writable, place: str, change: Change) -> bytes | str:
    data, places = writable.data, writable.places
    element = places[place]
    why = setup_places.why_no_setting(place, element)
    if why is not None:
        return why
    now = setup_places.setting_value(element)
    if isinstance(now, bool):
        if not isinstance(change, Switch):
            return "it is a switch: give {'value': true or false}"
        text = str(change.on)
    elif isinstance(change, Switch):
        if now not in (0, 1):
            return "it takes a number, not true or false"
        text = str(int(change.on))
    elif isinstance(change, Constant):
        why = range_of(place, places).why_not(change.value)
        if why is not None:
            return why
        text = as_text(change.value)
    else:
        return "it is a setting with one value: give {'value': n}"
    return setup_places.with_inside(data, element, text.encode())


def _without_source_size(edited: str, found: Mapping[str, str]) -> list[str]:
    """The channels of a Resize & Crop among `found` (name -> place) that Flame would drop."""
    names = [name for name, place in found.items() if place.startswith(RESIZE_CHANNELS)]
    if not names:
        return []
    settings = setup_places.settings(edited)
    return names if any(settings.get(place) == 0 for place in SOURCE_SIZE) else []


def edit(text: str, changes: Mapping[str, Change]) -> str:
    """`text` with the channels and settings changed. Raises `SetupFormatError` and names every one
    that cannot be written."""
    data = text.encode()
    places = setup_places.places(data)
    writable = _Writable(data, places)
    found, problems = _resolve(changes, writable)
    new: list[tuple[Element, bytes]] = []
    for name, place in found.items():
        make = _new_channel if places[place].tag == CHANNEL else _new_setting
        made = why_refused(place, places) or make(writable, place, changes[name])
        if isinstance(made, str):
            instead = writable.instead(place, made) if len(problems) < setup_names.MAX_HINTS else ""
            problems.append(f"{name!r} cannot be written: {made}{instead}")
        else:
            new.append((places[place], made))
    if problems:
        raise SetupFormatError("; ".join(problems))
    edited = setup_places.replaced(data, new).decode()
    dropped = _without_source_size(edited, found)
    if dropped:
        raise SetupFormatError(f"{', '.join(dropped)} cannot be written: {NO_SOURCE_SIZE}")
    return edited


# --- the result


def by_place(text: str, settings: Iterable[str]) -> dict[Place, Channel | None]:
    """Every channel of the setup, None for one that does not add up, and the settings at the places
    `settings`, each as a channel with one value. An extrapolation that is not in the file is
    `constant`: a load writes it out."""
    found = parse(text)
    out: dict[Place, Channel | None] = {}
    if found is not None:
        out.update({(None, c.place or c.name, 0): _whole(c) for c in found.channels})
        out.update({(None, u.place or u.name, 0): None for u in found.unparsed})
    here = setup_places.settings(text)
    for place in settings:
        if place in here:
            out[None, place, 0] = Channel(place, None, None, here[place], None, None, (), place)
    return out


def _whole(channel: Channel) -> Channel:
    return replace(channel, extrapolation=channel.extrapolation or "constant")


def settled(place: str, wanted: Channel, got: Channel) -> Channel:
    """`wanted`, with the numbers that Flame keeps in 8 bits as they came back."""
    if _EIGHT_BIT.fullmatch(place) is None or len(wanted.keys) != len(got.keys):
        return wanted

    def near(asked: float, saved: float) -> float:
        return saved if close(level(asked) / LEVELS, saved) else asked

    keys = tuple(
        replace(
            a,
            frame=near(a.frame, b.frame) if wanted.is_curve else a.frame,
            value=near(a.value, b.value),
        )
        for a, b in zip(wanted.keys, got.keys, strict=True)
    )
    value = wanted.value
    if value is not None and got.value is not None:
        value = near(value, got.value)
    return replace(wanted, value=value, keys=keys)


def is_rounded(asked: Channel, now: Channel) -> bool:
    """`settled` changed a number."""
    pairs = [(asked.value, now.value)] if not asked.keys else []
    for a, b in zip(asked.keys, now.keys, strict=True):
        pairs += [(a.frame, b.frame), (a.value, b.value)]
    return not all(close(a, b) for a, b in pairs)


def outside(text: str, asked: Iterable[str]) -> str:
    """The file without what is in its channels, without the settings at the places `asked`, and
    without the name of the node, which a load can change."""
    data = text.encode()
    asked = set(asked)
    new: list[tuple[Element, bytes]] = []
    for place, element in setup_places.places(data).items():
        if element.tag == CHANNEL and not element.in_channel:
            name = place.rpartition(f"{CHANNEL}:")[2]
            new.append((element, f"<{CHANNEL} Name={quoteattr(name)}/>".encode()))
        elif place in asked or place == "Base/NAME":
            new.append((element, f"<{element.tag}/>".encode()))
    return setup_places.replaced(data, new).decode()
