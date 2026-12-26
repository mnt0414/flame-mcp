"""Tests `setup_shapes`: the points of a GMask in a saved `.mask` or `.action` setup."""

from __future__ import annotations

import pytest

from flame_mcp import setup_shapes
from flame_mcp.setup_shapes import ShapeError
from setup_text_helpers import SQUARE, axis, gmask, line_channel, mask_text

MOVED = tuple((a, b, x + 5, y, c, d) for a, b, x, y, c, d in SQUARE)


def test_the_current_shape_is_read_point_by_point() -> None:
    mask = setup_shapes.read_mask(mask_text(gmask("gmask1")), "gmask1")
    assert (mask.frame_width, mask.frame_height) == (1920, 1080)
    assert mask.current == SQUARE
    assert mask.shapes == ()


def test_the_keyed_shapes_are_read_with_their_frames() -> None:
    text = mask_text(gmask("gmask1", shapes={5: SQUARE, 20: MOVED}))
    mask = setup_shapes.read_mask(text, "gmask1")
    assert [(s.index, s.frame, s.points) for s in mask.shapes] == [(0, 5, SQUARE), (1, 20, MOVED)]


def test_only_the_named_mask_is_read() -> None:
    text = mask_text(gmask("gmask1"), gmask("gmask2", MOVED))
    assert setup_shapes.read_mask(text, "gmask2").current == MOVED


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (mask_text(axis("axis1", [line_channel("position/x")])), "no GMask named"),
        (mask_text(gmask("gmask1"), gmask("gmask1")), "2 GMask nodes named"),
        (mask_text(gmask("gmask1")).replace("PointData 180\n", "", 1), "PointData"),
        (mask_text(gmask("gmask1")).replace("VertexTupleSize 6", "VertexTupleSize 4"), "6 numbers"),
        (mask_text(gmask("gmask1")).replace("Indexes 101\n", "", 1), "Indexes"),
        (mask_text(gmask("gmask1")).replace("PointData 180", "PointData inf", 1), "finite"),
        (mask_text(gmask("gmask1", shapes={5: SQUARE})).replace("Shapes 1", "Shapes 2"), "Shape"),
        (
            mask_text(gmask("gmask1", shapes={5: SQUARE, 6: MOVED})).replace(
                "Shapes 2", "Shapes 1"
            ),
            "InterpolationType",
        ),
    ],
)
def test_a_mask_that_does_not_add_up_is_an_error(text: str, reason: str) -> None:
    with pytest.raises(ShapeError, match=reason):
        setup_shapes.read_mask(text, "gmask1")


def test_a_gradient_that_does_not_add_up_is_an_error() -> None:
    text = mask_text(gmask("gmask1", gradient=[(1.5, 7)]))
    assert setup_shapes.read_mask(text, "gmask1").gradient == (setup_shapes.GradientPoint(1.5, 7),)
    for old, new in (("GradientCount 1", "GradientCount 2"), ("ValueCount 2", "ValueCount 3")):
        with pytest.raises(setup_shapes.ShapeError, match="the gradient has"):
            setup_shapes.read_mask(text.replace(old, new), "gmask1")


def test_the_frames_of_a_keyed_gradient_are_read() -> None:
    keyed = "ValueCount 0\n\t\tShapes 1\n\t\tShape 0\n\t\tFrame 5\n\t\tIndex 0\n\t\tValueCount 0"
    text = mask_text(gmask("gmask1")).replace("ValueCount 0\n\t\tShapes 0", keyed)
    assert setup_shapes.read_mask(text, "gmask1").gradient_frames == (5,)
