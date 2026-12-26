"""Tests `setup_places`: the address of every element of a saved setup."""

from __future__ import annotations

import pytest

from flame_mcp import setup_places as sp
from setup_place_texts import AMOUNT, GRADE, INVERT, MENU, OFX, PARALLAX, SPREAD, STRETCH, shader


def test_channels_of_one_name_have_places_of_their_own() -> None:
    assert {STRETCH, PARALLAX} <= set(sp.places(SPREAD.encode()))


def test_the_parameters_of_a_shader_are_counted() -> None:
    assert {AMOUNT, INVERT} <= set(sp.places(shader().encode()))


def test_the_name_of_the_node_is_not_part_of_a_place() -> None:
    first, renamed, just_made = (
        list(sp.places(text.encode()))
        for text in (shader("a"), shader("b7"), shader("a", before=""))
    )
    assert first == renamed == just_made


def test_a_node_named_like_a_channel_does_not_change_its_place() -> None:
    text = GRADE.replace("<NAME>cc1", "<NAME>master")
    assert list(sp.places(text.encode())) == list(sp.places(GRADE.encode()))


def test_the_span_of_an_element_is_its_bytes() -> None:
    data = SPREAD.replace("soft", "\u67d4\u3089\u304b").encode()
    found = sp.places(data)[PARALLAX]
    assert data[found.start : found.end].startswith(b'<Channel Name="Amount">')
    assert data[found.end :].startswith(b"</ParallaxAmount>")


def test_settings_are_the_switches_and_numbers_outside_the_channels() -> None:
    assert sp.settings(SPREAD) == {
        "State/InvMatte": False,
        "State/OutputMode": 0,
        "State/Mode": 1,
        "State/Parallax/ParallaxWrapping": 1,
    }
    version = '<OFXParameters><Parameter Name="Version" Type="Popup"><value>0</value></Parameter>'
    assert sp.settings(OFX) == sp.settings(OFX.replace("<OFXParameters>", version)) == {MENU: 0}


@pytest.mark.parametrize(
    ("place", "said"),
    [
        ("Base/Frames", "not a setting"),
        ("State/Shape/Size", "layout"),
        ("State/Shape/Label", "text"),
        ("State/Shape", "holds other elements"),
        (f"{STRETCH}/Value", "inside a channel"),
    ],
)
def test_what_is_no_setting_says_why(place: str, said: str) -> None:
    why = sp.why_no_setting(place, sp.places(SPREAD.encode())[place])
    assert why is not None and said in why


def test_the_number_of_the_curve_on_the_screen_is_no_setting() -> None:
    shape = "<Shape><Current_Shape>1</Current_Shape><Mode>1</Mode></Shape>"
    text = f"<Setup><State>{shape}</State></Setup>"
    place = "State/Shape/Current_Shape"
    why = sp.why_no_setting(place, sp.places(text.encode())[place])
    assert why is not None and "shown" in why
    assert sp.settings(text) == {"State/Shape/Mode": 1}
