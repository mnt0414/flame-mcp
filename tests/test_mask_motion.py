"""Tests `mask_motion`: keyed shapes split into one shape and a motion. No Flame."""

from __future__ import annotations

import math
from collections.abc import Sequence

import pytest

from flame_mcp import mask_motion as mm
from flame_mcp.setup_shapes import Point

BLOB: tuple[Point, ...] = (
    (180, 40, -60, 80, 0, 40),
    (90, 30, 100, 10, 270, 50),
    (30, 25, 20, -70, 200, 35),
    (270, 20, -90, -20, 90, 20),
)
"""Not symmetric, so a turn or a mirror cannot be taken for another."""
SQUARE: tuple[Point, ...] = tuple(
    (0, 0, x, y, 0, 0) for x, y in ((100, 100), (-100, 100), (-100, -100), (100, -100))
)


def moved(
    points: Sequence[Point],
    pivot: tuple[float, float],
    dx: float = 0,
    dy: float = 0,
    rotation: float = 0,
    scale: float = 1,
    scale_y: float | None = None,
) -> tuple[Point, ...]:
    cos, sin = math.cos(math.radians(rotation)), math.sin(math.radians(rotation))
    out = []
    for in_angle, in_length, x, y, out_angle, out_length in points:
        u, v = scale * (x - pivot[0]), (scale if scale_y is None else scale_y) * (y - pivot[1])
        out.append(
            (
                in_angle + rotation,
                in_length * scale,
                pivot[0] + dx + u * cos - v * sin,
                pivot[1] + dy + u * sin + v * cos,
                out_angle + rotation,
                out_length * scale,
            )
        )
    return tuple(out)


def values(motion: mm.Motion) -> tuple[float, ...]:
    return (motion.dx, motion.dy, motion.rotation, motion.scale)


PIVOT = (-7.5, 0.0)
"""The mean of the points of BLOB."""


@pytest.mark.parametrize(
    "change",
    [
        {"dx": 120, "dy": -45},
        {"rotation": 37},
        {"scale": 1.6},
        {"dx": -300, "dy": 12.5, "rotation": -118, "scale": 0.4},
    ],
)
def test_a_moved_shape_gives_the_motion_back(change: dict[str, float]) -> None:
    fit = mm.fit([(1, BLOB), (2, moved(BLOB, PIVOT, **change))])
    assert fit.pivot == PIVOT
    assert values(fit.motion[0]) == (0, 0, 0, 1)
    wanted = {"dx": 0.0, "dy": 0.0, "rotation": 0.0, "scale": 1.0, **change}
    assert values(fit.motion[1]) == pytest.approx(tuple(wanted.values()), abs=1e-6)
    assert [m.frame for m in fit.motion] == [1, 2]
    assert fit.max_error < 1e-6 and len(fit.errors) == 2


def test_the_base_shape_has_the_pivot_as_its_origin_and_keeps_its_tangents() -> None:
    fit = mm.fit([(1, BLOB)], pivot=(10.0, -20.0))
    assert fit.pivot == (10.0, -20.0)
    assert fit.base == tuple((a, b, x - 10, y + 20, c, d) for a, b, x, y, c, d in BLOB)


def test_the_motion_does_not_depend_on_the_pivot_for_turn_and_size() -> None:
    other = moved(BLOB, PIVOT, dx=5, rotation=90, scale=2)
    fit = mm.fit([(1, BLOB), (2, other)], pivot=(50, 60))
    assert (fit.motion[1].rotation, fit.motion[1].scale) == pytest.approx((90, 2))
    assert fit.max_error < 1e-6


def test_the_rotation_goes_on_past_half_a_turn() -> None:
    angles = [0, 100, 170, 190, 300, 370, 250]
    fit = mm.fit([(n, moved(BLOB, PIVOT, rotation=a)) for n, a in enumerate(angles)])
    assert [m.rotation for m in fit.motion] == pytest.approx(angles)


def test_the_frames_are_taken_in_order() -> None:
    fit = mm.fit([(9, moved(BLOB, PIVOT, dx=8)), (1, BLOB)])
    assert [(m.frame, round(m.dx, 6)) for m in fit.motion] == [(1, 0), (9, 8)]


