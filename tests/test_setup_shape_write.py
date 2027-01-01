"""Tests `setup_shape_write`: the points of a GMask rewritten in a saved setup, and judged."""

from __future__ import annotations

import re
from typing import Any

import pytest

from flame_mcp import setup_shape_write as ssw
from flame_mcp import setup_write
from flame_mcp.setup_channels import SetupFormatError
from flame_mcp.setup_shapes import read_mask
from setup_text_helpers import SQUARE, axis, camera, gmask, line_channel, mask_text

RECT: list[dict[str, Any]] = [
    {"x": -30, "y": -10},
    {"x": -30, "y": 20.5},
    {"x": 10, "y": 20.5},
    {"x": 10, "y": -10},
]
RECT_POINTS = tuple((0, 0, p["x"], p["y"], 0, 0) for p in RECT)
MOVED = [{**p, "x": p["x"] + 40} for p in RECT]
MOVED_POINTS = tuple((0, 0, p["x"], p["y"], 0, 0) for p in MOVED)


def flame_mask(name: str = "gmask1", *args: Any, closure: int = 0, **kwargs: Any) -> str:
    """A GMask with the lines of its own that Flame writes around the points."""
    text = gmask(name, *args, **kwargs)
    text = text.replace(
        "\t\tCurrentShape", f"\t\tDegreeAngles {'yes' if closure else 'no'}\n\t\tCurrentShape", 1
    )
    return text.replace("\t\tChannel shape", f"\t\tClosure {closure}\n\t\tChannel shape", 1)


EMPTY = mask_text(camera(), axis("axis1", [line_channel("position/x", 3)]), flame_mask(points=()))
DRAWN = mask_text(flame_mask(closure=1))


def outline(points: Any = None, shapes: Any = None, gradient: Any = None) -> ssw.Outline:
    found, problems = ssw.read_outline(points, shapes, gradient)
    assert found is not None, problems
    return found


def shape_channel(text: str) -> list[tuple[float, float]]:
    channel = setup_write.by_place(text)["gmask1", "shape", 0]
    assert channel is not None
    return [(key.frame, key.value) for key in channel.keys]


def test_the_points_of_a_new_mask_are_written_and_the_spline_is_closed() -> None:
    edited = ssw.edit(EMPTY, "gmask1", outline(RECT))
    mask = read_mask(edited, "gmask1")
    assert (mask.current, mask.shapes) == (RECT_POINTS, ())
    assert "\t\tClosure 1\n" in edited and "\t\tDegreeAngles yes\n" in edited
    assert shape_channel(edited) == []
    assert ssw.judge(edited, edited, "gmask1") == setup_write.Verdict({}, [], [])


def test_the_first_vertex_count_and_the_offsets_follow_the_points() -> None:
    lines = [line.strip() for line in ssw.edit(EMPTY, "gmask1", outline(RECT)).split("\n")]
    assert [line for line in lines if line.startswith("VertexCount")] == ["VertexCount 4"] * 3
    assert [line for line in lines if line.startswith("Indexes ")] == [
        f"Indexes {n}" for n in (1, 3, 5, 7)
    ] * 2


def test_keyed_shapes_get_one_locked_key_each() -> None:
    shapes = [{"frame": 41, "points": MOVED}, {"frame": 1, "points": RECT}]
    edited = ssw.edit(EMPTY, "gmask1", outline(shapes=shapes))
    mask = read_mask(edited, "gmask1")
    assert [(s.index, s.frame, s.points) for s in mask.shapes] == [
        (0, 1, RECT_POINTS),
        (1, 41, MOVED_POINTS),
    ]
    assert mask.current == RECT_POINTS
    assert shape_channel(edited) == [(1, 0), (41, 1)]
    assert edited.count("ValueLock yes") == 2


def test_only_the_named_mask_changes() -> None:
    other = flame_mask("gmask2")
    edited = ssw.edit(mask_text(flame_mask(points=()), other), "gmask1", outline(RECT))
    assert other in edited


