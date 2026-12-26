"""Menu entries by title in `node.read_channels` and `node.write_channels`, and the places where a
write does nothing. The panel definition here is a made-up one in the form Flame keeps them."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from flame_mcp import menu_places, menu_titles, setup_unwritable, shader_menu
from flame_mcp.menu_titles import Menu, titles_of
from flame_mcp.ops import node_write_channels, setup_channels
from journal_test_helpers import BG1, Rig, make_rig
from rig_fixtures import rig_fixture
from saved_setup_helpers import Tracer, install, leftovers
from setup_place_texts import SPREAD, channel

VERSION = "2025.2.4"
NODE = {"kind": "node", "batch": BG1, "name": "action1"}
TYPE, MODE = "State/BlendingType", "State/BlendingMode"
PANEL = """Menu CompUI_BlendSection, Current
        Title A Heading
        Button HeaderButton
        RelLocation 0, 1
        Box
        Title Plain
        Title Photo
        Button PopupButton, PopupButtonDown
        NoPopUp
        RelLocation 0, 2
        CompUIBlendingType
        end
Menu CompUI_BlendType_Flame, Current
        MenuContainerStart
        Title Label
        RelLocation 0, 34
        Box
        TitleVal 46, Blend
        TitleVal 42, Screen
        Separator
        TitleVal 5, Twice
        TitleVal 6, Twice
        Button PopupButton, PopupButtonDown
        RelSize -0, $ButtonHeight
        CompUIBlendingMode
        CompUIBlendingMode Other, 3
        end
Menu CompUI_BlendType_Photoshop, Current
        Title %.2f
        Button EnterButton
        CompUISomeNumber
        TitleVal 7, Dodge
        TitleVal 42, Screen
        Button PopupButton
        CompUIBlendingMode
        end
"""
rig = rig_fixture(make_rig)


def comp(kind: int = 0, mode: int = 46) -> str:
    return (
        "<Setup><Base><NAME>n1</NAME></Base><State>"
        f"<MattesComposition>1</MattesComposition><BlendingType>{kind}</BlendingType>"
        f"<BlendingMode>{mode}</BlendingMode><Gain>{channel('Gain', 1)}</Gain></State></Setup>"
    )


@pytest.fixture
def flame(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A running Flame whose panels are `PANEL`."""
    panels = tmp_path / f"flame_{VERSION}" / "menu"
    panels.mkdir(parents=True)
    (panels / "default.comp").write_text(PANEL)
    monkeypatch.setattr(menu_titles, "INSTALL_ROOT", tmp_path)
    for module in (setup_channels, node_write_channels):
        monkeypatch.setattr(module, "running_version", lambda _run_dir: VERSION)
    return panels


@pytest.fixture
def node(monkeypatch: pytest.MonkeyPatch, rig: Rig, flame: Path) -> Tracer:
    return install(monkeypatch, comp(), extension="comp_node")


def write(rig: Rig, channels: Any) -> dict[str, Any]:
    env = rig.do("node.write_channels", {"target": NODE, "channels": channels})
    assert isinstance(env, dict)
    return env


def read(rig: Rig, **more: Any) -> dict[str, Any]:
    env = rig.do("node.read_channels", {"target": NODE, "settings": True, **more})
    assert env["ok"] is True, env
    return dict(env["result"])


# --- the definitions


def test_a_menu_is_read_without_its_headings(flame: Path) -> None:
    assert titles_of(Menu("comp", "CompUI_BlendSection", "CompUIBlendingType"), VERSION) == {
        0: "Plain",
        1: "Photo",
    }


def test_numbered_entries_keep_their_numbers(flame: Path) -> None:
    found = titles_of(Menu("comp", "CompUI_BlendType_Flame", "CompUIBlendingMode"), VERSION)
    assert found == {46: "Blend", 42: "Screen", 5: "Twice", 6: "Twice"}


@pytest.mark.parametrize("version", ["2099.1", "", "../x"])
def test_a_version_that_is_not_installed_has_no_titles(flame: Path, version: str) -> None:
    menu = Menu("comp", "CompUI_BlendSection", "CompUIBlendingType")
    assert titles_of(menu, version) == {}


