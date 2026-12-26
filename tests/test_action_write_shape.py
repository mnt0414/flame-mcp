"""Tests `action.write_shape` through the real Runtime over the fake Flame tree. The run it shares
with `node.write_channels` is tested in test_node_write_channels.py."""

from __future__ import annotations

from typing import Any

import pytest

from flame_mcp.setup_shapes import read_mask
from journal_test_helpers import BG1, Rig, make_rig
from rig_fixtures import rig_fixture
from saved_setup_helpers import Tracer, install, leftovers
from test_setup_shape_write import DRAWN, EMPTY, MOVED, MOVED_POINTS, RECT, RECT_POINTS

SHAPE = "action.write_shape"
TARGET = {
    "kind": "action_node",
    "node": {"kind": "node", "batch": BG1, "name": "action1"},
    "name": "gmask1",
}

rig = rig_fixture(make_rig)


@pytest.fixture
def tracer(monkeypatch: pytest.MonkeyPatch, rig: Rig) -> Tracer:
    action = next(n for n in rig.handles["bg1"].nodes if n.name.get_value() == "action1")
    action.nodes.append(type(action.nodes[0])("gmask1"))
    return install(monkeypatch, EMPTY)


def write(rig: Rig, **args: Any) -> dict[str, Any]:
    env = rig.do(SHAPE, {"target": TARGET, **args})
    assert isinstance(env, dict)
    return env


def test_the_points_are_written_and_read_back(rig: Rig, tracer: Tracer) -> None:
    env = write(rig, points=RECT)
    assert env["ok"] is True, env
    assert read_mask(tracer.text, "gmask1").current == RECT_POINTS
    result = env["result"]
    assert (result["before"], result["after"]) == (
        {"pointCount": 0, "shapeFrames": [], "gradientPoints": 0},
        {"pointCount": 4, "shapeFrames": [], "gradientPoints": 0},
    )
    assert (result["file"], result["inner"]) == ("mask", "gmask1")
    assert (result["mismatched"], result["normalized"], result["otherDifferences"]) == ({}, [], [])
    assert result["otherFilesChanged"] == [] and env["degraded"] == [] and leftovers() == []
    assert [r["type"] for r in rig.records()] == ["checkpoint", "intent", "outcome"]


def test_keyed_shapes_are_written_and_read_shape_returns_them(rig: Rig, tracer: Tracer) -> None:
    shapes = [{"frame": 1, "points": RECT}, {"frame": 41, "points": MOVED}]
    env = write(rig, shapes=shapes)
    assert env["ok"] is True, env
    after = {"pointCount": 4, "shapeFrames": [1, 41], "gradientPoints": 0}
    assert env["result"]["after"] == after
    read = rig.do("action.read_shape", {"target": TARGET, "keyed_shapes": True})["result"]
    got = [[(p["x"], p["y"]) for p in shape["points"]] for shape in read["shapes"]]
    assert got == [[p[2:4] for p in RECT_POINTS], [p[2:4] for p in MOVED_POINTS]]
    write(rig, points=RECT, overwrite=True)
    env = write(rig, shapes=read["shapes"], overwrite=True)
    assert env["ok"] is True and env["result"]["after"] == after


def test_the_gradient_read_shape_returns_can_be_written_back(rig: Rig, tracer: Tracer) -> None:
    soft = [{"at": 1.5, "width": 12.5}]
    assert write(rig, points=RECT, gradient=soft)["ok"] is True
    read = rig.do("action.read_shape", {"target": TARGET})["result"]
    assert (read["gradient"], read["gradientFrames"]) == (soft, [])


def test_the_mask_of_an_action_is_written(rig: Rig, tracer: Tracer) -> None:
    tracer.extension = "action"
    env = write(rig, points=RECT)
    assert env["ok"] is True and env["result"]["file"] == "action", env
    assert read_mask(tracer.text, "gmask1").current == RECT_POINTS


def test_an_inner_node_that_is_not_a_mask_is_refused(rig: Rig, tracer: Tracer) -> None:
    env = rig.do(SHAPE, {"target": {**TARGET, "name": "axis1"}, "points": RECT})
    assert env["errorCode"] == "PRECONDITION_UNMET" and "no GMask named" in env["error"]


def test_bad_arguments_never_reach_flame(rig: Rig, tracer: Tracer) -> None:
    env = write(rig, points=RECT[:1])
    assert env["errorCode"] == "INVALID_ARGS" and rig.exec.calls == []


def test_a_mask_with_points_is_refused_before_the_checkpoint(rig: Rig, tracer: Tracer) -> None:
    tracer.text = DRAWN
    env = write(rig, points=RECT)
    assert env["errorCode"] == "PRECONDITION_UNMET" and "overwrite=true" in env["error"]
    assert (rig.records(), tracer.loads, leftovers()) == ([], 0, [])
    assert write(rig, points=RECT, overwrite=True)["ok"] is True


def test_points_flame_did_not_take_are_an_error_that_can_be_reverted(
    rig: Rig, tracer: Tracer
) -> None:
    tracer.on_load = lambda text: text.replace("PointData 20.5", "PointData 21.5", 1)
    env = write(rig, points=RECT)
    assert env["errorCode"] == "FLAME_API_ERROR" and "point 1 is" in env["error"], env
    assert list(env["result"]["mismatched"]) == ["points"] and "revert" in env["journal"]


def test_what_else_the_load_changes_is_reported(rig: Rig, tracer: Tracer) -> None:
    tracer.on_load = lambda text: text.replace("CurrentShape", "Extra 1\n\t\tCurrentShape", 1)
    env = write(rig, points=RECT)
    assert env["ok"] is True, env
    [entry] = env["result"]["otherFilesChanged"]
    assert entry["hunks"][0]["after"] == ["Extra 1"]
    assert "result.otherFilesChanged" in env["degraded"][0]


def test_a_change_made_in_flame_meanwhile_is_not_overwritten(rig: Rig, tracer: Tracer) -> None:
    def artist(state: Tracer) -> None:
        if state.saves == 3:
            state.text = DRAWN

    tracer.on_save = artist
    env = write(rig, points=RECT)
    assert env["errorCode"] == "CONFLICT" and tracer.loads == 0 and tracer.text == DRAWN
    out = rig.do("journal.revert", {"group": env["journal"]["group"]})
    assert out["errorCode"] == "PRECONDITION_UNMET"


def test_a_plan_writes_a_mask_and_its_movement_under_one_checkpoint(
    rig: Rig, tracer: Tracer
) -> None:
    keys = {"position/x": {"keys": [[1, 0], [48, 90]]}}
    steps = [
        {"op": SHAPE, "args": {"target": TARGET, "points": RECT}},
        {
            "op": "node.write_channels",
            "args": {"target": {**TARGET, "name": "axis1"}, "channels": keys},
        },
    ]
    env = rig.do("plan.run", {"steps": steps})
    assert env["ok"] is True, env
    assert read_mask(tracer.text, "gmask1").current == RECT_POINTS
    assert tracer.value("position/x") == [(1, 0), (48, 90)]
    assert [r["type"] for r in rig.records()].count("checkpoint") == 1
