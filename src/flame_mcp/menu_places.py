"""Which menu of Flame's screen each setting of a setup is, so its number has a title.

The pairs were made from the names on both sides. Each was then
looked at on the panel of a node with the number written: several definitions may name one menu, and
an old one lists other entries (`default.blur` is not the panel of a Blur)."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Final

from flame_mcp.menu_titles import Menu, Titles, titles_of
from flame_mcp.shader_menu import only_menu

Value = bool | float


@dataclass(frozen=True)
class MenuBy:
    """The menu depends on another setting."""

    place: str
    menus: Mapping[int, Menu]


def _simple(panel: str, item: str) -> Menu:
    return Menu("simple_nodes_common", panel, item)


_TRANSFORM = "State/TwoDTransformsState/TwoDTrans"
_MOTION_BLUR = "State/MOBLUR_PARAMS/MB_"
_STROKES = "State/GLOBAL_PARAMS/STROKES_STATE_"

_BLUR: Final[Mapping[str, Menu | MenuBy]] = {
    "State/BlurType": Menu("rgb_blur", "RGBBlurNode", "RGBBlurSelectBlurMode"),
    "State/BlurRadialMode": Menu("rgb_blur", "RGBBlurRadialParam_Old", "RGBBlurRadialMode"),
    "State/BlendMode": Menu("rgb_blur", "RGBBlurBlendingModes", "RGBBlurBlendMode"),
}
_COMP: Final[Mapping[str, Menu | MenuBy]] = {
    "State/BlendingType": Menu("comp", "CompUI_BlendSection", "CompUIBlendingType"),
    "State/BlendingMode": MenuBy(
        "State/BlendingType",
        {
            0: Menu("comp", "CompUI_BlendType_Flame", "CompUIBlendingMode"),
            1: Menu("comp", "CompUI_BlendType_Photoshop", "CompUIBlendingMode"),
            2: Menu("comp", "CompUI_BlendType_Gimp", "CompUIBlendingMode"),
        },
    ),
    "State/FrontMatteType": Menu("comp", "MenuInfoPPFXCompSub", "CompUIFgMatteTypeMiniUI"),
    "State/FrontPremState": Menu("comp", "CompUI_Front", "CompUIFgPremState"),
    "State/BackPremState": Menu("comp", "CompUI_Front", "CompUIBgPremState"),
    "State/OutputPremState": Menu("comp", "CompUI_Result", "CompUIDstPremState"),
}
_GLOW: Final[Mapping[str, Menu | MenuBy]] = {
    "State/GlowBlurMode": Menu("glow", "GlowNode", "GlowSelectBlurMode"),
    "State/GlowLogicOp": Menu("glow", "GlowBlendingActive", "GlowBlendMode"),
    "State/BlurFieldFrameMode": Menu("glow", "GlowNode", "GlowFieldMode"),
    "State/BlurRadialMode": Menu("glow", "GlowRadialParam_Old", "RGBBlurRadialMode"),
    "State/ResultType": Menu("glow", "GlowBlending", "GlowResultType"),
    "State/OutmatteType": Menu("glow", "GlowResult", "GlowOutmatteType"),
}
_MATTE_EDGE: Final[Mapping[str, Menu | MenuBy]] = {
    "State/EdgeMethod": Menu("matte_edge", "EdgesModeSubMenuGreyOut", "EdgeModeValue"),
    "State/EdgeShrinkMode": Menu("matte_edge", "EdgeUIShrinkSwitchGreyOut", "EdgeUIShrinkMode"),
    "State/EdgeNoiseMode": Menu("matte_edge", "EdgeUINoiseSwitchGreyOut", "EdgeUINoiseModeValue"),
}
_TIMEWARP: Final[Mapping[str, Menu | MenuBy]] = {
    "State/TW_RetimerMode": Menu("timewarp_node", "TimewarpProcess", "TimewarpUIRetimerMode"),
    "State/TW_FrameMode": Menu("timewarp_node", "TimewarpTrailOptions", "TimewarpUIFrameMode"),
    "State/TW_SamplingMode": Menu("timewarp_node", "TimewarpUIMix", "TimewarpUISamplingMode"),
    "State/TW_FlowQuality": Menu("timewarp_node", "TimewarpUIQuality", "TimewarpUIQuality"),
}
_MATCH_GRAIN: Final[Mapping[str, Menu | MenuBy]] = {
    "State/ScaleTarget": Menu("match_grain", "MatchGrainScaleTarget", "MatchGrainUIScaleTarget"),
    "State/BlurTarget": Menu("match_grain", "MatchGrainBlurTarget", "MatchGrainUIBlurTarget"),
    "State/GainTarget": Menu("match_grain", "MatchGrainGainTarget", "MatchGrainUIGainTarget"),
    "State/OutputMode": Menu("match_grain", "MatchGrainOutput", "MatchGrainUIOutputMode"),
}
_DENOISE: Final[Mapping[str, Menu | MenuBy]] = {
    "State/MedianMode": Menu("denoise", "MedianFilterSettingsEnabled", "DenoiseUIMedianFilterMode"),
    "State/MedianCriteria": Menu(
        "denoise", "MedianFilterSettingsEnabled", "DenoiseUIMedianFilterCriteria"
    ),
}
_MOTION_BLUR_MENUS: Final[Mapping[str, Menu | MenuBy]] = {
    f"{_MOTION_BLUR}MOTIONBLURTYPE_TOKEN": Menu("motion_blur", "MoBlurUI", "MB_MOTIONBLURTYPE"),
    f"{_MOTION_BLUR}MC_INPUT_TYPE_TOKEN": Menu(
        "motion_blur", "MoBlurVectorTypeContainerMenu", "MB_MC_INPUT_TYPE"
    ),
}
_REGRAIN: Final[Mapping[str, Menu | MenuBy]] = {
    "State/RegrainFilmStock": Menu("regrain", "RegrainUIFilmStock", "RegrainUIFilmStock"),
    "State/RegrainBackMode": Menu("regrain", "RegrainUIBackMatte", "RegrainUIBackMode"),
    "State/RegrainMatteMode": Menu("regrain", "RegrainUIBackMatte", "RegrainUIMatteMode"),
}
_LENS_DISTORT: Final[Mapping[str, Menu | MenuBy]] = {
    "State/LensDistortionMode": Menu("lens_distort", "LensDistortionUI", "LensDistortionUIMode"),
    "State/LensDistortionFilter": Menu(
        "lens_distort", "LensDistortionUI", "LensDistortionUIFilter"
    ),
    "State/LensDistortionFitRes": Menu(
        "lens_distort", "LensDistortionUI", "LensDistortionUIFitResolution"
    ),
    "State/LensDistortionPerspMode": Menu(
        "lens_distort", "LensDistortionUIPerspectiveMenu", "LensDistortionUIPerspMode"
    ),
}
_STMAP: Final[Mapping[str, Menu | MenuBy]] = {
    "State/Mode": Menu("stmap", "STMapUI", "STMapUIMode"),
    "State/WindowsSource": Menu("stmap", "STMapWindowsSourceMenu", "STMapUIWindowsSource"),
    "State/Wrapping": Menu("stmap", "STMapWrapping", "STMapUIWrapping"),
    "State/Filter": Menu("stmap", "STMapFilter", "STMapUIFilter"),
}
_PIXEL_SPREAD: Final[Mapping[str, Menu | MenuBy]] = {
    "State/Mode": Menu("pixel_spread", "PixelSpreadUI", "PixelSpreadModeValue"),
    "State/OutputMode": Menu("pixel_spread", "PixelSpreadUI", "PixelSpreadOutputMode"),
    "State/MatteOutputMode": Menu("pixel_spread", "PixelSpreadUI", "PixelSpreadMatteOutputMode"),
    "State/Parallax/ParallaxWrapping": Menu(
        "pixel_spread", "PixelSpreadParallaxMenu", "PixelSpreadParallaxWrapping"
    ),
}
_2D_TRANSFORM: Final[Mapping[str, Menu | MenuBy]] = {
    f"{_TRANSFORM}Type": Menu("2d_transform", "DDTransformUI", "TwoDTransformsType"),
    f"{_TRANSFORM}FilterMode": Menu(
        "2d_transform", "TwoDTransformsFilterModeAll", "TwoDTransformsFilterMode"
    ),
    f"{_TRANSFORM}FitResMode": Menu(
        "2d_transform", "ddTransformCommonOutputSelectorWithAuto", "TwoDTransformsFitResMode"
    ),
    f"{_TRANSFORM}PadingMode": Menu(
        "2d_transform", "ddTransformRepeatModeSetting", "TwoDTransformsPaddingMode"
    ),
    "State/DDTransformBlendMode": Menu(
        "2d_transform", "DDTransformUIBlendMode", "DDTransformBlendMode"
    ),
    "State/DDStabFramingMode": Menu(
        "2d_transform", "DDTransformUIStbFraming", "DDTransformUIStbFramingMode"
    ),
}
_COLOUR_SOURCE: Final[Mapping[str, Menu | MenuBy]] = {
    "State/GradientMode": _simple("ColourGradient", "ColourGradientMode"),
    "State/TwoColoursMode": _simple("ColourTwoColoursModeMenu", "ColourTwoColoursMode"),
    "State/CircularMode": _simple("ColourCircularModeMenu", "ColourCircularMode"),
}
_RESIZE: Final[Mapping[str, Menu | MenuBy]] = {
    "State/ResizeType": _simple("ResizeUIOptionMenu", "ResizeUIOption"),
    "State/ResizeQuality": _simple("ResizeUIQualityButton", "ResizeUIQuality"),
}
_STYLIZE: Final[Mapping[str, Menu | MenuBy]] = {
    "State/EFFECTS/effect/EFFECT/CUSTOM_PARAMS/DRAWING_EFFECT_STROKESTYPE_TOKEN": Menu(
        "strokes", "StrokesUIDrawingCommon", "drawing_effect_strokesType"
    ),
    f"{_STROKES}CLAMPINPUT_TOKEN": Menu(
        "strokes", "StrokesNodeSetupPrefs", "strokes_state_clampinput"
    ),
    f"{_STROKES}CLAMPOUTPUT_TOKEN": Menu(
        "strokes", "StrokesNodeSetupPrefs", "strokes_state_clampoutput"
    ),
}
BY_NODE: Final[tuple[tuple[str, Mapping[str, Menu | MenuBy]], ...]] = (
    ("State/BlurType", _BLUR),
    ("State/MattesComposition", _COMP),
    ("State/GlowBlurMode", _GLOW),
    ("State/EdgeMethod", _MATTE_EDGE),
    ("State/TW_RetimerMode", _TIMEWARP),
    ("State/NormalizationGain", _MATCH_GRAIN),
    ("State/MedianCriteria", _DENOISE),
    (f"{_MOTION_BLUR}MOTIONBLURTYPE_TOKEN", _MOTION_BLUR_MENUS),
    ("State/RegrainFilmStock", _REGRAIN),
    ("State/LensDistortionMode", _LENS_DISTORT),
    ("State/WindowsSource", _STMAP),
    ("State/Parallax/ParallaxWrapping", _PIXEL_SPREAD),
    (f"{_TRANSFORM}Type", _2D_TRANSFORM),
    ("State/TwoColoursMode", _COLOUR_SOURCE),
    ("State/ResizeType", _RESIZE),
    (f"{_STROKES}CLAMPINPUT_TOKEN", _STYLIZE),
    ("State/MonoType", {"State/MonoType": _simple("MonochromeButtons", "MonochromeUIChannel")}),
    ("State/AverageType", {"State/AverageType": _simple("AverageNode", "AverageUIType")}),
)
"""(a place that only this type of node has, its menus)."""


def options_of(
    place: str, settings: Mapping[str, Value], version: str, description: str = ""
) -> Titles:
    """The titles of the menu at `place` by number, in a setup with these settings; empty when it
    is no known menu or the installed Flame does not say. `description` is the one of a shader."""
    shader = only_menu(description, settings) if description else None
    if shader is not None and shader[0] == place:
        return shader[1]
    menu = _menu_of(place, settings)
    if isinstance(menu, MenuBy):
        menu = menu.menus.get(int(settings.get(menu.place, -1)))
    return {} if menu is None else titles_of(menu, version)


def depends_on(place: str, settings: Collection[str]) -> str | None:
    """The setting that decides which menu is at `place`."""
    menu = _menu_of(place, settings)
    return menu.place if isinstance(menu, MenuBy) else None


def _menu_of(place: str, settings: Collection[str]) -> Menu | MenuBy | None:
    for mark, menus in BY_NODE:
        if mark in settings and place in menus:
            return menus[place]
    return None