def test_a_field_with_a_number_is_no_menu(flame: Path) -> None:
    menu = Menu("comp", "CompUI_BlendType_Photoshop", "CompUISomeNumber")
    assert titles_of(menu, VERSION) == {}


# --- reading


def test_the_title_comes_with_the_number(rig: Rig, node: Tracer) -> None:
    rows = {row["place"]: row for row in read(rig)["settings"]}
    assert (rows[TYPE]["option"], rows[MODE]["option"]) == ("Plain", "Blend")
    assert "option" not in rows["State/MattesComposition"] and "options" not in rows[MODE]


def test_all_the_entries_come_when_the_place_is_named(rig: Rig, node: Tracer) -> None:
    [row] = read(rig, names=[MODE])["settings"]
    assert row["options"] == {"46": "Blend", "42": "Screen", "5": "Twice", "6": "Twice"}


def test_a_number_that_is_no_entry_has_no_title(rig: Rig, node: Tracer) -> None:
    node.text = comp(mode=99)
    [row] = read(rig, names=[MODE])["settings"]
    assert row["value"] == 99 and "option" not in row


def test_without_a_known_flame_the_numbers_stay(
    rig: Rig, node: Tracer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(setup_channels, "running_version", lambda _run_dir: "")
    [row] = read(rig, names=[MODE])["settings"]
    assert row["value"] == 46 and not {"option", "options"} & row.keys()


# --- writing


def test_an_entry_is_written_by_its_title(rig: Rig, node: Tracer) -> None:
    env = write(rig, {MODE: {"option": "screen"}})
    assert env["ok"] is True, env
    assert "<BlendingMode>42</BlendingMode>" in node.text


@pytest.mark.parametrize("kind", [{"option": "Photo"}, {"value": 1}, {"value": True}])
def test_the_menu_is_the_one_that_the_same_call_chooses(
    rig: Rig, node: Tracer, kind: dict[str, Any]
) -> None:
    env = write(rig, {MODE: {"option": "Dodge"}, TYPE: kind})
    assert env["ok"] is True, env
    assert "<BlendingMode>7</BlendingMode>" in node.text


@pytest.mark.parametrize(
    ("channels", "said"),
    [
        ({MODE: {"option": "Dodge"}}, "no one entry 'Dodge': it has ['Twice', 'Twice', 'Screen'"),
        ({MODE: {"option": "Twice"}}, "no one entry 'Twice'"),
        ({"State/MattesComposition": {"option": "On"}}, "give the number as value"),
        ({"Gain": {"option": "On"}}, "give the number as value"),
        ({"nope": {"option": "On"}}, "no channel 'nope'"),
    ],
)
def test_a_title_that_is_not_there_is_refused(
    rig: Rig, node: Tracer, channels: Any, said: str
) -> None:
    env = write(rig, channels)
    assert env["errorCode"] == "PRECONDITION_UNMET" and said in env["error"]
    assert (rig.records(), node.loads, leftovers()) == ([], 0, [])


def test_a_title_is_for_a_setting_of_a_node(rig: Rig, node: Tracer) -> None:
    target = {"kind": "action_node", "node": NODE, "name": "axis1"}
    args = {"target": target, "channels": {"position/x": {"option": "Screen"}}}
    env = rig.do("node.write_channels", args)
    assert env["errorCode"] == "INVALID_ARGS" and "option is for a setting" in env["error"]


@pytest.mark.parametrize("title", [3, "", None])
def test_a_title_is_text(rig: Rig, node: Tracer, title: Any) -> None:
    env = write(rig, {MODE: {"option": title}})
    assert env["errorCode"] == "INVALID_ARGS" and rig.exec.calls == []


def test_without_a_known_flame_a_title_is_refused(
    rig: Rig, node: Tracer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(node_write_channels, "running_version", lambda _run_dir: "")
    env = write(rig, {MODE: {"option": "Screen"}})
    assert env["errorCode"] == "PRECONDITION_UNMET" and "which Flame runs" in env["error"]


def test_a_menu_whose_number_is_a_factor_or_that_no_panel_shows_is_left_out() -> None:
    places = {place for _mark, table in menu_places.BY_NODE for place in table}
    assert not {"State/ColourScale", "State/FlowQuality"} & places


def test_the_wrapping_of_a_parallax_has_four_entries(
    rig: Rig, flame: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wrapping = "State/Parallax/ParallaxWrapping"
    node = install(monkeypatch, SPREAD, extension="pixelspread_node")
    assert write(rig, {wrapping: {"value": 4}})["errorCode"] == "PRECONDITION_UNMET"
    assert write(rig, {wrapping: {"value": 3}})["ok"] is True
    assert "<ParallaxWrapping>3</ParallaxWrapping>" in node.text


# --- where a write does nothing

HEADING = "State/BlurBoxTop/Channel:BoxGaussian"
DOUBTFUL = "State/CCBlurRGBTopCh/Channel:WeightYUV/Y"
BLUR = (
    "<Setup><Base><NAME>n1</NAME></Base><State><BlurType>0</BlurType>"
    f"<BlurBoxTop>{channel('BoxGaussian')}</BlurBoxTop>"
    f"<CCBlurRGBTopCh>{channel('WeightYUV/Y')}</CCBlurRGBTopCh></State></Setup>"
)


def test_a_heading_is_refused_and_told(
    rig: Rig, flame: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    node = install(monkeypatch, BLUR, extension="blur_node")
    env = write(rig, {HEADING: {"value": 2}})
    assert env["errorCode"] == "PRECONDITION_UNMET" and "heading of other" in env["error"]
    assert (rig.records(), node.loads) == ([], 0)
    notes = {row["place"]: row.get("writeNote") for row in read(rig)["channels"]}
    assert str(notes[HEADING]).startswith("cannot be written")
    assert notes[DOUBTFUL] == setup_unwritable.NEW_NODE


def test_a_doubtful_place_can_still_be_written(
    rig: Rig, flame: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(monkeypatch, BLUR, extension="blur_node")
    assert write(rig, {DOUBTFUL: {"value": 2}})["ok"] is True


def test_the_same_place_in_another_type_of_node_is_free() -> None:
    regen = "State/Regen"
    assert setup_unwritable.why_refused(regen, {regen, "State/ResizeType"}) is not None
    assert setup_unwritable.why_refused(regen, {regen}) is None


def test_a_menu_that_depends_on_another_one_names_it() -> None:
    settings = {"State/MattesComposition", MODE, TYPE}
    assert menu_places.depends_on(MODE, settings) == TYPE
    assert menu_places.depends_on(TYPE, settings) is None


# --- a shader with a description

POPUP = (
    '<Uniform Name="space" Type="int" ValueType="Popup"><PopupEntry Title="Log" Value="0"/>'
    '<PopupEntry Title="Linear" Value="4"></PopupEntry></Uniform>'
)
SWITCH = '<Uniform Name="on" Type="bool"/>'
UNNAMED = "State/ShaderParameters/Parameter[2]/value"


def described(uniforms: str) -> str:
    return f"<ShaderNodePreset><Shader>{uniforms}</Shader></ShaderNodePreset>"


def test_the_only_menu_of_a_shader_has_titles(
    rig: Rig, flame: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gain = f"<Parameter><Data>{channel('Gain', 1)}</Data></Parameter>"
    text = (
        "<Setup><Base><NAME>n1</NAME></Base><State><ShaderParameters>"
        f"{gain}<Parameter><value>4</value></Parameter></ShaderParameters></State></Setup>"
    )
    node = install(monkeypatch, text, extension="matchbox_node")
    node.beside["xml"] = lambda _saves: described(POPUP)
    [row] = read(rig, names=[UNNAMED])["settings"]
    assert (row["option"], row["options"]) == ("Linear", {"0": "Log", "4": "Linear"})
    env = write(rig, {UNNAMED: {"option": "Log"}})
    assert env["ok"] is True and "<value>0</value>" in node.text


@pytest.mark.parametrize(
    ("uniforms", "places"),
    [
        (POPUP + SWITCH, [UNNAMED]),
        (SWITCH, [UNNAMED]),
        ("", [UNNAMED]),
        (POPUP, [UNNAMED, UNNAMED.replace("2", "3")]),
    ],
)
def test_a_menu_that_could_be_another_has_none(uniforms: str, places: list[str]) -> None:
    assert shader_menu.only_menu(described(uniforms), places) is None


def test_a_shader_without_a_description_has_no_titles() -> None:
    assert shader_menu.only_menu("", [UNNAMED]) is None
