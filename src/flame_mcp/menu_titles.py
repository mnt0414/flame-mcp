"""The titles of the entries of a menu on Flame's screen, by the number a setup keeps.

They are read from the panel definitions of the installed Flame (`menu/default.*`), so they are
those of the version that runs. A definition lists what is on the panel one item after another:
`Title` lines (or `TitleVal <number>, <title>`), then how it looks, then the name of the item. The
kind of button stays the same until the next `Button` line."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Final

from flame_mcp import transport

INSTALL_ROOT: Final[Path] = Path("/opt/Autodesk")
PRODUCTS: Final[tuple[str, ...]] = ("flame", "flameassist", "flare")
_VERSION: Final[re.Pattern[str]] = re.compile(r"[0-9][0-9A-Za-z._]*")
_NUMBERED: Final[re.Pattern[str]] = re.compile(r"TitleVal\s+(-?\d+)\s*,\s*(.*)")
_ITEM: Final[re.Pattern[str]] = re.compile(r"[A-Za-z_]\w*")
_LOOKS: Final[frozenset[str]] = frozenset(
    {
        "Active",
        "Box",
        "Centered",
        "Font",
        "InActive",
        "Location",
        "MenuContainerEnd",
        "MenuContainerStart",
        "NoPopUp",
        "NoPopup",
        "RelLocation",
        "RelSize",
        "Size",
        "TextAt",
    }
)
"""Lines about how an item looks; they are no name."""

Titles = Mapping[int, str]


@dataclass(frozen=True)
class Menu:
    file: str
    """`blur` for `default.blur`."""
    panel: str
    """The `Menu` block of the file that holds the item."""
    item: str


def _panels(text: str) -> dict[tuple[str, str], dict[int, str]]:
    """(panel, item) -> its titles, for every item that is a menu. The first one of a name stays."""
    found: dict[tuple[str, str], dict[int, str]] = {}
    panel, is_menu, in_titles = "", False, False
    titles: dict[int, str] = {}
    for line in text.splitlines():
        words = line.split()
        if not words or words[0].startswith("#") or words[0] == "Separator":
            continue
        word = words[0]
        if word == "Menu" and not line[0].isspace():
            panel, is_menu, titles = words[1].rstrip(",") if len(words) > 1 else "", False, {}
        elif word in ("Title", "TitleVal"):
            if not in_titles:
                titles = {}
            numbered = _NUMBERED.match(line.strip())
            if numbered is not None:
                titles[int(numbered[1])] = numbered[2].strip()
            elif word == "Title":
                titles[len(titles)] = line.strip()[len("Title") :].strip()
        elif word == "Button":
            is_menu = len(words) > 1 and words[1].startswith("PopupButton")
        elif word == "Box":
            titles = {}
        elif word not in _LOOKS and _ITEM.fullmatch(word) is not None:
            if is_menu and titles:
                found.setdefault((panel, word), titles)
            titles = {}
        in_titles = word in ("Title", "TitleVal")
    return found


def running_version(run_dir: Path | None) -> str:
    """The version of the Flame that answers; empty when none does, or more than one."""
    found = transport._discover(run_dir if run_dir is not None else transport.default_run_dir())
    return found.flame_version if isinstance(found, transport.BridgeCandidate) else ""


@lru_cache(maxsize=64)
def _read(path: Path, _changed: int) -> dict[tuple[str, str], dict[int, str]]:
    return _panels(path.read_text(encoding="latin-1"))


def titles_of(menu: Menu, version: str) -> Titles:
    """The titles in Flame `version` by number; empty when the definition cannot be read or has no
    such menu."""
    if _VERSION.fullmatch(version) is None:
        return {}
    for product in PRODUCTS:
        path = INSTALL_ROOT / f"{product}_{version}" / "menu" / f"default.{menu.file}"
        try:
            return _read(path, path.stat().st_mtime_ns).get((menu.panel, menu.item), {})
        except OSError:
            continue
    return {}
