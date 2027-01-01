"""Tests the edit of the XML form of a setup: only the channels asked for change, and what cannot be
written is named with the reason."""

from __future__ import annotations

from typing import Any

import pytest

from flame_mcp import setup_write as sw
from flame_mcp import setup_write_xml as swx
from flame_mcp.setup_channels import Channel, SetupFormatError
from setup_place_texts import (
    AMOUNT,
    BLUR,
    GRADE,
    INVERT,
    MENU,
    OFX,
    PARALLAX,
    RED,
    SPREAD,
    SUPPRESS,
    shader,
)
from setup_text_helpers import CORRECT_XML

TEXT = CORRECT_XML.replace("master/gain", "highlights/gain", 1)


def changed(asked: dict[str, Any], text: str = TEXT) -> str:
    changes, problems = sw.read_changes(asked)
    assert problems == []
    return swx.edit(text, changes)


def channel(text: str, name: str) -> Channel:
    found = sw.by_place(text)[None, name, 0]
    assert found is not None
    return found


def test_a_value_is_replaced_and_nothing_else() -> None:
    assert changed({"highlights/gain": {"value": 90}}) == TEXT.replace("105.5", "90")


def test_a_value_flame_left_out_is_put_after_the_extrapolation() -> None:
    old = '"master/gamma"><Extrap>constant</Extrap>'
    assert changed({"master/gamma": {"value": 2}}) == TEXT.replace(old, old + "<Value>2</Value>")


def test_an_empty_channel_with_an_escaped_name_is_filled() -> None:
    text = changed({"a & b": {"value": 0.5}})
    assert channel(text, "a & b").value == 0.5 and '"a &amp; b">' in text


def test_a_constant_removes_the_keys() -> None:
    now = channel(changed({"luminance": {"value": 4}}), "luminance")
    assert (now.value, len(now.keys), now.extrapolation) == (4, 0, "linear")


def test_keys_are_written_as_straight_lines() -> None:
    text = changed({"highlights/gain": {"keys": [[10, 5], [1, 2]]}})
    now = channel(text, "highlights/gain")
    assert [(k.frame, k.value, k.order) for k in now.keys] == [(1, 2, "linear"), (10, 5, "linear")]
    assert now.keys[0].right == pytest.approx((3, 1)) and now.value == 2
    assert swx.outside(text, []) == swx.outside(TEXT, [])


def test_the_keys_can_say_what_is_outside_them() -> None:
    asked = {"keys": [[1, 2], [2, 3]], "extrapolation": "linear"}
    for name in ("highlights/gain", "a & b"):
        assert channel(changed({name: asked}), name).extrapolation == "linear"


def test_a_scale_works_on_every_key_and_its_handles() -> None:
    now = channel(changed({"luminance": {"scale": 10, "offset": 1}}), "luminance")
    assert [k.value for k in now.keys] == [1, 11]
    assert now.keys[0].right == pytest.approx((0.3, 3))


def test_a_constant_is_scaled() -> None:
    now = channel(changed({"highlights/gain": {"scale": 2, "offset": -1}}), "highlights/gain")
    assert now.value == 210


def test_an_empty_value_is_replaced() -> None:
    text = TEXT.replace("<Value>105.5</Value>", "<Value/>")
    assert changed({"highlights/gain": {"value": 90}}, text) == TEXT.replace("105.5", "90")


@pytest.mark.parametrize(
    ("asked", "old", "new", "said"),
    [
        ({"nope": {"value": 1}}, "", "", "no channel 'nope'"),
        ({"master/gain": {"value": 1}}, "highlights", "master",
         "2 channels are named.*State/Master/Channel:master/gain.*State/Other"),
        ({"master": {"value": 1}}, "a &amp; b", "master", "a folder"),
        ({"master/gamma": {"scale": 2}}, "", "", "no number to scale"),
        ({"luminance": {"value": 1}}, "<CurveMode>", "<DeleteLock>True</DeleteLock><CurveMode>",
         "a colour curve"),
        ({"highlights/gain": {"value": 1}}, "<Value>105.5",
         "<Expression>x</Expression><Value>105.5",
         "an expression drives it"),
        ({"highlights/gain": {"value": 1}}, "<Value>105.5", "<Value>3</Value><Value>105.5",
         "more than one value"),
    ],
)  # fmt: skip
def test_what_cannot_be_written_is_named(asked: Any, old: str, new: str, said: str) -> None:
    text = TEXT.replace(old, new) if old else TEXT
    with pytest.raises(SetupFormatError, match=said):
        changed(asked, text)


def test_a_comment_that_looks_like_a_channel_is_left_alone() -> None:
    text = TEXT.replace("<Other>", '<Other><!--<Channel Name="x"/>-->')
    assert changed({"highlights/gain": {"value": 90}}, text) == text.replace("105.5", "90")