def test_the_tangents_are_written_in_the_order_of_the_file() -> None:
    curved = [{**RECT[0], "in": [180, 5], "out": [-90, 7.5]}, *RECT[1:]]
    mask = read_mask(ssw.edit(EMPTY, "gmask1", outline(curved)), "gmask1")
    assert mask.current[0] == (180, 5, -30, -10, -90, 7.5)


def test_what_read_shape_returns_can_be_written() -> None:
    rows = [{"x": p[2], "y": p[3], "in": list(p[:2]), "out": list(p[4:])} for p in SQUARE]
    assert read_mask(ssw.edit(EMPTY, "gmask1", outline(rows)), "gmask1").current == SQUARE


@pytest.mark.parametrize(
    ("points", "shapes", "said"),
    [
        (None, None, "exactly one"),
        (RECT, [{"frame": 1, "points": RECT}], "exactly one"),
        (RECT[:1], None, "at least 2"),
        ([*RECT[:3], [1, 2]], None, r"points\[3\]: a point is"),
        ([*RECT[:3], {"x": 1, "y": 2, "z": 3}], None, "a point is"),
        ([*RECT[:3], {"x": 1, "y": float("nan")}], None, "finite"),
        ([*RECT[:3], {"x": 1, "y": 10**400}], None, "finite"),
        ([*RECT[:3], {"x": 1, "y": 2, "in": [0, -1]}], None, "not negative"),
        ([*RECT[:3], {"x": 1, "y": 2, "out": 5}], None, r"\[angle, length\]"),
        (None, [], "at least one"),
        (None, [{"frame": 1}], r"shapes\[0\] must be"),
        (None, [{"frame": "1", "points": RECT}], "frame must be"),
        (None, [{"frame": 1, "points": RECT}, {"frame": 1, "points": RECT}], "frame 1 has two"),
        (None, [{"frame": 1, "points": RECT}, {"frame": 2, "points": RECT[:3]}], "same number"),
        ([{"x": i, "y": 0} for i in range(5001)], None, "at most 5000"),
    ],
)
def test_bad_arguments_are_named(points: Any, shapes: Any, said: str) -> None:
    found, problems = ssw.read_outline(points, shapes)
    assert found is None
    assert re.search(said, "; ".join(problems)), problems


KEYED_GRADIENT = DRAWN.replace(
    "ValueCount 0\n\t\tShapes 0",
    "ValueCount 0\n\t\tShapes 1\n\t\tShape 0\n\t\tFrame 5\n\t\tIndex 0\n\t\tValueCount 0",
)


def with_offsets(text: str) -> str:
    head, tail = text.split("Shapes 0\n\t\tInterpolationType 0\n", 1)
    return (
        head + "Shapes 0\n\t\tInterpolationType 0\n" + tail.replace("PointData 0", "PointData 2", 1)
    )


@pytest.mark.parametrize(
    ("text", "points", "overwrite", "said"),
    [
        (DRAWN, RECT, False, "overwrite=true"),
        (DRAWN, RECT[:3], True, "4 points and 3 were given"),
        (with_offsets(DRAWN), RECT, True, "offsets"),
        (
            EMPTY.replace("\t\tDegreeAngles", "\t\tLockSpline yes\n\t\tDegreeAngles"),
            RECT,
            True,
            "locked",
        ),
        (EMPTY.replace("\tNumber 5", "\tIsLocked yes"), RECT, False, "locked"),
        (
            EMPTY.replace("\t\tGradientC", "\t\tShapeAnimation no\n\t\tGradientC"),
            RECT,
            False,
            "turned off",
        ),
        (KEYED_GRADIENT, RECT, True, "gradient has keyed shapes"),
        (DRAWN.replace("InterpolationType 0", "InterpolationType 1", 1), RECT, True, "straight"),
        (DRAWN.replace("\tUncollapsed", "\tExpression x"), RECT, True, "expression drives"),
        (DRAWN.replace("\tUncollapsed", "\tLocked"), RECT, True, "locked in Flame"),
        (mask_text(flame_mask(), flame_mask()), RECT, True, "2 GMask nodes"),
        (EMPTY.replace("\t\tClosure 0\n", ""), RECT, False, "no Closure line"),
        (EMPTY.replace("Channel shape", "Channel other"), RECT, False, "no channel 'shape'"),
        (EMPTY.replace("Name gmask1", "Name gmask9"), RECT, False, "no GMask named"),
    ],
)
def test_a_mask_that_should_not_be_written_is_refused(
    text: str, points: Any, overwrite: bool, said: str
) -> None:
    with pytest.raises(SetupFormatError, match=said):
        ssw.edit(text, "gmask1", outline(points), overwrite)


