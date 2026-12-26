"""Synthetic setups whose channels need a place: names that repeat, a Matchbox, an OFX, a curve."""

from __future__ import annotations


def channel(name: str, value: float | None = None, inside: str = "") -> str:
    held = "" if value is None else f"<Extrap>constant</Extrap><Value>{value:g}</Value>"
    return f'<Channel Name="{name}">{held}{inside}<Uncollapsed/></Channel>'


SPREAD = (
    "<Setup><Base><NAME>n1</NAME><Frames>0</Frames></Base><State>"
    f"<TopChannel>{channel('n1')}</TopChannel><InvMatte>False</InvMatte><OutputMode>0</OutputMode>"
    f"<Mode>1</Mode><Stretch><StretchAmount>{channel('Amount', 2)}</StretchAmount></Stretch>"
    f"<Parallax><ParallaxAmount>{channel('Amount', 3)}</ParallaxAmount>"
    "<ParallaxWrapping>1</ParallaxWrapping></Parallax>"
    "<Shape><Size>3</Size><Label>soft</Label></Shape></State></Setup>"
)
STRETCH = "State/Stretch/StretchAmount/Channel:Amount"
PARALLAX = "State/Parallax/ParallaxAmount/Channel:Amount"


def shader(node: str = "n1", before: str = "scene/") -> str:
    """`before` is empty in a node just made."""
    amount = channel(f"{before}{node}/A2Beauty/FilterAmount", 0.5)
    return (
        f"<Setup><Base><NAME>{node}</NAME></Base><State><NbPasses>3</NbPasses>"
        f"<TopChannel>{channel(node)}</TopChannel><ShaderParameters>"
        f"<Parameter><Data>{amount}</Data></Parameter>"
        "<Parameter><value>0</value></Parameter>"
        f"<Parameter><Data>{channel('X', 1)}</Data></Parameter>"
        f"<Parameter><Data>{channel('X', 2)}</Data></Parameter>"
        "</ShaderParameters></State></Setup>"
    )


AMOUNT = "State/ShaderParameters/Parameter[1]/Data/Channel:{node}/A2Beauty/FilterAmount"
INVERT = "State/ShaderParameters/Parameter[2]/value"

OFX_NODE = (
    "<Setup><Base><NAME>n1</NAME></Base><State><OpenFX_Width>1920</OpenFX_Width></State></Setup>"
)
OFX = (
    '<OFXParameters><Parameter Name="menu" Type="Popup"><value>0</value></Parameter>'
    f'<Parameter Name="blur" Type="Float"><Data>{channel("Blur_Amt", 0.5)}</Data></Parameter>'
    "</OFXParameters>"
)
BLUR = "Parameter:blur/Data/Channel:Blur_Amt"
MENU = "Parameter:menu/value"


def resize(width: int, height: int) -> str:
    """A Resize & Crop; the size of the source is 0 in a node that was just made."""
    names = ("Position/x", "Scaling/x", "Resolution/Width")
    return (
        f"<Setup><Base><NAME>n1</NAME></Base><State><SavedWidth>{width}</SavedWidth>"
        f"<SavedHeight>{height}</SavedHeight><ResizeType>1</ResizeType>"
        f"<ResizeChannels>{''.join(map(channel, names))}</ResizeChannels></State></Setup>"
    )


SCALING = "State/ResizeChannels/Channel:Scaling/x"


def _point(index: int, at: float) -> str:
    return (
        f'<Key Index="{index}"><Frame>{at:g}</Frame><Value>{at:g}</Value>'
        "<DeleteLock>True</DeleteLock><CurveMode>bezier</CurveMode>"
        "<CurveOrder>cubic</CurveOrder><TangentMode>smooth</TangentMode></Key>"
    )


_KEYS = f"<Size>2</Size><KeyVersion>2</KeyVersion><KFrames>{_point(0, 0)}{_point(1, 1)}</KFrames>"
GRADE = (
    "<Setup><Base><NAME>cc1</NAME></Base><State><ColourCorrection><RedSuppress>0</RedSuppress>"
    f"<CorrectionCurves><RedCurve>{channel('red', 1, _KEYS + '<Colour><R>1</R></Colour>')}"
    f"</RedCurve></CorrectionCurves><CorrectionLayers>{channel('master')}"
    f"{channel('master/gamma', 1)}{channel('master/offset', 0)}{channel('master/gain', 100)}"
    "</CorrectionLayers></ColourCorrection></State></Setup>"
)
RED = "State/ColourCorrection/CorrectionCurves/RedCurve/Channel:red"
SUPPRESS = "State/ColourCorrection/RedSuppress"


# --- the line form of a Matte Blend or Colour Blend, and the three files of a Render


def _line_curve(name: str, ends: tuple[int, int]) -> str:
    slope = (ends[1] - ends[0]) / 3
    keys = "".join(
        f"\t\t\t\tKey {i}\n\t\t\t\t\tFrame {i}\n\t\t\t\t\tValue {ends[i]}\n"
        f"\t\t\t\t\tRHandle_dX 0.333333333\n\t\t\t\t\tRHandle_dY {slope:.9f}\n"
        f"\t\t\t\t\tLHandle_dX -0.333333333\n\t\t\t\t\tLHandle_dY {-slope:.9f}\n"
        "\t\t\t\t\tCurveMode bezier\n\t\t\t\t\tCurveOrder cubic\n"
        "\t\t\t\t\tTangentMode smooth\n\t\t\t\t\tEnd\n"
        for i in (0, 1)
    )
    return (
        f"\tCurrent_Shape 1\n\t\t\tChannel {name}\n\t\t\t\tExtrapolation constant\n"
        f"\t\t\t\tValue 0\n\t\t\t\tSize 2\n\t\t\t\tKeyVersion 2\n{keys}"
        "\t\t\t\tColour 0 0 0\n\t\t\t\tUncollapsed\n\t\t\t\tEnd\n\t\t\tShape_End\n"
    )


def _layer(number: int) -> str:
    opacity = (
        f"\t\t\tOpacityCurve\n\t\t\tChannel LayerOpacity_{number}\n"
        "\t\t\t\tExtrapolation constant\n\t\t\t\tValue 100\n\t\t\t\tUncollapsed\n\t\t\t\tEnd\n"
    )
    return (
        f"Layer\n\tName layer{number}\n\tLayerId {number - 1}\n\tHiddenFlag 0\n"
        "\tBlendingMode 10\n\tOpType 7\n\tNode\n\t\tOpNode 8\n\tEndNode\n\tFrontCurve\n"
        f"{_line_curve(f'FrontCurve_L{number}', (0, 1))}\t\t\tBackCurve\n"
        f"{_line_curve(f'BackCurve_L{number}', (1, 0))}{opacity}\t\tEndLayer\n"
    )


BLEND = f"InputNode 3\n{_layer(1)}{_layer(2)}}}\n"

RENDER = {
    "output_node": (
        "<Setup><Base><NAME>render1</NAME></Base><State>"
        f"<TopChannel>{channel('render1')}</TopChannel><StepFrame>1</StepFrame>"
        "<UseLuts>False</UseLuts></State></Setup>"
    ),
    "lut_node": (
        "<Setup><Base></Base><State><LogLinTargetPixelFormat>143</LogLinTargetPixelFormat>"
        "</State></Setup>"
    ),
    "resize_node": resize(1920, 1080),
}