@pytest.mark.parametrize(
    ("text", "asked", "old", "new"),
    [
        (SPREAD, {PARALLAX: {"value": 9}}, "<Value>3<", "<Value>9<"),
        (SPREAD, {"State/InvMatte": {"value": True}}, "Matte>False", "Matte>True"),
        (SPREAD, {"State/Mode": {"value": 3}}, "<Mode>1<", "<Mode>3<"),
        (shader(), {AMOUNT: {"value": 2}}, "<Value>0.5<", "<Value>2<"),
        (shader(), {INVERT: {"value": 1}}, "<value>0<", "<value>1<"),
        (shader(), {INVERT: {"value": True}}, "<value>0<", "<value>1<"),
        (OFX, {BLUR: {"value": 0.25}}, "<Value>0.5<", "<Value>0.250000000<"),
        (OFX, {MENU: {"value": 2}}, "<value>0<", "<value>2<"),
        (GRADE, {SUPPRESS: {"value": True}}, "Suppress>0<", "Suppress>1<"),
    ],
)
def test_a_place_picks_one_element(text: str, asked: Any, old: str, new: str) -> None:
    assert text.count(old) == 1
    assert changed(asked, text) == text.replace(old, new)


def test_a_curve_is_written_from_its_points() -> None:
    text = changed({"red": {"points": [[1, 1], [0, 0], [0.4, 0.6]]}}, GRADE)
    now = swx.by_place(text, [])[None, RED, 0]
    assert now is not None and now.is_curve
    assert [(k.frame, k.value) for k in now.keys] == [(0, 0), (0.4, 0.6), (1, 1)]
    middle, last = now.keys[1], now.keys[2]
    assert middle.left == pytest.approx((-0.4 / 3, -0.4 / 3))
    assert middle.right == pytest.approx((0.2, 0.2))
    assert last.right == pytest.approx((0.2, 0.4 / 3))
    assert {(k.curve, k.order, k.tangent) for k in now.keys} == {("bezier", "cubic", "smooth")}
    assert text.count("<DeleteLock>") == 2 and "<Colour><R>1</R></Colour>" in text
    assert now.value == 1


@pytest.mark.parametrize(
    ("text", "asked", "said"),
    [
        (GRADE, {"red": {"value": 1}}, "points"),
        (GRADE, {"master/gain": {"points": [[0, 0], [1, 1]]}}, "not a colour curve"),
        (GRADE, {"master/gain": {"value": True}}, "a number, not true"),
        (GRADE, {"master/gamma": {"value": 11}}, "at most 10"),
        (GRADE, {"master/gamma": {"keys": [[1, 1], [2, 11]]}}, "at most 10"),
        (GRADE, {"master/gamma": {"scale": 20}}, "at most 10"),
        (GRADE, {"master": {"value": 1}}, "a folder"),
        (
            GRADE,
            {"master/gain": {"value": 1}, "State/Nope/Channel:x": {"value": 1}},
            "no channel or setting",
        ),
        (GRADE, {SUPPRESS: {"keys": [[1, 1]]}}, "one value"),
        (GRADE, {SUPPRESS: {"value": 2}}, "at most 1"),
        (
            GRADE.replace("<Value>100<", "<Value><![CDATA[100]]><"),
            {"master/gain": {"value": 1}},
            "not laid out",
        ),
        (
            SPREAD.replace("ParallaxAmount>", "RedShapeChnl>"),
            {"State/Parallax/RedShapeChnl/Channel:Amount": {"value": 1}},
            "number the shapes",
        ),
        (SPREAD, {"State/InvMatte": {"value": 2}}, "true or false"),
        (SPREAD, {"State/Mode": {"value": 4}}, "at most 3"),
        (SPREAD, {"State/Mode": {"value": -1}}, "at least 0"),
        (SPREAD, {"State/Mode": {"value": 1.5}}, "whole number"),
        (SPREAD, {"State/Shape/Size": {"value": 4}}, "layout"),
        (SPREAD, {"State/TopChannel/Channel:{node}": {"value": 4}}, "a folder"),
        (shader(), {AMOUNT: {"value": 3}}, "at most 2.5"),
        (shader(), {"scene/n1/A2Beauty/FilterAmount": {"value": 1}, AMOUNT: {"value": 2}}, "same"),
    ],
)
def test_what_a_place_does_not_take_is_refused(text: str, asked: Any, said: str) -> None:
    with pytest.raises(SetupFormatError, match=said):
        changed(asked, text)


