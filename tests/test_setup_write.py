"""Tests `setup_write`: the channels of one inner node rewritten in the text of a setup."""

from __future__ import annotations

from typing import Any

import pytest

from flame_mcp import setup_write as sw
from flame_mcp.setup_channels import Channel, SetupFormatError
from setup_text_helpers import SQUARE, axis, gmask, line_channel, mask_text

KEYED = line_channel("position/x", 3, [(1, 0), (2, 1.5), (3, 4)])
TEXT = mask_text(
    axis("axis1", [KEYED, line_channel("scaling/x", 100)], tracking=6),
    axis("axis2", [line_channel("position/x", 7)]),
    gmask("gmask1", shapes={5: SQUARE, 9: SQUARE}),
)


def near(*pair: float) -> Any:
    return pytest.approx(pair, abs=1e-6)


def changed(asked: dict[str, Any], text: str = TEXT, inner: str = "axis1") -> str:
    changes, problems = sw.read_changes(asked)
    assert problems == []
    return sw.edit(text, inner, changes)


def channel(text: str, name: str, inner: str = "axis1") -> Channel:
    found = sw.by_place(text)[inner, name, 0]
    assert found is not None
    return found


def test_a_constant_replaces_the_keys_and_nothing_else_changes() -> None:
    out = changed({"position/x": {"value": 12.5}})
    assert (channel(out, "position/x").value, channel(out, "position/x").keys) == (12.5, ())
    constant = line_channel("position/x", 12.5).replace("12.5", "12.500000000")
    assert out.replace(constant, KEYED) == TEXT


def test_keys_are_sorted_and_joined_by_straight_lines() -> None:
    out = changed({"scaling/x": {"keys": [[10, 130], [1, 100], [4, 106]]}})
    got = channel(out, "scaling/x")
    assert [(k.frame, k.value) for k in got.keys] == [(1, 100), (4, 106), (10, 130)]
    middle = got.keys[1]
    assert middle.left == near(-1, -2)
    assert middle.right == near(2, 8)
    assert got.keys[0].left == near(-1, 0)
    assert got.keys[2].right == near(2, 0)
    assert {(k.curve, k.order) for k in got.keys} == {("hermite", "linear")}
    assert channel(out, "position/x") == channel(TEXT, "position/x")


def test_the_keys_can_say_what_is_outside_them() -> None:
    keys = [[1, 0], [10, 9]]
    text = changed({"position/x": {"keys": keys, "extrapolation": "linear"}})
    assert channel(text, "position/x").extrapolation == "linear"
    bare = TEXT.replace("\t\t\tExtrapolation constant\n", "")
    text = changed({"position/x": {"keys": keys, "extrapolation": "linear"}}, bare)
    assert channel(text, "position/x").extrapolation == "linear"
    as_it_is = changed({"position/x": {"keys": keys}})
    assert channel(as_it_is, "position/x").extrapolation == "constant"
    assert "outside its keys" in verdict(text, as_it_is, "position/x").mismatched["position/x"]


def test_scale_and_offset_keep_the_frames_and_the_curve() -> None:
    out = changed({"position/x": {"scale": 2, "offset": 10}, "scaling/x": {"offset": -1}})
    got = channel(out, "position/x")
    assert [(k.frame, k.value) for k in got.keys] == [(1, 10), (2, 13), (3, 18)]
    assert got.keys[0].right == near(0.25, 2)
    assert got.keys[0].tangent == "smooth"
    assert got.value == 16 and channel(out, "scaling/x").value == 99


def test_only_the_named_inner_node_is_written() -> None:
    out = changed({"position/x": {"value": 1}}, inner="axis2")
    assert channel(out, "position/x", "axis2").value == 1
    assert channel(out, "position/x") == channel(TEXT, "position/x")


