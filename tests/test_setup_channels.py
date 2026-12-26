"""Tests `setup_channels`: the named channels of a saved setup, in the line form and in XML."""

from __future__ import annotations

import pytest

from flame_mcp import setup_channels
from flame_mcp.setup_channels import Channel, SetupFormatError, SetupText
from setup_text_helpers import CORRECT_XML, axis, gmask, line_channel, mask_text


def named(parsed: SetupText, name: str, inner: str | None = None) -> Channel:
    found = [c for c in parsed.channels if c.name == name and c.inner == inner]
    assert len(found) == 1, [(c.inner, c.name) for c in parsed.channels]
    return found[0]


def test_a_line_setup_gives_constants_and_keys_by_inner_node() -> None:
    text = mask_text(
        axis(
            "axis1",
            [line_channel("position/x", 3, [(1, 0), (2, 1.5)]), line_channel("scaling/x", 120)],
            tracking=6,
        ),
        gmask("gmask1"),
    )
    parsed = setup_channels.parse(text)
    assert parsed is not None and parsed.unparsed == ()
    assert [(n.name, n.type, n.tracking_mode) for n in parsed.nodes] == [
        ("axis1", "Axis", 6),
        ("gmask1", "GMask", 0),
    ]
    scale = named(parsed, "scaling/x", "axis1")
    assert (scale.value, scale.extrapolation, scale.keys) == (120, "constant", ())
    position = named(parsed, "position/x", "axis1")
    assert [(k.frame, k.value) for k in position.keys] == [(1, 0), (2, 1.5)]
    first = position.keys[0]
    assert (first.curve, first.order, first.tangent) == ("bezier", "cubic", "smooth")
    assert (first.left, first.right) == ((-0.25, -1), (0.25, 1))


def test_a_channel_after_the_last_node_belongs_to_no_inner_node() -> None:
    parsed = setup_channels.parse(mask_text(axis("axis1", [line_channel("position/x")])))
    assert parsed is not None
    assert named(parsed, "output/gain").value == 2


def test_a_folder_channel_without_a_value_is_not_listed() -> None:
    parsed = setup_channels.parse(mask_text())
    assert parsed is not None
    assert [c.name for c in parsed.channels] == ["output/gain"]


def test_an_inner_node_and_a_channel_may_have_spaces_in_their_names() -> None:
    parsed = setup_channels.parse(mask_text(axis("Layer 1", [line_channel("blend type", 4)])))
    assert parsed is not None
    assert named(parsed, "blend type", "Layer 1").value == 4


def test_an_expression_is_kept_as_text() -> None:
    text = mask_text(axis("axis1", [line_channel("position/x", 1, extra="Expression a + b")]))
    parsed = setup_channels.parse(text)
    assert parsed is not None
    assert named(parsed, "position/x", "axis1").expression == "a + b"


@pytest.mark.parametrize(
    ("old", "new", "reason"),
    [
        ("Size 2", "Size 3", "says 3 keys and has 2"),
        ("\t\t\t\tFrame 2\n", "", "no Frame or Value"),
        ("Value 1.5", "Value nan", "not a finite number"),
    ],
)
def test_a_channel_that_does_not_add_up_is_named_and_not_read_as_empty(
    old: str, new: str, reason: str
) -> None:
    text = mask_text(axis("axis1", [line_channel("position/x", 3, [(1, 0), (2, 1.5)])]))
    parsed = setup_channels.parse(text.replace(old, new, 1))
    assert parsed is not None
    assert [(u.inner, u.name) for u in parsed.unparsed] == [("axis1", "position/x")]
    assert reason in parsed.unparsed[0].reason
    assert "position/x" not in [c.name for c in parsed.channels]


@pytest.mark.parametrize("stop", ["\t\t\tValue 3", "\t\tChannel scaling/x", "\t\tTrackable"])
def test_a_line_setup_that_stops_inside_a_node_is_refused(stop: str) -> None:
    text = mask_text(axis("axis1", [line_channel("position/x", 3), line_channel("scaling/x")]))
    with pytest.raises(SetupFormatError, match="ends inside"):
        setup_channels.parse(text[: text.index(stop)])


def test_a_channel_without_its_end_does_not_take_the_next_one() -> None:
    text = mask_text(axis("axis1", [line_channel("position/x", 3), line_channel("scaling/x", 4)]))
    parsed = setup_channels.parse(
        text.replace("\t\t\tEnd\n\t\tChannel scaling", "\t\tChannel scaling")
    )
    assert parsed is not None
    assert [(u.name, u.reason) for u in parsed.unparsed] == [("position/x", "it has no End")]
    assert named(parsed, "scaling/x", "axis1").value == 4


def test_an_xml_setup_gives_the_same_shape_with_the_section_and_an_absent_value() -> None:
    parsed = setup_channels.parse(CORRECT_XML)
    assert parsed is not None and parsed.unparsed == ()
    assert [(c.section, c.name, c.value) for c in parsed.channels] == [
        ("Curves", "luminance", 1),
        ("Master", "master/gain", 105.5),
        ("Master", "master/gamma", None),
        ("Other", "master/gain", 7),
        ("Other", "a & b", None),
    ]
    first, second = parsed.channels[0].keys
    assert (first.frame, first.value, first.tangent) == (0, 0, "smooth")
    assert (first.left, first.right) == ((-0.3, -0.3), (0.3, 0.3))
    assert (second.curve, second.order, second.tangent, second.left) == (
        "hermite",
        "linear",
        None,
        None,
    )


def test_an_xml_channel_with_a_wrong_number_of_keys_is_reported() -> None:
    parsed = setup_channels.parse(CORRECT_XML.replace("<Size>2</Size>", "<Size>4</Size>"))
    assert parsed is not None
    assert [u.name for u in parsed.unparsed] == ["luminance"]


@pytest.mark.parametrize(
    "stop", ["</Channel></Curves>", '<Channel Name="master/gamma">', "<State>"]
)
def test_an_xml_setup_that_stops_in_the_middle_is_refused(stop: str) -> None:
    with pytest.raises(SetupFormatError, match="XML"):
        setup_channels.parse(CORRECT_XML[: CORRECT_XML.index(stop)])


def test_an_xml_setup_with_a_document_type_is_refused() -> None:
    with pytest.raises(SetupFormatError, match="DOCTYPE"):
        setup_channels.parse('<!DOCTYPE a [<!ENTITY b "c">]>' + CORRECT_XML)


@pytest.mark.parametrize("text", ["", "just text\n", "<Setup><Value>1</Value></Setup>"])
def test_a_text_without_channels_is_none(text: str) -> None:
    assert setup_channels.parse(text) is None
