"""Two settings of an inner node that the Python API has no attribute for, in a saved `.mask` or
`.action` setup: the `Flags` line, which says whether the node is hidden and is not there when it
has no flag, and the `Invert` line of a GMask. No Flame here."""

from __future__ import annotations

from typing import Final

from flame_mcp.setup_channels import SetupFormatError
from flame_mcp.setup_shapes import mask_span
from flame_mcp.setup_write import inner_span

HIDDEN: Final[str] = "HIDDEN"
SEPARATOR: Final[str] = "&"
_AFTER: Final[str] = "PosY"


def read_flags(text: str, name: str) -> tuple[str, ...]:
    """The flags of the inner node, such as HIDDEN. Raises `SetupFormatError`."""
    lines = text.split("\n")
    at = _line(lines, name, "Flags")
    held = "" if at is None else lines[at].strip().removeprefix("Flags").strip()
    return tuple(held.split(SEPARATOR)) if held else ()


def _line(lines: list[str], name: str, head: str) -> int | None:
    start, end = inner_span(lines, name)
    for index in range(start, end):
        if lines[index].strip() == "{":
            return None
        if lines[index].startswith(f"\t{head} "):
            return index
    return None


def set_hidden(text: str, name: str, hidden: bool) -> str:
    """`text` with the node hidden or shown, its other flags as they are."""
    flags = read_flags(text, name)
    if (HIDDEN in flags) == hidden:
        raise SetupFormatError(f"nothing to change: {name!r} is {'hidden' if hidden else 'shown'}")
    wanted = (HIDDEN, *flags) if hidden else tuple(flag for flag in flags if flag != HIDDEN)
    lines = text.split("\n")
    at = _line(lines, name, "Flags")
    new = [f"\tFlags {SEPARATOR.join(wanted)}"] if wanted else []
    if at is not None:
        lines[at : at + 1] = new
        return "\n".join(lines)
    after = _line(lines, name, _AFTER)
    if after is None:
        raise SetupFormatError(f"the inner node {name!r} has no {_AFTER} line")
    lines[after + 1 : after + 1] = new
    return "\n".join(lines)


def is_hidden(text: str, name: str) -> bool:
    return HIDDEN in read_flags(text, name)


def _invert_line(lines: list[str], name: str) -> int:
    start, end = mask_span(lines, name)
    for index in range(start, end):
        if lines[index].strip() in ("Invert yes", "Invert no"):
            return index
    raise SetupFormatError(f"the mask {name!r} has no Invert line")


def is_inverted(text: str, name: str) -> bool:
    lines = text.split("\n")
    return lines[_invert_line(lines, name)].strip() == "Invert yes"


def set_inverted(text: str, name: str, inverted: bool) -> str:
    """`text` with the GMask inverted or not."""
    if is_inverted(text, name) == inverted:
        state = "inverted" if inverted else "not inverted"
        raise SetupFormatError(f"nothing to change: {name!r} is {state}")
    lines = text.split("\n")
    at = _invert_line(lines, name)
    lines[at] = f"{lines[at].partition('Invert')[0]}Invert {'yes' if inverted else 'no'}"
    return "\n".join(lines)
