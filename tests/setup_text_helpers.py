"""Small synthetic setup texts in the two forms Flame writes: the line form (`.mask`, `.action`)
and the XML form (`.correct_node`, `.blur_node` ...). No file of a real project is used."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

Point = tuple[float, float, float, float, float, float]

SQUARE: tuple[Point, ...] = (
    (180, 5, -10, -10, 0, 5),
    (270, 5, 10, -10, 90, 5),
    (0, 5, 10, 10, 180, 5),
    (90, 5, -10, 10, 270, 5),
)


def line_channel(
    name: str, value: float = 0, keys: Sequence[tuple[float, float]] = (), extra: str = ""
) -> str:
    lines = [f"\t\tChannel {name}", "\t\t\tExtrapolation constant", f"\t\t\tValue {value}"]
    if keys:
        lines += [f"\t\t\tSize {len(keys)}", "\t\t\tKeyVersion 2"]
    for position, (frame, key_value) in enumerate(keys):
        lines += [
            f"\t\t\tKey {position}",
            f"\t\t\t\tFrame {frame}",
            f"\t\t\t\tValue {key_value}",
            "\t\t\t\tRHandle_dX 0.25",
            "\t\t\t\tRHandle_dY 1",
            "\t\t\t\tLHandle_dX -0.25",
            "\t\t\t\tLHandle_dY -1",
            "\t\t\t\tFrameLock yes",
            "\t\t\t\tCurveMode bezier",
            "\t\t\t\tCurveOrder cubic",
            "\t\t\t\tTangentMode smooth",
            "\t\t\t\tEnd",
        ]
    if extra:
        lines.append("\t\t\t" + extra)
    return "\n".join([*lines, "\t\t\tUncollapsed", "\t\t\tEnd"])


def axis(name: str, channels: Sequence[str], tracking: int = 0) -> str:
    body = "\n".join(channels)
    return (
        f"Node Axis\n\tName {name}\n\tNumber 4\n\tSpecifics\n\t{{\n{body}\n\t\tChannelEnd\n"
        f"\t\tTrackable\n\t\tTrackingMode {tracking}\n\t\tShapes 0\n\t}}\nEnd"
    )


def _points(points: Sequence[Point]) -> list[str]:
    lines = [f"VertexCount {len(points)}"]
    lines += [f"PointData {number}" for point in points for number in point]
    lines += [f"IndexesCount {len(points)}"]
    return lines + [f"Indexes {101 + 2 * i}" for i in range(len(points))]


def gmask(
    name: str,
    points: Sequence[Point] = SQUARE,
    shapes: Mapping[int, Sequence[Point]] | None = None,
    channels: Sequence[str] = (),
    gradient: Sequence[tuple[float, float]] = (),
    offsets: Sequence[Point] | None = None,
) -> str:
    """`shapes` is {frame: points}; the `shape` channel gets one key for each, whose value is the
    number of the shape."""
    keyed = dict(shapes or {})
    lines = ["VertexCount " + str(len(points)), "VertexTupleSize 6"]
    lines += [f"GradientCount {len(gradient)}", "CurrentShape"]
    lines += [*_points(points), f"Shapes {len(keyed)}"]
    for index, (frame, shape) in enumerate(keyed.items()):
        lines += [f"Shape {index}", f"Frame {frame}", f"Index {index}", *_points(shape)]
    lines += ["InterpolationType 0", "CurrentShape", *_points(offsets or [(0,) * 6] * len(points))]
    lines += ["Shapes 0", "InterpolationType 0", "CurrentShape", f"ValueCount {2 * len(gradient)}"]
    lines += [*(f"Value {number}" for point in gradient for number in point), "Shapes 0"]
    body = "\n".join("\t\t" + line for line in lines)
    keys = [(frame, index) for index, frame in enumerate(keyed)]
    tail = "\n".join([line_channel("shape", 0, keys), *channels])
    return (
        f"Node GMask\n\tName {name}\n\tNumber 5\n\tSpecifics\n\t{{\n{body}\n{tail}\n"
        "\t\tChannelEnd\n\t\tTrackable\n\t\tTrackingMode 0\n\t}\nEnd"
    )


def camera(name: str = "Default", distance: float = 1483.637695312) -> str:
    """The camera of a frame that is 1080 high."""
    channels = [
        line_channel("position/z", distance),
        line_channel("near", 1),
        line_channel("far", 10000),
        line_channel("fov", 40),
    ]
    body = "\n".join(channels)
    return f"Node Camera\n\tName {name}\n\tSpecifics\n\t{{\n{body}\n\t\tChannelEnd\n\t}}\nEnd"


def mask_text(*nodes: str) -> str:
    header = (
        "Module Mask\nProgram Flame\nVersion 2025.2.4\n\nFrameWidth 1920\nFrameHeight 1080\n"
        "FrameAspectRatio 1.777777791\n\n"
        "\tTopLevelChannel\n\t\tChannel mask1\n\t\t\tUncollapsed\n\t\t\tEnd\n"
    )
    footer = "ConcreteEnd\n" + line_channel("output/gain", 2) + "\n"
    return header + "\n".join(nodes) + "\n" + footer


CORRECT_XML = (
    "<Setup><Base><NAME>cc1</NAME></Base><State><Curves>"
    '<Channel Name="luminance"><Extrap>linear</Extrap><Value>1</Value><Size>2</Size><KFrames>'
    '<Key Index="0"><Frame>0</Frame><Value>0</Value><RHandle_dX>0.3</RHandle_dX>'
    "<RHandle_dY>0.3</RHandle_dY><LHandle_dX>-0.3</LHandle_dX><LHandle_dY>-0.3</LHandle_dY>"
    "<CurveMode>bezier</CurveMode><CurveOrder>cubic</CurveOrder>"
    "<TangentMode>smooth</TangentMode></Key>"
    '<Key Index="1"><Frame>1</Frame><Value>1</Value><CurveMode>hermite</CurveMode>'
    "<CurveOrder>linear</CurveOrder></Key></KFrames><Uncollapsed/></Channel></Curves>"
    '<Master><Channel Name="master/gain"><Extrap>constant</Extrap><Value>105.5</Value></Channel>'
    '<Channel Name="master/gamma"><Extrap>constant</Extrap></Channel></Master>'
    '<Other><Channel Name="master/gain"><Extrap>constant</Extrap><Value>7</Value></Channel>'
    '<Channel Name="a &amp; b"/></Other></State></Setup>'
)