def test_a_drawn_mask_is_replaced_when_asked_and_its_keys_go() -> None:
    drawn = mask_text(flame_mask(shapes={5: SQUARE, 9: SQUARE}, closure=1))
    edited = ssw.edit(drawn, "gmask1", outline(RECT), overwrite=True)
    assert read_mask(edited, "gmask1").shapes == () and shape_channel(edited) == []
    with pytest.raises(SetupFormatError, match="nothing to change"):
        ssw.edit(edited, "gmask1", outline(RECT), overwrite=True)


def test_the_same_points_on_an_open_spline_are_a_change() -> None:
    once = ssw.edit(EMPTY, "gmask1", outline(RECT)).replace("Closure 1", "Closure 0")
    assert "Closure 1" in ssw.edit(once, "gmask1", outline(RECT), overwrite=True)


KEYED = ssw.edit(
    EMPTY,
    "gmask1",
    outline(shapes=[{"frame": 108000, "points": RECT}, {"frame": 108010, "points": MOVED}]),
)


@pytest.mark.parametrize(
    ("old", "new", "key"),
    [
        ("PointData 20.500000000", "PointData 21", "frame 108000"),
        ("\tFrame 108010\n\t\t\t\tIndex", "\tFrame 108011\n\t\t\t\tIndex", "frame 108010"),
        ("Closure 1", "Closure 0", "Closure"),
        ("\t\t\t\tFrame 108010\n\t\t\t\tValue 1", "\t\t\t\tFrame 108010\n\t\t\t\tValue 0", "shape"),
    ],
)
def test_a_read_back_that_differs_is_named(old: str, new: str, key: str) -> None:
    head, tail = KEYED.split("Shapes 2", 1)
    assert old in tail
    after = head + "Shapes 2" + tail.replace(old, new, 1)
    assert key in ssw.judge(KEYED, after, "gmask1").mismatched


def test_the_current_shape_of_a_keyed_mask_is_the_one_of_the_current_frame() -> None:
    head, tail = KEYED.split("Shapes 2", 1)
    after = head.replace("PointData 20.5", "PointData 24.5") + "Shapes 2" + tail
    assert ssw.judge(KEYED, after, "gmask1").mismatched == {}


def test_an_angle_written_another_way_round_is_the_same() -> None:
    curved = [{**RECT[0], "in": [270, 5], "out": [180, 5]}, *RECT[1:]]
    edited = ssw.edit(EMPTY, "gmask1", outline(curved))
    after = edited.replace("PointData 270", "PointData -90").replace(
        "PointData 180", "PointData -180"
    )
    assert after != edited and ssw.judge(edited, after, "gmask1").mismatched == {}


def test_what_is_outside_the_points_is_kept_for_the_comparison() -> None:
    edited = ssw.edit(EMPTY, "gmask1", outline(RECT))
    moved = ssw.edit(EMPTY, "gmask1", outline(MOVED))
    assert ssw.outside_shape(edited, "gmask1") == ssw.outside_shape(moved, "gmask1")
    assert "DegreeAngles yes" in ssw.outside_shape(edited, "gmask1")


