"""The limits of settings that were measured on the screen of Flame 2025.2.4.

A setup keeps a number the screen does not allow: it loads, it is saved again as it is, and it is
cut to the limit when somebody touches the field. So reading the number back does not show that it
is a good one. What is not listed here has no known limit."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Final


@dataclass(frozen=True)
class Range:
    low: float | None = None
    high: float | None = None
    whole: bool = False
    """The number of a menu entry."""

    def why_not(self, value: float) -> str | None:
        if self.low is not None and value < self.low:
            return f"it takes at least {self.low:g}, not {value:g}"
        if self.high is not None and value > self.high:
            return f"it takes at most {self.high:g}, not {value:g}"
        if self.whole and not float(value).is_integer():
            return f"it takes a whole number, the number of a menu entry, not {value:g}"
        return None


def _menu(entries: int) -> Range:
    return Range(0, entries - 1, whole=True)


_LAYERS = "State/ColourCorrection/CorrectionLayers/Channel:"
_SHADER = "State/ShaderParameters/Parameter"
_BEAUTY = "Channel:{node}/A2Beauty"

_PIXEL_SPREAD: Final[Mapping[str, Range]] = {
    "State/Mode": _menu(4),
    "State/OutputMode": _menu(2),
    "State/MatteOutputMode": _menu(2),
    "State/Parallax/ParallaxWrapping": _menu(4),
}
_TRANSFORM_STATE = "State/TwoDTransformsState/TwoDTrans"
_MENU_OF_UNKNOWN_LENGTH: Final[Range] = Range(0, whole=True)
_2D_TRANSFORM: Final[Mapping[str, Range]] = {
    f"{_TRANSFORM_STATE}Type": _menu(2),
    f"{_TRANSFORM_STATE}FilterMode": _MENU_OF_UNKNOWN_LENGTH,
    f"{_TRANSFORM_STATE}PadingMode": _MENU_OF_UNKNOWN_LENGTH,
    f"{_TRANSFORM_STATE}FitResMode": _MENU_OF_UNKNOWN_LENGTH,
}
_COLOUR_CORRECT: Final[Mapping[str, Range]] = {
    **{
        f"State/ColourCorrection/{colour}": _menu(2)
        for colour in (
            "RedSuppress",
            "GreenSuppress",
            "BlueSupress",
            "CyanSuppress",
            "MagentaSuppress",
            "YellowSuppress",
        )
    },
    **{
        f"{_LAYERS}{layer}/{colour}gamma": Range(high=10)
        for layer in ("master", "shadows", "midtones", "highlights")
        for colour in ("", "red/", "green/", "blue/")
    },
}
_A2BEAUTY: Final[Mapping[str, Range]] = {
    f"{_SHADER}[1]/Data/{_BEAUTY}/FilterAmount": Range(high=2.5),
    f"{_SHADER}[7]/Data/{_BEAUTY}/Size": Range(high=10 / 120),
    f"{_SHADER}[8]/Data/{_BEAUTY}/Search_Radius": Range(high=500 / 120),
    f"{_SHADER}[11]/Data/Channel:Highlights": Range(high=1),
    f"{_SHADER}[12]/Data/Channel:Shadows": Range(high=1),
}
_CONCEALER: Final[Mapping[str, Range]] = {
    "Parameter:Concealer2GConcealerThreshold/Data/Channel:Concealer_Threshold": Range(high=1),
}
_BY_NODE: Final[tuple[tuple[str, Mapping[str, Range]], ...]] = (
    ("State/Parallax/ParallaxWrapping", _PIXEL_SPREAD),
    (f"{_TRANSFORM_STATE}Type", _2D_TRANSFORM),
    (f"{_LAYERS}master/gamma", _COLOUR_CORRECT),
    (f"{_SHADER}[1]/Data/{_BEAUTY}/FilterAmount", _A2BEAUTY),
    ("Parameter:Concealer2GConcealerThreshold/Data/Channel:Concealer_Threshold", _CONCEALER),
)
"""(a place that only this type of node has, its ranges)."""
_UNKNOWN: Final[Range] = Range()


def range_of(place: str, places: Collection[str]) -> Range:
    """The limits of `place` in a setup that has `places`."""
    for mark, ranges in _BY_NODE:
        if mark in places and place in ranges:
            return ranges[place]
    return _UNKNOWN
