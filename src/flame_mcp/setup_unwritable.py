"""Places of a setup that Flame did not take a write at, measured on new nodes of 43 types on
Flame 2025.2.4 and 2026.2.3."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Final

HEADING: Final[str] = "it is the heading of other channels: Flame keeps no value there"
KEPT_BY_FLAME: Final[str] = "Flame sets it itself: a write does not change it"
NEW_NODE: Final[str] = (
    "a write did not change it on a new node; it may depend on the mode or the analysis of the node"
)
_BOX = "State/BlurBoxTop/Channel:BoxGaussian"
_DIRECTIONAL = "State/BlurDirectTop/Channel:Directional"
_RADIAL = "State/BlurRadialTop/Channel:Radial"
_WEIGHT = "State/CCBlurRGBTopCh/Channel:WeightYUV"
_CORNERS = (
    ("", ""),
    ("1", "upper_left"),
    ("2", "lower_left"),
    ("3", "lower_right"),
    ("4", "upper_right"),
)
_DRAWING = "State/EFFECTS/effect/EFFECT"

_REFUSED: Final[tuple[tuple[str, Mapping[str, str]], ...]] = (
    (
        "State/BlurType",
        dict.fromkeys(
            (
                _BOX,
                _DIRECTIONAL,
                _RADIAL,
                "State/BlurDefocusFFTTop/Channel:Defocus",
                "State/WeightTopChannel/Channel:WeightYUV",
            ),
            HEADING,
        ),
    ),
    (
        "State/GlowBlurMode",
        dict.fromkeys(
            (
                _BOX,
                _DIRECTIONAL,
                _RADIAL,
                "State/Colour1TopChannel/Channel:Colour1",
                "State/Colour2TopChannel/Channel:Colour2",
            ),
            HEADING,
        ),
    ),
    (
        "State/MedianCriteria",
        dict.fromkeys(
            ("State/DenoiseGain/Channel:Gain", "State/NoiseCurvesTop/Channel:NoiseCurves"), HEADING
        ),
    ),
    (
        "State/LensDistortionMode",
        {
            f"State/PerspXYChn/LensDistortionPersp{side}{number}/Channel:{name or side.lower()}": (
                HEADING
            )
            for side in ("From", "To")
            for number, name in _CORNERS
        },
    ),
    (
        "State/NormalizationGain",
        {"State/BoxState/MasterChannel/Channel:ScatterBox": HEADING},
    ),
    (
        "State/MOBLUR_PARAMS/MB_MOTIONBLURTYPE_TOKEN",
        {"State/MOBLUR_PARAMS/MB_Motion_Convert_TOKEN/Channel:MotionConvert": HEADING},
    ),
    (
        "State/GLOBAL_PARAMS/STROKES_STATE_CLAMPINPUT_TOKEN",
        dict.fromkeys(
            (
                f"{_DRAWING}/CUSTOM_PARAMS/DRAWING_EFFECT_DRAWING_SOURCE_TOKEN/Channel:Source",
                f"{_DRAWING}/CUSTOM_PARAMS/Lapping_TOKEN/Channel:Drawing",
                f"{_DRAWING}/TOP_CHANNEL/Channel:layer1",
                "State/GLOBAL_PARAMS/STROKES_STATE_BGCOLOR_TOKEN/Channel:BackgroundColour",
            ),
            HEADING,
        ),
    ),
    ("State/ResizeType", dict.fromkeys(("State/AutoKey", "State/Regen"), KEPT_BY_FLAME)),
)
"""(a place that only this type of node has, place -> why a write there is refused). No saved setup
that was looked at has a value at a heading, or another value at the others."""

_DOUBTFUL: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("State/BlurType", tuple(f"{_WEIGHT}/{name}" for name in "YUV")),
    (
        "State/TW_RetimerMode",
        ("State/TW_CustomStartFrame", "State/TW_StartFrameMode", "State/TW_DisplaySpeedFPS"),
    ),
    (
        "State/MedianCriteria",
        tuple(
            f"State/NoiseCurvesCURVES/Curve[{number}]/Shape/Channel:NoiseCurve{colour}"
            for number, colour in enumerate("RGB", 1)
        ),
    ),
    ("State/RegrainFilmStock", ("State/RegrainPixelFormat",)),
    ("State/EdgeMethod", ("State/EdgeNoiseSizeX[2]/Channel:{node}/Noise/Size/Y",)),
    (
        "State/OSKSpillR",
        tuple(f"State/Animation/Channel:Master_Key/Patch/Patch{n}/Matrix" for n in (1, 2, 3)),
    ),
)
"""(a place that only this type of node has, the places where a write may do nothing)."""


def why_refused(place: str, places: Collection[str]) -> str | None:
    """Why a write at `place` does nothing, in a setup that has `places`."""
    for mark, refused in _REFUSED:
        if mark in places and place in refused:
            return refused[place]
    return None


def write_note(place: str, places: Collection[str]) -> str | None:
    """What to know before a write at `place`."""
    why = why_refused(place, places)
    if why is not None:
        return f"cannot be written: {why}"
    doubtful = any(mark in places and place in listed for mark, listed in _DOUBTFUL)
    return NEW_NODE if doubtful else None