@pytest.mark.parametrize(
    ("asked", "said"),
    [
        (None, "object of 1 to"),
        ({}, "object of 1 to"),
        ({"a": 1}, "a change is an object"),
        ({"a": {}}, "exactly one of"),
        ({"a": {"value": 1, "keys": [[1, 1]]}}, "exactly one of"),
        ({"a": {"points": [[0, 0]]}}, "two points"),
        ({"a": {"points": [[0, 0], [1.1, 1]]}}, "from 0 to 1"),
        ({"a": {"points": [[0, 0], [0.001, 1]]}}, "less than 1/255"),
        ({"a": {"points": [1]}}, "[x, y] pair"),
        ({"a": {"value": float("nan")}}, "finite number"),
        ({"a": {"keys": []}}, "at least one"),
        ({"a": {"keys": [[1, 2, 3]]}}, "[frame, value] pair"),
        ({"a": {"keys": [[1, 2], [1, 3]]}}, "frame 1 has two keys"),
        ({"a": {"keys": [[1, 2]], "extrapolation": "cycle"}}, "extrapolation is one of"),
        ({"a": {"scale": "2"}}, "scale and offset"),
        ({"a": {"keys": [[i, 0] for i in range(5001)]}}, "at most 5000"),
        ({"shape": {"value": 0}}, "belong to the shapes"),
        ({"track_shape": {"value": 0}}, "belong to the shapes"),
    ],
)
def test_a_change_that_makes_no_sense_is_named(asked: Any, said: str) -> None:
    _changes, problems = sw.read_changes(asked)
    assert len(problems) == 1 and said in problems[0]


@pytest.mark.parametrize("asked", [{"value": True}, {"points": [[0, 0], [1, 1]]}])
def test_an_inner_channel_takes_no_switch_and_no_curve(asked: dict[str, Any]) -> None:
    with pytest.raises(SetupFormatError, match="a number, keys or a scale"):
        changed({"scaling/x": asked})


@pytest.mark.parametrize(
    ("extra", "said"), [('Expression "Camera1.fov"', "an expression"), ("Locked", "locked")]
)
def test_a_channel_flame_holds_is_refused(extra: str, said: str) -> None:
    text = mask_text(axis("axis1", [line_channel("fov", 1, extra=extra)]))
    with pytest.raises(SetupFormatError, match=said):
        changed({"fov": {"value": 2}}, text)


def test_every_channel_that_is_missing_or_there_twice_is_named() -> None:
    text = mask_text(axis("axis1", [line_channel("a"), line_channel("a")]))
    with pytest.raises(SetupFormatError, match=r"2 channels are named 'a'; .*no channel 'b'"):
        changed({"a": {"value": 2}, "b": {"value": 2}}, text)
    with pytest.raises(SetupFormatError, match="2 inner nodes"):
        changed({"a": {"value": 2}}, mask_text(axis("axis1", []), axis("axis1", [])))


def verdict(edited: str, back: str, *names: str) -> sw.Verdict:
    return sw.judge(sw.by_place(edited), sw.by_place(back), "axis1", names)


def test_the_judgement_tells_a_wrong_value_from_another_form() -> None:
    edited = changed({"position/x": {"keys": [[1, 0], [2, 1.5], [3, 4]]}})
    assert verdict(edited, edited, "position/x") == sw.Verdict({}, [], [])
    assert verdict(edited, TEXT, "position/x").normalized == ["position/x"]
    wrong = edited.replace("Value 1.500000000", "Value 1.6")
    assert (
        "asked for 1.5 at frame 2" in verdict(edited, wrong, "position/x").mismatched["position/x"]
    )
    fewer = changed({"position/x": {"keys": [[1, 0]]}})
    assert "1 keys, asked for 3" in verdict(edited, fewer, "position/x").mismatched["position/x"]


def test_the_judgement_names_other_channels_and_a_channel_that_went() -> None:
    other = changed({"scaling/x": {"value": 5}})
    assert verdict(TEXT, other, "position/x").others == ["axis1: scaling/x"]
    gone = TEXT.replace(KEYED + "\n", "")
    assert verdict(TEXT, gone, "position/x").mismatched == {
        "position/x": "it could not be read back"
    }
    assert verdict(TEXT, gone, "scaling/x").others == ["axis1: position/x"]