def test_two_scales_are_not_one_motion() -> None:
    fit = mm.fit([(1, SQUARE), (2, moved(SQUARE, (0, 0), scale=1.2, scale_y=0.8))])
    assert fit.errors[0] < 1e-9 and fit.max_error == fit.errors[1] > 20


def test_a_long_handle_counts_as_much_as_it_moves_the_outline() -> None:
    long = ((0, 0, -100, 0, 90, 900), (90, 900, 100, 0, 0, 0), (0, 0, 0, -50, 0, 0))
    other = ((*long[0][:5], 940), *long[1:])
    fit = mm.fit([(1, long), (2, other)])
    assert 1.5 < fit.max_error < 0.45 * 40
    assert mm.fit([(1, long), (2, moved(long, (0, -50 / 3), rotation=200))]).max_error < 1e-6


def test_the_outline_is_closed_from_the_last_point_to_the_first() -> None:
    """Only the handles of the closing segment differ."""
    other = ((0, 60, -10, 0, 0, 0), (0, 0, 10, 0, 0, 0), (0, 0, 0, 10, 270, 60))
    base = ((0, 0, -10, 0, 0, 0), (0, 0, 10, 0, 0, 0), (0, 0, 0, 10, 0, 0))
    assert mm.fit([(1, base), (2, other)]).max_error > 5


def test_a_turn_between_keys_differs_from_the_straight_line_between_the_shapes() -> None:
    fit = mm.fit([(1, SQUARE), (11, moved(SQUARE, (0, 0), rotation=90))])
    assert fit.between is not None and fit.between.frame == 6
    wanted = 100 * math.sqrt(2) * (1 - math.cos(math.radians(45)))
    assert fit.between.max_difference == pytest.approx(wanted)


def test_a_straight_move_does_not_differ_between_keys() -> None:
    fit = mm.fit([(1, SQUARE), (11, moved(SQUARE, (0, 0), dx=50))])
    assert fit.between is not None and fit.between.max_difference < 1e-6


def test_keys_on_every_frame_have_nothing_between_them() -> None:
    assert mm.fit([(1, SQUARE), (2, SQUARE), (3, SQUARE)]).between is None
    assert mm.fit([(1, SQUARE)]).between is None


def test_keys_very_far_apart_are_sampled() -> None:
    fit = mm.fit([(0, SQUARE), (1e12, moved(SQUARE, (0, 0), rotation=90))])
    assert fit.between is not None and fit.between.frame == int(fit.between.frame)
    assert fit.between.max_difference == pytest.approx(41.42, abs=0.1)


@pytest.mark.parametrize("length", [0.0, 1e-9])
def test_a_first_shape_that_is_one_place_is_refused(length: float) -> None:
    dot = ((0, length, 5, 5, 0, 0), (0, 0, 5, 5, 0, 0))
    with pytest.raises(mm.DegenerateShape, match="one place"):
        mm.fit([(1, dot), (2, dot)])


def test_a_later_shape_that_is_one_place_has_no_size() -> None:
    dot = tuple((0, 0, 30, 40, 0, 0) for _ in SQUARE)
    turned = moved(SQUARE, (0, 0), rotation=45)
    fit = mm.fit([(1, SQUARE), (2, turned), (3, dot)])
    assert values(fit.motion[2]) == pytest.approx((30, 40, 45, 0))
    assert fit.max_error < 1e-6


def test_the_axis_values_of_a_motion_start_at_the_pivot() -> None:
    motion = [mm.Motion(1), mm.Motion(5, dx=10, dy=-4, rotation=-200, scale=0.5)]
    assert mm.axis_values(motion, (100, 50)) == {
        "position/x": ((1, 100), (5, 110)),
        "position/y": ((1, 50), (5, 46)),
        "rotation/z": ((1, 0), (5, -200)),
        "scaling/x": ((1, 100), (5, 50)),
        "scaling/y": ((1, 100), (5, 50)),
    }
