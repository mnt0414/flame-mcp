"""Tests `node.write_channels`: a setup saved, edited in the server, loaded and read back, behind a
Batch checkpoint. Run through the real Runtime over the fake Flame tree; the fake node keeps the
synthetic text of setup_text_helpers (saved_setup_helpers)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from fake_media_tree import FakeAttr
from flame_mcp import execution, setup_lines, setup_write
from flame_mcp.ops import _saved_write
from journal_test_helpers import BG1, Rig, make_rig
from rig_fixtures import rig_fixture
from saved_setup_helpers import Tracer, install, leftovers
from setup_place_texts import (
    AMOUNT,
    BLEND,
    BLUR,
    GRADE,
    INVERT,
    MENU,
    OFX,
    OFX_NODE,
    PARALLAX,
    RENDER,
    SCALING,
    SPREAD,
    STRETCH,
    SUPPRESS,
    resize,
    shader,
)
from setup_text_helpers import CORRECT_XML, SQUARE, axis, gmask, line_channel, mask_text

WRITE = "node.write_channels"
ACTION = {"kind": "node", "batch": BG1, "name": "action1"}
TEXT = mask_text(
    axis("axis1", [line_channel("position/x", 3), line_channel("scaling/x", 100)]),
    gmask("gmask1", shapes={5: SQUARE}),
)
VALUE = {"position/x": {"value": 12}}

rig = rig_fixture(make_rig)


@pytest.fixture
def tracer(monkeypatch: pytest.MonkeyPatch, rig: Rig) -> Tracer:
    return install(monkeypatch, TEXT)


def write(rig: Rig, channels: Any = None, inner: str = "axis1") -> dict[str, Any]:
    target = {"kind": "action_node", "node": ACTION, "name": inner}
    env = rig.do(WRITE, {"target": target, "channels": channels or VALUE})
    assert isinstance(env, dict)
    return env


def test_the_channels_are_written_and_read_back(rig: Rig, tracer: Tracer) -> None:
    env = write(rig, {**VALUE, "scaling/x": {"keys": [[1, 100], [48, 120]]}})
    assert env["ok"] is True, env
    assert tracer.value("position/x") == 12
    assert tracer.value("scaling/x") == [(1, 100), (48, 120)]
    result = env["result"]
    assert result["channels"] == {
        "position/x": {
            "before": {"value": 3, "keyCount": 0},
            "after": {"value": 12, "keyCount": 0},
        },
        "scaling/x": {
            "before": {"value": 100, "keyCount": 0},
            "after": {"keyCount": 2, "first": [1, 100], "last": [48, 120]},
        },
    }
    assert (result["file"], result["inner"]) == ("mask", "axis1")
    assert (result["mismatched"], result["normalized"], result["otherDifferences"]) == ({}, [], [])
    assert (result["otherFilesChanged"], result["connectionsLost"]) == ([], [])
    assert env["degraded"] == [] and leftovers() == []
    assert tracer.loaded_modes == {0o600}


def test_it_is_journaled_behind_a_checkpoint_as_one_write(rig: Rig, tracer: Tracer) -> None:
    env = write(rig)
    assert [r["type"] for r in rig.records()] == ["checkpoint", "intent", "outcome"]
    assert env["journal"]["revert"]["op"] == "journal.revert"
    assert rig.records()[1]["args"]["channels"] == VALUE


@pytest.mark.parametrize(
    ("channels", "inner", "said"),
    [
        ({"position/w": {"value": 1}}, "axis1", "no channel 'position/w'"),
        ({"position/x": {"value": 3}}, "axis1", "nothing to change"),
    ],
)
def test_what_cannot_be_written_is_refused_before_the_checkpoint(
    rig: Rig, tracer: Tracer, channels: Any, inner: str, said: str
) -> None:
    env = write(rig, channels, inner)
    assert env["errorCode"] == "PRECONDITION_UNMET" and said in env["error"]
    assert env["result"]["ran"] is False
    assert (rig.records(), tracer.loads, leftovers()) == ([], 0, [])


def test_the_names_that_are_there_are_listed(rig: Rig, tracer: Tracer) -> None:
    env = write(rig, {"nope": {"value": 1}})
    assert env["result"]["channelNames"] == ["position/x", "scaling/x"]


def test_a_node_that_is_neither_is_refused(rig: Rig, tracer: Tracer) -> None:
    tracer.extension = "image"
    env = write(rig)
    assert env["errorCode"] == "PRECONDITION_UNMET" and "GMask Tracer" in env["error"]
    assert env["result"]["savedFiles"] == [".image", ".image_node"]


def test_a_bad_argument_never_reaches_flame(rig: Rig, tracer: Tracer) -> None:
    env = write(rig, {"shape": {"value": 1}})
    assert env["errorCode"] == "INVALID_ARGS" and rig.exec.calls == []


def test_a_change_made_in_flame_meanwhile_is_not_overwritten(rig: Rig, tracer: Tracer) -> None:
    """Saves: the check, the one that is edited, the one right before the load."""

    def artist(state: Tracer) -> None:
        if state.saves == 3:
            state.text = state.text.replace("Value 100", "Value 101")

    tracer.on_save = artist
    env = write(rig)
    assert env["errorCode"] == "CONFLICT", env
    assert env["result"]["ran"] is False and env["result"]["changedFiles"] == ["setup.mask"]
    assert tracer.loads == 0 and tracer.value("scaling/x") == 101 and leftovers() == []
    assert "revert" not in env["journal"] and "journal.revert" not in env["hint"]
    for force in (False, True):
        out = rig.do("journal.revert", {"group": env["journal"]["group"], "force": force})
        assert out["errorCode"] == "PRECONDITION_UNMET", out
    assert tracer.value("scaling/x") == 101


def test_a_value_flame_did_not_take_is_an_error(rig: Rig, tracer: Tracer) -> None:
    tracer.on_load = lambda _text: TEXT
    env = write(rig)
    assert env["errorCode"] == "FLAME_API_ERROR", env
    assert env["result"]["mismatched"] == {"position/x": "it is 3, asked for 12"}
    assert env["journal"]["checkpoint"]


def test_another_change_of_the_load_is_reported_and_not_an_error(rig: Rig, tracer: Tracer) -> None:
    tracer.on_load = lambda text: text.replace("Value 100", "Value 90").replace(
        "PointData 180", "PointData 170"
    )
    env = write(rig)
    assert env["ok"] is True, env
    assert env["result"]["otherDifferences"] == ["axis1: scaling/x"]
    [entry] = env["result"]["otherFilesChanged"]
    assert entry["file"] == "mask"
    assert (entry["hunks"][0]["before"], entry["hunks"][0]["after"]) == (
        ["PointData 180"],
        ["PointData 170"],
    )
    assert "result.otherDifferences" in env["degraded"][0]


def test_a_load_that_answers_false_is_an_error(rig: Rig, tracer: Tracer) -> None:
    tracer.load_returns = False
    env = write(rig)
    assert (
        env["errorCode"] == "FLAME_API_ERROR" and "load_node_setup returned False" in env["error"]
    )
    assert env["result"]["ran"] is True


def test_a_plan_runs_it_under_one_checkpoint(rig: Rig, tracer: Tracer) -> None:
    target = {"kind": "action_node", "node": ACTION, "name": "axis1"}
    steps = [
        {"op": WRITE, "args": {"target": target, "channels": VALUE}},
        {"op": WRITE, "args": {"target": target, "channels": {"scaling/x": {"scale": 1.1}}}},
    ]
    env = rig.do("plan.run", {"steps": steps})
    assert env["ok"] is True, env
    assert tracer.value("position/x") == 12 and tracer.value("scaling/x") == 110
    assert [r["type"] for r in rig.records()].count("checkpoint") == 1


def test_a_plan_stopped_by_a_conflict_at_its_first_write_wrote_nothing(
    rig: Rig, tracer: Tracer
) -> None:
    def artist(state: Tracer) -> None:
        if state.saves == 3:
            state.text = state.text.replace("Value 100", "Value 101")

    tracer.on_save = artist
    target = {"kind": "action_node", "node": ACTION, "name": "axis1"}
    env = rig.do(
        "plan.run", {"steps": [{"op": WRITE, "args": {"target": target, "channels": VALUE}}]}
    )
    assert env["ok"] is False and tracer.loads == 0
    group = env["journal"]["group"]
    assert rig.do("journal.revert", {"group": group})["errorCode"] == "PRECONDITION_UNMET"


@pytest.mark.parametrize("failing", [2, 3])
def test_a_save_that_fails_before_the_load_wrote_nothing(
    rig: Rig, tracer: Tracer, failing: int
) -> None:
    tracer.failing_save = failing
    env = write(rig)
    assert env["errorCode"] == "FLAME_API_ERROR" and "nothing was written" in env["error"]
    assert env["result"]["ran"] is False and tracer.loads == 0
    out = rig.do("journal.revert", {"group": env["journal"]["group"]})
    assert out["errorCode"] == "PRECONDITION_UNMET"


def test_a_save_that_raises_before_the_load_wrote_nothing(rig: Rig, tracer: Tracer) -> None:
    def broken(state: Tracer) -> None:
        if state.saves == 3:
            raise RuntimeError("disk")

    tracer.on_save = broken
    env = write(rig)
    assert env["errorCode"] == "FLAME_API_ERROR" and "nothing was written" in env["error"]
    assert (env["result"]["ran"], tracer.loads, "revert" in env["journal"]) == (False, 0, False)


def test_a_save_that_fails_after_the_load_can_be_reverted(rig: Rig, tracer: Tracer) -> None:
    tracer.failing_save = 4
    env = write(rig)
    assert env["errorCode"] == "FLAME_API_ERROR" and "read it back" in env["error"]
    assert env["result"]["ran"] is True and "revert" in env["journal"]


def test_a_second_step_that_conflicts_leaves_the_first_revertible(rig: Rig, tracer: Tracer) -> None:
    def artist(state: Tracer) -> None:
        if state.loads == 1 and state.saves == 7:
            state.text = state.text.replace("Value 100", "Value 101")

    tracer.on_save = artist
    target = {"kind": "action_node", "node": ACTION, "name": "axis1"}
    steps = [
        {"op": WRITE, "args": {"target": target, "channels": {"position/x": {"value": v}}}}
        for v in (5, 6)
    ]
    env = rig.do("plan.run", {"steps": steps})
    assert env["ok"] is False and tracer.value("position/x") == 5, tracer.saves
    assert rig.do("journal.revert", {"group": env["journal"]["group"]})["ok"] is True


@pytest.mark.parametrize(
    ("code", "phase", "kept"),
    [("TIMEOUT", "running", True), ("BRIDGE_LOST", None, True), ("TIMEOUT", "queued", False)],
)
def test_the_files_stay_while_flame_may_still_be_loading(
    rig: Rig, tracer: Tracer, monkeypatch: pytest.MonkeyPatch, code: str, phase: Any, kept: bool
) -> None:
    real = execution.run_op

    def run_op(op: Any, args: Any, **kwargs: Any) -> Any:
        env = real(op, args, **kwargs)
        if "_loader" in args:
            env.update(ok=False, errorCode=code, timeoutPhase=phase, error="no answer")
        return env

    monkeypatch.setattr(execution, "run_op", run_op)
    env = write(rig)
    assert env["errorCode"] == code
    assert [p.name[:3] for p in leftovers()] == (["wr_"] if kept else [])
    assert [r["type"] for r in rig.records()][:2] == ["checkpoint", "intent"]
    assert "outcome" not in [r["type"] for r in rig.records()]


CORRECT = CORRECT_XML.replace("master/gain", "highlights/gain", 1)
OWN = {"kind": "node", "batch": BG1, "name": "action1"}


@pytest.fixture
def correct(monkeypatch: pytest.MonkeyPatch, rig: Rig) -> Tracer:
    return install(monkeypatch, CORRECT, extension="correct_node")


def write_own(rig: Rig, channels: Any, **more: Any) -> dict[str, Any]:
    env = rig.do(WRITE, {"target": OWN, "channels": channels, **more})
    assert isinstance(env, dict)
    return env


def test_the_channels_of_a_node_itself_are_written(rig: Rig, correct: Tracer) -> None:
    env = write_own(rig, {"highlights/gain": {"value": 90}, "master/gamma": {"keys": [[1, 2]]}})
    assert env["ok"] is True, env
    result = env["result"]
    assert result["file"] == "correct_node" and "inner" not in result
    assert result["channels"]["highlights/gain"]["after"] == {"value": 90, "keyCount": 0}
    assert result["channels"]["master/gamma"] == {
        "before": {"value": None, "keyCount": 0},
        "after": {"keyCount": 1, "first": [1, 2], "last": [1, 2]},
    }
    assert (result["normalized"], result["otherDifferences"], env["degraded"]) == ([], [], [])
    assert [r["type"] for r in rig.records()] == ["checkpoint", "intent", "outcome"]


def test_a_default_that_flame_leaves_out_is_told(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    node = install(monkeypatch, GRADE, extension="correct_node")
    node.on_load = lambda text: text.replace("<Value>90</Value>", "")
    env = write_own(rig, {"master/gain": {"value": 90}})
    assert env["ok"] is True and env["result"]["leftOut"] == ["master/gain"]
    assert any("without a value" in note for note in env["degraded"])


def test_a_default_in_place_of_keys_that_flame_leaves_out_is_told(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    node = install(monkeypatch, GRADE, extension="correct_node")
    assert write_own(rig, {"master/gain": {"keys": [[1, 50], [2, 60]]}})["ok"] is True
    node.on_load = lambda text: text.replace("<Value>90</Value>", "")
    env = write_own(rig, {"master/gain": {"value": 90}})
    assert env["ok"] is True and env["result"]["leftOut"] == ["master/gain"]


def test_a_channel_without_a_value_before_and_after_is_not_called_written(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = SPREAD.replace("<Extrap>constant</Extrap><Value>3</Value>", "")
    node = install(monkeypatch, empty, extension="pixelspread_node")
    node.on_load = lambda text: text.replace("<Extrap>constant</Extrap><Value>9</Value>", "")
    env = write_own(rig, {PARALLAX: {"value": 9}, STRETCH: {"value": 8}})
    assert env["ok"] is False and env["errorCode"] == "FLAME_API_ERROR"
    assert list(env["result"]["mismatched"]) == [PARALLAX]
    assert "before and after" in env["result"]["mismatched"][PARALLAX]
    assert "leftOut" not in env["result"]
    assert env["journal"]["revert"]


@pytest.mark.parametrize("size", [(0, 0), (1920, 0)])
def test_the_scaling_of_a_resize_without_a_source_size_is_refused(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, size: tuple[int, int]
) -> None:
    node = install(monkeypatch, resize(*size), extension="resize_node")
    env = write_own(rig, {SCALING: {"value": 50}, "State/ResizeType": {"value": 2}})
    assert env["errorCode"] == "PRECONDITION_UNMET"
    assert "State/SavedWidth" in env["error"] and "State/ResizeType" not in env["error"]
    assert (rig.records(), node.loads) == ([], 0)


def test_the_scaling_of_a_resize_with_a_source_size_is_written(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    node = install(monkeypatch, resize(1920, 1080), extension="resize_node")
    assert write_own(rig, {"Scaling/x": {"value": 50}})["ok"] is True
    assert "<Value>50<" in node.text


def test_the_source_size_may_come_in_the_same_call(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(monkeypatch, resize(0, 0), extension="resize_node")
    size = {"State/SavedWidth": {"value": 1920}, "State/SavedHeight": {"value": 1080}}
    assert write_own(rig, {**size, SCALING: {"value": 50}})["ok"] is True


def test_the_settings_of_a_resize_need_no_source_size(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(monkeypatch, resize(0, 0), extension="resize_node")
    assert write_own(rig, {"State/ResizeType": {"value": 2}})["ok"] is True


def test_left_out_never_there_and_rounded_are_told_apart_in_one_call(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = GRADE.replace("</CorrectionLayers>", '<Channel Name="top"></Channel></CorrectionLayers>')
    node = install(monkeypatch, text, extension="correct_node")

    def on_load(new: str) -> str:
        new = new.replace("<Value>90</Value>", "").replace("<Value>7</Value>", "")
        return new.replace("<Value>0.050000000</Value>", f"<Value>{13 / 255:.9f}</Value>")

    node.on_load = on_load
    asked = {"master/gain": 90, "top": 7, "master/offset": 0.05}
    env = write_own(rig, {name: {"value": value} for name, value in asked.items()})
    result = env["result"]
    assert env["ok"] is False and list(result["mismatched"]) == ["top"]
    assert (result["leftOut"], result["rounded"]) == (["master/gain"], ["master/offset"])


def test_another_number_than_asked_is_an_error_on_a_node_too(rig: Rig, correct: Tracer) -> None:
    correct.on_load = lambda text: text.replace("<Value>90</Value>", "<Value>91</Value>")
    env = write_own(rig, {"highlights/gain": {"value": 90}})
    assert env["errorCode"] == "FLAME_API_ERROR" and "91" in env["error"]


def test_a_node_with_inner_nodes_asks_for_one(rig: Rig, tracer: Tracer) -> None:
    env = write_own(rig, VALUE)
    assert env["errorCode"] == "PRECONDITION_UNMET" and "'action_node' selector" in env["error"]
    assert (rig.records(), tracer.loads) == ([], 0)


def test_an_inner_channel_without_a_value_is_an_error(rig: Rig, tracer: Tracer) -> None:
    tracer.on_load = lambda text: text.replace("Value 12\n", "\n")
    env = write(rig)
    assert env["errorCode"] == "FLAME_API_ERROR" and "leftOut" not in env["result"]


def test_a_change_beside_the_channels_of_the_other_form_is_reported(
    rig: Rig, correct: Tracer
) -> None:
    correct.twin = lambda loads: f"Negative {loads}\n"
    env = write_own(rig, {"highlights/gain": {"value": 90}})
    assert env["ok"] is True
    assert [row["file"] for row in env["result"]["otherFilesChanged"]] == ["correct"]


def test_the_other_form_of_the_same_values_is_not_reported(rig: Rig, correct: Tracer) -> None:
    correct.twin = lambda loads: line_channel("master/gain", loads) + "\n"
    env = write_own(rig, {"highlights/gain": {"value": 90}})
    assert env["ok"] is True and env["result"]["otherFilesChanged"] == []
    assert env["degraded"] == []


def test_a_channel_and_a_setting_are_written_by_place(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    node = install(monkeypatch, SPREAD, extension="pixelspread_node")
    env = write_own(rig, {PARALLAX: {"value": 9}, "State/InvMatte": {"value": True}})
    assert env["ok"] is True and env["degraded"] == [], env
    assert "<Value>9<" in node.text and "Matte>True" in node.text
    assert env["result"]["channels"] == {
        PARALLAX: {"before": {"value": 3, "keyCount": 0}, "after": {"value": 9, "keyCount": 0}},
        "State/InvMatte": {
            "before": {"value": False, "keyCount": 0},
            "after": {"value": True, "keyCount": 0},
        },
    }


def test_a_name_that_repeats_is_refused_with_the_places(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    node = install(monkeypatch, SPREAD, extension="pixelspread_node")
    env = write_own(rig, {"Amount": {"value": 9}})
    assert env["errorCode"] == "PRECONDITION_UNMET" and node.loads == 0
    assert env["result"]["places"] == [STRETCH, PARALLAX]
    assert "State/Mode" in env["result"]["settings"]


def test_a_setting_flame_did_not_take_is_an_error(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    node = install(monkeypatch, SPREAD, extension="pixelspread_node")
    node.on_load = lambda text: text.replace("<Mode>3", "<Mode>1")
    env = write_own(rig, {"State/Mode": {"value": 3}})
    assert env["errorCode"] == "FLAME_API_ERROR"
    assert env["result"]["mismatched"] == {"State/Mode": "it is 1, asked for 3"}


def test_a_matchbox_is_written_and_keeps_its_name(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each save of the shader has other bytes, and the load calls the node after the shader."""
    node = install(monkeypatch, shader("action1"), extension="matchbox_node")
    node.beside["mx"] = lambda saves: f"shader {saves}"
    node.renames_to = "A2Beauty105"
    node.on_load = lambda text: text.replace("action1", "A2Beauty105")
    env = write_own(rig, {AMOUNT: {"value": 2}, INVERT: {"value": True}})
    assert env["ok"] is True and env["degraded"] == [], env
    result = env["result"]
    assert (result["otherDifferences"], result["otherFilesChanged"]) == ([], [])
    assert "renamed" not in result and "name" not in result["changedKeys"]
    assert "action1" in [n.name.get_value() for n in rig.handles["bg1"].nodes]