def test_shapes_hold_outside_their_keys() -> None:
    head, tail = EMPTY.split("Channel shape\n", 1)
    linear = (
        head + "Channel shape\n" + tail.replace("Extrapolation constant", "Extrapolation linear")
    )
    edited = ssw.edit(linear, "gmask1", outline(shapes=[{"frame": 1, "points": RECT}]))
    channel = setup_write.by_place(edited)["gmask1", "shape", 0]
    assert channel is not None and channel.extrapolation == "constant"


def test_angles_that_are_not_read_back_as_degrees_are_an_error() -> None:
    after = KEYED.replace("DegreeAngles yes", "DegreeAngles no")
    assert list(ssw.judge(KEYED, after, "gmask1").mismatched) == ["DegreeAngles"]


def test_the_keyed_shapes_of_a_mask_are_replaced_by_others() -> None:
    shapes = [{"frame": 3, "points": MOVED}]
    edited = ssw.edit(KEYED, "gmask1", outline(shapes=shapes), overwrite=True)
    assert [(s.frame, s.points) for s in read_mask(edited, "gmask1").shapes] == [(3, MOVED_POINTS)]
    assert shape_channel(edited) == [(3, 0)]


def test_shapes_that_repeat_outside_their_keys_are_refused() -> None:
    head, tail = EMPTY.split("Channel shape\n", 1)
    cycle = head + "Channel shape\n" + tail.replace("Extrapolation constant", "Extrapolation cycle")
    with pytest.raises(SetupFormatError, match="Extrapolation cycle"):
        ssw.edit(cycle, "gmask1", outline(shapes=[{"frame": 1, "points": RECT}]))


SOFT = [{"at": 0.5, "width": 40}, {"at": -1.5, "width": -10.25}]


def test_the_gradient_is_written_in_the_order_of_the_outline() -> None:
    edited = ssw.edit(EMPTY, "gmask1", outline(RECT, gradient=SOFT))
    got = read_mask(edited, "gmask1").gradient
    assert [(g.at, g.width) for g in got] == [(0.5, 40), (2.5, -10.25)]
    assert "\t\tGradientCount 2\n" in edited and "\t\tValueCount 4\n" in edited
    assert ssw.judge(edited, edited, "gmask1").mismatched == {}


@pytest.mark.parametrize(("asked", "kept"), [(None, 1), ([], 0), (SOFT, 2)])
def test_a_mask_keeps_its_gradient_unless_another_is_given(asked: Any, kept: int) -> None:
    drawn = mask_text(flame_mask(closure=1, gradient=[(1.5, 7)]))
    edited = ssw.edit(drawn, "gmask1", outline(RECT, gradient=asked), overwrite=True)
    assert len(read_mask(edited, "gmask1").gradient) == kept


def test_the_gradient_alone_is_a_change() -> None:
    once = ssw.edit(EMPTY, "gmask1", outline(RECT))
    twice = ssw.edit(once, "gmask1", outline(RECT, gradient=SOFT), overwrite=True)
    assert len(read_mask(twice, "gmask1").gradient) == 2
    assert ssw.outside_shape(once, "gmask1").replace("GradientCount 0", "GradientCount 2") == (
        ssw.outside_shape(twice, "gmask1")
    )


def test_a_gradient_that_is_not_read_back_is_an_error() -> None:
    edited = ssw.edit(EMPTY, "gmask1", outline(RECT, gradient=SOFT))
    after = edited.replace("Value 40", "Value 30")
    assert list(ssw.judge(edited, after, "gmask1").mismatched) == ["gradient"]
    assert ssw.outside_shape(edited, "gmask1") == ssw.outside_shape(after, "gmask1")


