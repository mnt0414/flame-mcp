"""Which names of a setup to offer when the one asked for cannot be written. No Flame here."""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Sequence
from difflib import SequenceMatcher
from typing import Final

MAX_NEAR: Final[int] = 5
MAX_LISTED: Final[int] = 10
MAX_HINTS: Final[int] = 5
"""How many of the names refused in one call get a suggestion."""
MIN_LIKENESS: Final[float] = 0.6
"""Of two names that share no word, as `SequenceMatcher` counts it."""
_CHANNEL: Final[str] = "Channel:"
_STATE: Final[str] = "State/"
_WORD: Final[re.Pattern[str]] = re.compile(r"[^\W_]+")


def _short(name: str) -> str:
    """What tells a place apart: what is around it is the same for many others."""
    if _CHANNEL in name:
        return name.rpartition(_CHANNEL)[2]
    return name.rpartition("/")[2] if name.startswith(_STATE) else name


def near(asked: str, names: Iterable[str]) -> list[str]:
    """The names most like `asked`, best first: they share a word with it or are spelled alike."""
    wanted = _short(asked).lower()
    words = set(_WORD.findall(wanted))
    matcher = SequenceMatcher(b=wanted, autojunk=False)
    scored = []
    for name in dict.fromkeys(names):
        short = _short(name).lower()
        shared = len(words & set(_WORD.findall(short)))
        matcher.set_seq1(short)
        likeness = matcher.ratio()
        if shared or likeness >= MIN_LIKENESS:
            scored.append((shared / max(len(words), 1) + likeness, name))
    scored.sort(key=lambda row: -row[0])
    return [name for _score, name in scored[:MAX_NEAR]]


def did_you_mean(asked: str, names: Iterable[str]) -> str:
    """Text to put after "there is no ...", empty when no name is like it."""
    found = near(asked, names)
    return f" (did you mean {_quoted(found, ' or ')}?)" if found else ""


def one_inside(names: Iterable[str]) -> str:
    """Text to put after the refusal of a folder: the channels in it, the nearest ones first."""
    inside = sorted(names, key=lambda name: name.count("/"))
    return f"; give one of them: {listed(inside)}" if inside else ""


def the_curves(names: Collection[str]) -> str:
    """Text to put after a refusal: the colour curves there are, or nothing."""
    return f"; the curves are {listed(names)}" if names else ""


def listed(names: Collection[str]) -> str:
    """The first names, and how many more there are."""
    shown = list(names)[:MAX_LISTED]
    more = len(names) - len(shown)
    return _quoted(shown, ", ") + (f" and {more} more" if more else "")


def _quoted(names: Sequence[str], between: str) -> str:
    return between.join(map(repr, names))