def test_the_rounding_of_flame_is_not_a_difference() -> None:
    edited = changed({"position/x": {"value": 1483.6376953}})
    back = edited.replace("1483.637695300", "1483.637695312")
    assert verdict(edited, back, "position/x") == sw.Verdict({}, [], [])


def test_what_is_outside_the_channels_is_kept_apart() -> None:
    assert sw.outside_channels(TEXT) == sw.outside_channels(changed({"scaling/x": {"value": 5}}))
    assert "PointData" in sw.outside_channels(TEXT)
    assert "Extrapolation" not in sw.outside_channels(TEXT)


def test_a_single_key_has_flat_handles() -> None:
    [key] = channel(changed({"scaling/x": {"keys": [[5, 90]]}}), "scaling/x").keys
    assert (key.left, key.right) == (near(-0.25, 0), near(0.25, 0))


def test_late_frames_one_apart_are_not_the_same_frame() -> None:
    old = changed({"position/x": {"keys": [[108000, 1], [108010, 2]]}})
    new = changed({"position/x": {"keys": [[108001, 1], [108011, 2]]}})
    assert not sw.is_same(sw.by_place(old), sw.by_place(new), "axis1", ["position/x"])
    assert "at frame 108000" in verdict(new, old, "position/x").mismatched["position/x"]


@pytest.mark.parametrize("value", [10**400, 1e39, float("inf")])
def test_a_number_flame_cannot_hold_is_refused(value: float) -> None:
    _changes, problems = sw.read_changes({"a": {"value": value}})
    assert len(problems) == 1
    with pytest.raises(SetupFormatError, match="too large"):
        changed({"scaling/x": {"scale": 3e38}})


def test_a_value_that_is_not_a_number_is_refused() -> None:
    text = TEXT.replace("Value 100", "Value abc")
    with pytest.raises(SetupFormatError, match="not a number"):
        changed({"scaling/x": {"scale": 2}}, text)
    assert sw.by_place(text)["axis1", "scaling/x", 0] is None


def test_the_handles_flame_rewrites_on_a_straight_line_are_not_a_difference() -> None:
    edited = changed({"scaling/x": {"keys": [[1, 0], [2, 9]]}})
    back = edited.replace("RHandle_dY 3.000000000", "RHandle_dY 0")
    assert back != edited
    assert verdict(edited, back, "scaling/x") == sw.Verdict({}, [], [])


def test_a_channel_that_is_not_there_brings_the_nearest_of_the_same_node() -> None:
    text = TEXT.replace("Channel scaling/x", "Channel scaling/y", 1)
    with pytest.raises(SetupFormatError, match="did you mean 'position/x'"):
        changed({"position x": {"value": 1}}, text, "axis2")
    with pytest.raises(SetupFormatError) as caught:
        changed({"scaling": {"value": 1}}, text, "axis2")
    assert "did you mean" not in str(caught.value)


def test_a_channel_that_repeats_brings_no_other_name() -> None:
    text = mask_text(axis("axis1", [line_channel("fov", 1)] * 2 + [line_channel("fov/x", 1)]))
    with pytest.raises(SetupFormatError, match=r"^2 channels are named 'fov'$"):
        changed({"fov": {"value": 2}}, text)


def test_an_inner_channel_that_cannot_be_written_is_not_offered() -> None:
    folder = line_channel("position").replace("\t\t\tValue 0\n", "")
    driven = line_channel("scaling/y", 1, extra='Expression "a"')
    text = mask_text(axis("axis1", [folder, line_channel("position/x", 1), driven]))
    with pytest.raises(SetupFormatError, match=r"\(did you mean 'position/x'\?\)$"):
        changed({"positon": {"value": 1}}, text)
    with pytest.raises(SetupFormatError, match=r"no channel 'scaling'$"):
        changed({"scaling": {"value": 1}}, text)
    with pytest.raises(SetupFormatError, match=r"no value; give one of them: 'position/x'$"):
        changed({"position": {"value": 1}}, text)