@pytest.mark.parametrize(
    ("gradient", "said"),
    [
        ({"at": 1, "width": 2}, "must be a list"),
        ([{"at": 1}], r"gradient\[0\] must be"),
        ([{"at": 1, "width": "5"}], r"gradient\[0\] must be"),
        ([{"at": 9, "width": 5}], "one of the 4 points"),
        ([{"at": 1, "width": 5}, {"at": -3, "width": 6}], "two points at 1"),
        ([{"at": 0, "width": 5}, {"at": -1e-20, "width": 6}], "two points at 0"),
        ([{"at": 0, "width": 5}, {"at": 3.999999, "width": 6}], "two points at 0"),
    ],
)
def test_a_bad_gradient_is_named(gradient: Any, said: str) -> None:
    found, problems = ssw.read_outline(RECT, None, gradient)
    assert found is None and re.search(said, "; ".join(problems)), problems


def test_a_gradient_is_written_beside_keyed_shapes() -> None:
    shapes = [{"frame": 1, "points": RECT}, {"frame": 41, "points": MOVED}]
    edited = ssw.edit(EMPTY, "gmask1", outline(shapes=shapes, gradient=SOFT))
    mask = read_mask(edited, "gmask1")
    assert ([s.frame for s in mask.shapes], len(mask.gradient)) == ([1, 41], 2)
    assert ssw.judge(edited, edited, "gmask1").mismatched == {}


def test_a_place_in_single_precision_is_the_same_place() -> None:
    assert ssw._same_place(300.3, 300.29998779296875) and not ssw._same_place(300.3, 300.31)


def camera_values(text: str) -> list[tuple[str, float]]:
    found = []
    for part in text.split("\nNode Camera\n")[1:]:
        values = re.findall(r"Channel (\S+)\n\s*Extrapolation \S+\n\s*Value (\S+)", part)
        found += [(name, float(value)) for name, value in values[:4]]
    return found


@pytest.mark.parametrize(
    ("size", "distance"),
    # what Flame itself saves for a frame of that height
    [((2400, 1350), 1854.547119141), ((1080, 1920), 2637.578125), ((5206, 2932), 4027.801757812)],
)
def test_the_cameras_follow_the_height_of_the_frame(size: tuple[int, int], distance: float) -> None:
    text = mask_text(
        camera(),
        camera("Object", distance=0),
        axis("a", [line_channel("position/z", 7)]),
        gmask("m"),
    )
    changed = ssw.with_frame(text, *size)
    ratio = size[1] / 1080
    ends = [("near", ratio), ("far", 10000 * ratio), ("fov", 40)]
    wanted = [("position/z", distance), *ends, ("position/z", 0), *ends]
    got = camera_values(changed)
    assert [name for name, _ in got] == [name for name, _ in wanted]
    assert [v for _, v in got] == pytest.approx([v for _, v in wanted], rel=1e-6)
    assert line_channel("position/z", 7) in changed and gmask("m") in changed


def test_a_frame_of_the_same_height_leaves_the_cameras() -> None:
    text = mask_text(camera(), gmask("m"))
    assert ssw.with_frame(text, 1440, 1080).split("\nNode ")[1:] == text.split("\nNode ")[1:]


NEAR = line_channel("near", 1)


@pytest.mark.parametrize(
    ("old", "new", "said"),
    [
        (NEAR, line_channel("near", 1, [(1, 1), (5, 2)]), "single constant near"),
        (NEAR, line_channel("nearby", 1), "single constant near"),
        (NEAR, NEAR + "\n" + NEAR, "single constant near"),
        ("Value 10000", "Uncollapsed", "single constant far"),
        ("Value 10000", "Value ten", "not a number"),
        ("Node Camera", "Node CameraStereo", "no camera"),
        ("FrameHeight 1080", "FrameHeight 0", "FrameHeight"),
    ],
)
def test_a_frame_is_not_changed_when_the_cameras_cannot_follow(
    old: str, new: str, said: str
) -> None:
    text = mask_text(camera(), gmask("m"))
    assert text.count(old) == 1
    with pytest.raises(SetupFormatError, match=said):
        ssw.with_frame(text.replace(old, new), 2400, 1350)
