"""Tests `action.set_hidden` and `action.set_inverted` and the lines they write. The run it shares
with `node.write_channels` is tested in test_node_write_channels.py."""

from __future__ import annotations

from typing import Any

import pytest

from flame_mcp import setup_channels, setup_flags
from journal_test_helpers import BG1, Rig, make_rig
from rig_fixtures import rig_fixture
from saved_setup_helpers import Tracer, install, leftovers
from setup_text_helpers import axis, gmask, line_channel, mask_text

rig = rig_fixture(make_rig)

PLACED = "\tName gmask1\n\tNumber 5\n\tPosX 0\n\tPosY -125\n"
SHOWN = (
    mask_text(axis("axis1", [line_channel("position/x", 3)]), gmask("gmask1"))
    .replace("\tName gmask1\n\tNumber 5\n", PLACED)
    .replace("\t\tVertexTuple", "\t\tInvert no\n\t\tVertexTuple")
)
HIDDEN = SHOWN.replace(PLACED, PLACED + "\tFlags HIDDEN\n")
BOTH = SHOWN.replace(PLACED, PLACED + "\tFlags HIDDEN&SCHEMATIC_HIDDEN\n")
TARGET = {
    "kind": "action_node",
    "node": {"kind": "node", "batch": BG1, "name": "action1"},
    "name": "gmask1",
}


@pytest.mark.parametrize(
    ("text", "hidden", "wanted"),
    [
        (SHOWN, True, HIDDEN),
        (HIDDEN, False, SHOWN),
        (BOTH, False, BOTH.replace("HIDDEN&", "", 1)),
        (BOTH.replace("HIDDEN&", "", 1), True, BOTH),
    ],
)
def test_the_flag_is_added_or_taken_and_the_others_stay(
    text: str, hidden: bool, wanted: str
) -> None:
    assert setup_flags.set_hidden(text, "gmask1", hidden) == wanted


def test_the_channels_reader_says_which_nodes_are_hidden() -> None:
    parsed = setup_channels.parse(BOTH.replace("\t\tVertexTuple", "\t\tFlags 0\n\t\tVertexTuple"))
    assert parsed is not None
    assert [(n.name, n.hidden) for n in parsed.nodes] == [("axis1", False), ("gmask1", True)]


@pytest.fixture
def tracer(monkeypatch: pytest.MonkeyPatch, rig: Rig) -> Tracer:
    action = next(n for n in rig.handles["bg1"].nodes if n.name.get_value() == "action1")
    action.nodes.append(type(action.nodes[0])("gmask1"))
    return install(monkeypatch, SHOWN)


def set_hidden(rig: Rig, hidden: bool) -> dict[str, Any]:
    env = rig.do("action.set_hidden", {"target": TARGET, "hidden": hidden})
    assert isinstance(env, dict)
    return env


def test_a_mask_is_hidden_and_shown_again(rig: Rig, tracer: Tracer) -> None:
    env = set_hidden(rig, True)
    assert env["ok"] is True, env
    assert (env["result"]["hidden"], env["result"]["mismatched"]) == (True, {})
    assert "\tFlags HIDDEN\n" in tracer.text and not env.get("degraded")
    assert set_hidden(rig, False)["result"]["hidden"] is False
    assert "Flags" not in tracer.text and leftovers() == []


def test_a_node_that_is_as_asked_is_refused_before_a_checkpoint(rig: Rig, tracer: Tracer) -> None:
    env = set_hidden(rig, False)
    assert env["errorCode"] == "PRECONDITION_UNMET" and "is shown" in env["error"]
    assert (tracer.loads, rig.records()) == (0, [])


def test_a_flag_flame_does_not_keep_is_an_error(rig: Rig, tracer: Tracer) -> None:
    tracer.on_load = lambda text: text.replace("\tFlags HIDDEN\n", "")
    env = set_hidden(rig, True)
    assert env["errorCode"] == "FLAME_API_ERROR"
    assert env["result"]["mismatched"] == {"hidden": "it is False"}


def test_a_flag_that_goes_with_the_load_is_reported(rig: Rig, tracer: Tracer) -> None:
    tracer.text = SHOWN.replace(PLACED, PLACED + "\tFlags SCHEMATIC_HIDDEN\n")
    tracer.on_load = lambda text: text.replace("&SCHEMATIC_HIDDEN", "")
    env = set_hidden(rig, True)
    assert env["ok"] is True and env["result"]["hidden"] is True
    assert env["result"]["otherFilesChanged"] and env["degraded"]


def test_a_mask_is_inverted_and_back(rig: Rig, tracer: Tracer) -> None:
    before = tracer.text
    for inverted in (True, False):
        env = rig.do("action.set_inverted", {"target": TARGET, "inverted": inverted})
        assert env["ok"] is True and env["result"]["inverted"] is inverted, env
        assert setup_flags.is_inverted(tracer.text, "gmask1") is inverted
    assert tracer.text == before
    env = rig.do("action.set_inverted", {"target": TARGET, "inverted": False})
    assert env["errorCode"] == "PRECONDITION_UNMET" and "not inverted" in env["error"]


def test_only_a_mask_can_be_inverted(rig: Rig, tracer: Tracer) -> None:
    env = rig.do("action.set_inverted", {"target": {**TARGET, "name": "axis1"}, "inverted": True})
    assert env["errorCode"] == "PRECONDITION_UNMET" and "no GMask" in env["error"]