def test_places_are_found_whatever_the_node_is_called_now() -> None:
    before, after = (swx.by_place(shader(name), [INVERT]) for name in ("n1", "other"))
    assert list(before) == list(after) and before[None, INVERT, 0] == after[None, INVERT, 0]
    assert not sw.is_same(before, {}, None, [AMOUNT]) and sw.is_same(before, after, None, [AMOUNT])
    assert swx.outside(shader("n1"), []) == swx.outside(shader("other"), [])


def test_what_is_outside_leaves_out_only_what_was_asked() -> None:
    moved = SPREAD.replace("<Mode>1", "<Mode>2").replace("<Value>2", "<Value>5")
    assert swx.outside(SPREAD, ["State/Mode"]) == swx.outside(moved, ["State/Mode"])
    assert swx.outside(SPREAD, []) != swx.outside(moved, [])


@pytest.mark.parametrize(
    ("name", "asked", "saved", "taken"),
    [
        ("master/offset", 0.05, 0.0509803928, True),
        ("master/offset", -0.034, -0.0352941193, True),
        ("master/offset", 0.05, 0.06, False),
        ("master/offset", 0.05, 0.0495, False),
        ("master/gain", 0.05, 0.0509803928, False),
    ],
)
def test_a_number_flame_keeps_in_eight_bits_counts_as_written(
    name: str, asked: float, saved: float, taken: bool
) -> None:
    wanted = swx.by_place(changed({name: {"value": asked}}, GRADE), [])
    got = swx.by_place(changed({name: {"value": saved}}, GRADE), [])
    place = (None, f"State/ColourCorrection/CorrectionLayers/Channel:{name}", 0)
    one, two = wanted[place], got[place]
    assert one is not None and two is not None
    assert (swx.settled(place[1], one, two).value == two.value) is taken


@pytest.mark.parametrize(
    ("asked", "said"),
    [
        ({"gain": {"value": 1}}, r"no channel 'gain' \(did you mean 'master/gain'\?\)"),
        ({"Master Gian": {"value": 1}}, r"did you mean 'master/gain' or "),
        ({"master": {"value": 1}},
         "a folder of other channels; give one of them: 'master/gamma', 'master/offset', "
         "'master/gain'$"),
        ({"master/gain": {"points": [[0, 0], [1, 1]]}}, "not a colour curve; the curves are 'red'"),
        ({"nope": {"points": [[0, 0], [1, 1]]}}, "no channel 'nope'; the curves are 'red'"),
        ({"RedSupress": {"value": True}}, f"did you mean '{SUPPRESS}'"),
        ({RED.replace("red", "rad"): {"points": [[0, 0], [1, 1]]}}, r"\(did you mean 'red'\?\)"),
        ({"zzz": {"value": 1}}, "no channel 'zzz'$"),
    ],
)  # fmt: skip
def test_a_refusal_says_what_to_give_instead(asked: Any, said: str) -> None:
    with pytest.raises(SetupFormatError, match=said):
        changed(asked, GRADE)


def test_a_name_that_repeats_is_offered_by_its_place() -> None:
    with pytest.raises(SetupFormatError) as caught:
        changed({"Amuont": {"value": 1}}, SPREAD)
    assert PARALLAX in str(caught.value)


def test_a_channel_that_cannot_be_written_is_not_offered() -> None:
    text = TEXT.replace("<Value>105.5", "<Expression>x</Expression><Value>105.5")
    with pytest.raises(SetupFormatError) as caught:
        changed({"gain": {"value": 1}}, text)
    assert "highlights/gain" not in str(caught.value)


def test_resolve_offers_names_too() -> None:
    with pytest.raises(SetupFormatError, match="did you mean 'master/gain'"):
        swx.resolve(GRADE, {"gain": sw.Constant(1)})


@pytest.mark.parametrize(
    ("asked", "offered"),
    [
        ({"value": 1}, True),
        ({"value": True}, True),
        ({"scale": 2}, False),
        ({"keys": [[1, 1]]}, False),
    ],
)
def test_a_setting_is_offered_only_for_what_it_takes(asked: Any, offered: bool) -> None:
    with pytest.raises(SetupFormatError) as caught:
        changed({"Mod": asked}, SPREAD)
    assert ("State/Mode" in str(caught.value)) is offered


def test_a_channel_is_not_offered_for_a_switch_or_a_title() -> None:
    for asked in (sw.Switch(True), sw.Option("Screen")):
        with pytest.raises(SetupFormatError) as caught:
            swx.resolve(GRADE, {"gain": asked})
        assert "master/gain" not in str(caught.value)


def test_only_the_first_refusals_bring_names() -> None:
    with pytest.raises(SetupFormatError) as caught:
        changed({f"gain {i}": {"value": 1} for i in range(20)}, GRADE)
    said = str(caught.value)
    assert (said.count("did you mean"), said.count("no channel")) == (5, 20)