def test_a_name_that_cannot_be_put_back_is_told(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    node = install(monkeypatch, shader("action1"), extension="matchbox_node")
    node.renames_to = "A2Beauty105"
    real = FakeAttr.set_value

    def set_value(self: FakeAttr, value: Any) -> Any:
        if value == "action1":
            raise RuntimeError("the name is taken")
        return real(self, value)

    monkeypatch.setattr(FakeAttr, "set_value", set_value)
    env = write_own(rig, {INVERT: {"value": 1}})
    assert env["ok"] is True, env
    assert env["result"]["renamed"] == {"from": "action1", "to": "A2Beauty105"}
    assert any("could not be put back" in note for note in env["degraded"])


def test_the_parameters_of_an_ofx_are_written(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    node = install(monkeypatch, OFX, extension="params.xml")
    node.beside["openfx_node"] = lambda _saves: OFX_NODE
    env = write_own(rig, {BLUR: {"value": 1}, MENU: {"value": 2}})
    assert env["ok"] is True and env["degraded"] == [], env
    assert node.loaded == ["setup.openfx_node"] and env["result"]["file"] == "params.xml"
    assert "<Value>1<" in node.text and "<value>2<" in node.text


def test_a_curve_is_written_and_its_rounding_told(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    node = install(monkeypatch, GRADE, extension="correct_node")
    node.on_load = lambda text: text.replace(">0.500000000<", ">0.501960814<").replace(
        ">0.700000000<", ">0.701960802<"
    )
    env = write_own(rig, {"red": {"points": [[0, 0], [0.5, 0.7], [1, 1]]}})
    assert env["ok"] is True, env
    assert env["result"]["rounded"] == ["red"] and env["result"]["otherDifferences"] == []
    assert env["result"]["channels"]["red"]["after"]["keyCount"] == 3
    assert any("1/255" in note for note in env["degraded"])


def test_the_line_form_beside_the_file_is_not_a_change_nobody_asked_for(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    node = install(monkeypatch, GRADE, extension="correct_node")
    node.twin = lambda loads: f"RedSuppress {'yes' if loads else 'no'}\n"
    env = write_own(rig, {SUPPRESS: {"value": True}})
    assert env["ok"] is True and env["result"]["otherFilesChanged"] == [], env
    assert env["result"]["otherFilesNotCompared"] == ["correct"]


def test_a_number_that_did_not_change_is_no_rounded_one(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    node = install(monkeypatch, GRADE, extension="correct_node")
    node.on_load = lambda _text: GRADE
    env = write_own(rig, {"master/offset": {"value": 0.0019}})
    assert env["errorCode"] == "FLAME_API_ERROR"
    assert list(env["result"]["mismatched"]) == ["master/offset"]
    assert "rounded" not in env["result"]


def test_an_extrapolation_that_the_load_writes_out_is_no_change(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    spelled = "<Extrap>constant</Extrap><Value>3<"
    node = install(monkeypatch, SPREAD.replace(spelled, "<Value>3<"), extension="pixelspread_node")
    node.on_load = lambda text: text.replace("<Value>3<", spelled)
    env = write_own(rig, {STRETCH: {"value": 9}})
    assert env["ok"] is True and env["result"]["otherDifferences"] == [], env


# --- the nodes that do not save one XML file

MODE = "Layer[2]/BlendingMode"
OPACITY = "LayerOpacity_1"
POINTS = {"points": [[0, 0], [0.5, 0.8], [1, 1]]}


@pytest.fixture
def blend(monkeypatch: pytest.MonkeyPatch, rig: Rig) -> Tracer:
    """A Matte Blend in a Flame that would take its setup."""
    monkeypatch.setattr(_saved_write, "NOT_TAKEN", {})
    return install(monkeypatch, BLEND, extension="blend_node")


@pytest.fixture
def render(monkeypatch: pytest.MonkeyPatch, rig: Rig) -> Tracer:
    """The fake keeps `output_node`; the files beside it take what the last load found in them."""
    node = install(monkeypatch, RENDER["output_node"], extension="output_node")

    def beside(file: str) -> Callable[[int], str]:
        return lambda _saves: node.loaded_beside.get(file, RENDER[file])

    node.beside = {file: beside(file) for file in ("lut_node", "resize_node")}
    node.beside["resize"] = lambda _saves: f"Value {len(node.loaded_beside)}\n"
    return node


def test_a_value_a_curve_and_a_setting_of_a_blend_are_written(rig: Rig, blend: Tracer) -> None:
    asked = {OPACITY: {"value": 40}, "BackCurve_L2": POINTS, MODE: {"value": 11}}
    env = write_own(rig, asked)
    assert env["ok"] is True and env["degraded"] == [], env
    result = env["result"]
    assert (result["file"], result["otherDifferences"]) == ("blend_node", [])
    assert result["channels"][MODE]["after"] == {"value": 11, "keyCount": 0}
    assert blend.loaded == ["setup.blend_node"]
    found = setup_lines.by_place(blend.text, [MODE, "Layer[1]/BlendingMode"])
    curve, first = found[None, "BackCurve_L2", 0], found[None, "Layer[1]/BlendingMode", 0]
    assert curve is not None and [(k.frame, k.value) for k in curve.keys] == [
        (0, 0),
        (0.5, 0.8),
        (1, 1),
    ]
    assert curve.is_curve and first is not None and first.value == 10


def test_a_blend_is_refused_as_flame_does_not_take_its_setup(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    node = install(monkeypatch, BLEND, extension="blend_node")
    env = write_own(rig, {OPACITY: {"value": 40}})
    assert env["errorCode"] == "PRECONDITION_UNMET" and "adds an empty layer" in env["error"]
    assert (rig.records(), node.loads) == ([], 0)


def test_only_the_lines_asked_for_change(rig: Rig, blend: Tracer) -> None:
    assert write_own(rig, {MODE: {"value": 11}})["ok"] is True
    pairs = zip(BLEND.split("\n"), blend.text.split("\n"), strict=True)
    assert [(a, b) for a, b in pairs if a != b] == [("\tBlendingMode 10", "\tBlendingMode 11")]


def test_the_opacity_takes_keys_and_a_scale(rig: Rig, blend: Tracer) -> None:
    asked = {OPACITY: {"keys": [[1, 0], [10, 100]]}, "LayerOpacity_2": {"scale": 0.5}}
    assert write_own(rig, asked)["ok"] is True
    assert "Value 50" in blend.text


@pytest.mark.parametrize(
    ("channels", "said"),
    [
        ({"FrontCurve_L1": {"value": 1}}, "colour curve"),
        ({OPACITY: POINTS}, "not a colour curve"),
        ({OPACITY: POINTS}, "the curves are 'FrontCurve_L1', "),
        ({"layeropacity1": {"value": 1}}, f"did you mean '{OPACITY}'"),
        ({"BlendingMode": {"value": 1}}, f" or '{MODE}'?"),
        ({MODE: {"keys": [[1, 2]]}}, "one value"),
        ({MODE: {"value": 1.5}}, "whole number"),
        ({"Layer[1]/HiddenFlag": {"value": 2}}, "0 or 1"),
        ({"Layer[3]/BlendingMode": {"value": 1}}, "there is no"),
        ({"Layer[1]/LayerId": {"value": 1}}, "there is no"),
        ({MODE: {"value": 10}}, "nothing to change"),
        ({OPACITY: {"value": True}}, "number"),
    ],
)
def test_what_a_blend_does_not_take_is_refused(
    rig: Rig, blend: Tracer, channels: Any, said: str
) -> None:
    env = write_own(rig, channels)
    assert env["errorCode"] == "PRECONDITION_UNMET" and said in env["error"], env["error"]
    assert (rig.records(), blend.loads) == ([], 0)


def test_every_problem_is_named_and_what_is_there_listed(rig: Rig, blend: Tracer) -> None:
    env = write_own(rig, {"nope": {"value": 1}, OPACITY: POINTS, "Layer[9]/OpType": {"value": 1}})
    assert all(name in env["error"] for name in ("nope", OPACITY, "Layer[9]/OpType"))
    assert MODE in env["result"]["settings"] and OPACITY in env["result"]["channelNames"]


def test_a_line_form_without_channels_says_what_is_missing(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(monkeypatch, "LayerNo 2\n", extension="layer_node")
    env = write_own(rig, {"nope": {"value": 1}})
    assert env["errorCode"] == "PRECONDITION_UNMET" and "no channel 'nope'" in env["error"]


def test_a_switch_of_a_layer_takes_true(rig: Rig, blend: Tracer) -> None:
    assert write_own(rig, {"Layer[1]/HiddenFlag": {"value": True}})["ok"] is True
    assert blend.text.count("HiddenFlag 1") == 1


def test_a_setting_flame_did_not_take_is_told(rig: Rig, blend: Tracer) -> None:
    blend.on_load = lambda text: text.replace("BlendingMode 11", "BlendingMode 10")
    env = write_own(rig, {MODE: {"value": 11}})
    assert env["errorCode"] == "FLAME_API_ERROR" and list(env["result"]["mismatched"]) == [MODE]


def test_a_line_changed_beside_is_reported(rig: Rig, blend: Tracer) -> None:
    blend.on_load = lambda text: text.replace("OpType 7", "OpType 2")
    env = write_own(rig, {MODE: {"value": 11}})
    assert env["ok"] is True
    assert [row["file"] for row in env["result"]["otherFilesChanged"]] == ["blend_node"]


def test_the_settings_and_curves_of_a_blend_are_read(rig: Rig, blend: Tracer) -> None:
    args = {"target": OWN, "settings": True, "names": ["FrontCurve_L1", "Layer[[]1]/*", "Layer*"]}
    result = rig.do("node.read_channels", args)["result"]
    assert {"file": "blend_node", "place": MODE, "value": 10} in result["settings"]
    [curve] = [row for row in result["channels"] if row["name"] == "FrontCurve_L1"]
    assert curve["isCurve"] is True


# --- a Render


def test_a_render_asks_which_file(rig: Rig, render: Tracer) -> None:
    env = write_own(rig, {"State/StepFrame": {"value": 2}})
    assert env["errorCode"] == "PRECONDITION_UNMET" and "`file`" in env["error"]
    assert env["result"]["files"] == ["lut_node", "output_node", "resize_node"]
    env = write_own(rig, {"State/StepFrame": {"value": 2}}, file="resize")
    assert env["errorCode"] == "PRECONDITION_UNMET" and "'resize'" in env["error"]


@pytest.mark.parametrize(
    ("file", "place", "value"),
    [
        ("output_node", "State/StepFrame", 2),
        ("lut_node", "State/LogLinTargetPixelFormat", 137),
        ("resize_node", "State/ResizeChannels/Channel:Scaling/x", 50),
    ],
)
def test_each_file_of_a_render_is_written_through_the_first(
    rig: Rig, render: Tracer, file: str, place: str, value: int
) -> None:
    env = write_own(rig, {place: {"value": value}}, file=file)
    assert env["ok"] is True, env
    assert render.loaded == ["setup.output_node"] and env["result"]["file"] == file
    assert env["result"]["channels"][place]["after"]["value"] == value


def test_the_settings_of_every_file_of_a_render_are_read(rig: Rig, render: Tracer) -> None:
    result = rig.do("node.read_channels", {"target": OWN, "settings": True})["result"]
    assert {row["file"] for row in result["settings"]} == {*RENDER}


def test_a_file_is_refused_where_there_is_no_choice(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, blend: Tracer
) -> None:
    assert write_own(rig, {MODE: {"value": 11}}, file="blend_node")["ok"] is True
    clip = install(monkeypatch, RENDER["output_node"], extension="clip_node")
    clip.beside["resize_node"] = lambda _saves: RENDER["resize_node"]
    env = write_own(rig, {"State/StepFrame": {"value": 2}}, file="clip_node")
    assert env["errorCode"] == "PRECONDITION_UNMET" and clip.loads == 0


def test_a_file_with_an_inner_node_is_refused(rig: Rig, blend: Tracer) -> None:
    target = {"kind": "action_node", "node": OWN, "name": "axis1"}
    args = {"target": target, "channels": {"position/x": {"value": 1}}, "file": "mask"}
    env = rig.do("node.write_channels", args)
    assert env["errorCode"] == "INVALID_ARGS" and "file" in env["error"]


# --- the line form of a Resize & Crop repeats its channels


def test_the_line_form_of_a_resize_is_not_reported(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    node = install(monkeypatch, RENDER["resize_node"], extension="resize_node")

    def lines(_saves: int) -> str:
        return (
            f"ResizeType {node.loads}\nChannel Scaling/x\n\tExtrapolation constant\n"
            f"\tValue {node.loads}\n\tEnd\n"
        )

    node.beside["resize"] = lambda saves: lines(saves).replace(f"Type {node.loads}", "Type 1")
    env = write_own(rig, {"Scaling/x": {"value": 50}})
    assert env["ok"] is True and env["result"]["otherFilesChanged"] == [], env
    assert env["degraded"] == []
    node.beside["resize"] = lines
    env = write_own(rig, {"State/ResizeType": {"value": 2}})
    assert env["result"]["otherFilesNotCompared"] == ["resize"] and env["degraded"] == []


def test_the_handles_of_a_point_are_those_of_flame() -> None:
    changes, _problems = setup_write.read_changes({"BackCurve_L1": {"points": [[0, 1], [1, 0]]}})
    assert setup_lines.edit(BLEND, changes) == BLEND
