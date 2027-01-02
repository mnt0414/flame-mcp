"""Tests `action.write_shape` through the real Runtime over the fake Flame tree. The run it shares
with `node.write_channels` is tested in test_node_write_channels.py."""

from __future__ import annotations

from typing import Any

import pytest

from flame_mcp.setup_shapes import read_mask
from journal_test_helpers import BG1, Rig, make_rig
from rig_fixtures import rig_fixture
from saved_setup_helpers import Tracer, install, leftovers
from setup_text_helpers import SQUARE, gmask, line_channel, mask_text
from test_setup_shape_write import DRAWN, EMPTY, MOVED, MOVED_POINTS, RECT, RECT_POINTS

SHAPE = "action.write_shape"
TARGET = {
    "kind": "action_node",
    "node": {"kind": "node", "batch": BG1, "name": "action1"},
    "name": "gmask1",
}
FRAME = {"width": 1920, "height": 1080}
"""The frame of the fake setups (setup_text_helpers.mask_text)."""
NO_FRAME = EMPTY.replace("FrameWidth 1920\nFrameHeight 1080\n", "")

rig = rig_fixture(make_rig)


@pytest.fixture
def tracer(monkeypatch: pytest.MonkeyPatch, rig: Rig) -> Tracer:
    action = next(n for n in rig.handles["bg1"].nodes if n.name.get_value() == "action1")
    action.nodes.append(type(action.nodes[0])("gmask1"))
    return install(monkeypatch, EMPTY)


def write(rig: Rig, **args: Any) -> dict[str, Any]:
    """With the frame size of the fake setups; frame_size=None leaves it out."""
    sent = {"target": TARGET, "frame_size": FRAME, **args}
    env = rig.do(SHAPE, {key: value for key, value in sent.items() if value is not None})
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
        {"op": SHAPE, "args": {"target": TARGET, "points": RECT, "frame_size": FRAME}},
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


def refused_untouched(rig: Rig, tracer: Tracer, env: dict[str, Any]) -> None:
    assert env["errorCode"] == "PRECONDITION_UNMET", env
    assert env["result"]["ran"] is False
    assert (rig.records(), tracer.loads, leftovers()) == ([], 0, [])


def test_a_tracer_is_not_written_without_frame_size(rig: Rig, tracer: Tracer) -> None:
    env = write(rig, points=RECT, frame_size=None)
    refused_untouched(rig, tracer, env)
    assert env["result"]["frameSize"] == FRAME
    assert "give frame_size" in env["error"] and "1920 x 1080" in env["error"]


@pytest.mark.parametrize("extension", ["mask", "action"])
@pytest.mark.parametrize("size", [{"width": 1280, "height": 1080}, {"width": 1920, "height": 720}])
def test_a_frame_size_that_is_not_the_nodes_frame_is_refused(
    rig: Rig, tracer: Tracer, extension: str, size: dict[str, int]
) -> None:
    """A Tracer with points in a mask, and an Action, which has a resolution of its own."""
    tracer.extension = extension
    tracer.text = DRAWN if extension == "mask" else EMPTY
    env = write(rig, points=RECT, frame_size=size, overwrite=True)
    refused_untouched(rig, tracer, env)
    assert env["result"]["frameSize"] == FRAME
    said = f"frame_size is {size['width']} x {size['height']} but the frame of the node is 1920 x"
    assert said in env["error"]


@pytest.mark.parametrize(
    ("size", "ratio"),
    [
        ({"width": 2400, "height": 1350}, "1.777777791"),
        ({"width": 1080, "height": 1920}, "0.562500000"),
        ({"width": 2048, "height": 858}, "2.386946440"),
    ],
)
def test_a_tracer_without_points_gets_the_frame_of_the_picture(
    rig: Rig, tracer: Tracer, size: dict[str, int], ratio: str
) -> None:
    env = write(rig, points=RECT, frame_size=size)
    assert env["ok"] is True and env["degraded"] == [], env
    assert (env["result"]["frameSize"], tracer.loads) == (size, 1)
    header = tracer.text.split("\nNode ")[0].splitlines()
    for line in (f"FrameWidth {size['width']}", f"FrameHeight {size['height']}"):
        assert header.count(line) == 1
    assert header.count(f"FrameAspectRatio {ratio}") == 1
    assert f"Value {int(1483.637695312 * size['height'] / 1080)}." in tracer.text  # the camera
    assert read_mask(tracer.text, "gmask1").current == RECT_POINTS


@pytest.mark.parametrize(
    ("line", "kept"),
    [
        ("FrameWidth 1080", "FrameWidth 1920"),
        ("FrameAspectRatio 0.562500000", "FrameAspectRatio 1.777777791"),
    ],
)
def test_a_frame_that_flame_did_not_take_is_an_error(
    rig: Rig, tracer: Tracer, line: str, kept: str
) -> None:
    tracer.on_load = lambda text: text.replace(line, kept)
    env = write(rig, points=RECT, frame_size={"width": 1080, "height": 1920})
    assert env["errorCode"] == "FLAME_API_ERROR" and "frame" in env["result"]["mismatched"], env


def test_a_tracer_with_an_animated_camera_keeps_its_frame(rig: Rig, tracer: Tracer) -> None:
    near = line_channel("near", 1)
    tracer.text = tracer.text.replace(near, line_channel("near", 1, [(1, 1), (5, 2)]))
    env = write(rig, points=RECT, frame_size={"width": 2400, "height": 1350})
    refused_untouched(rig, tracer, env)
    assert "a camera of the saved setup" in env["error"]


@pytest.mark.parametrize("keyed", [False, True])
def test_points_in_another_mask_keep_the_frame(rig: Rig, tracer: Tracer, keyed: bool) -> None:
    """Also points that only the keyed shapes have."""
    other = gmask("gmask2", points=[], shapes={1: SQUARE}) if keyed else gmask("gmask2")
    tracer.text = mask_text(gmask("gmask1", points=[]), other)
    env = write(rig, points=RECT, frame_size={"width": 2400, "height": 1350})
    refused_untouched(rig, tracer, env)


def test_an_action_is_written_without_frame_size(rig: Rig, tracer: Tracer) -> None:
    tracer.extension = "action"
    env = write(rig, points=RECT, frame_size=None)
    assert env["ok"] is True and env["result"]["frameSize"] == FRAME, env


def test_the_frame_size_is_in_the_result_and_a_decimal_header_is_the_same_number(
    rig: Rig, tracer: Tracer
) -> None:
    tracer.text = EMPTY.replace("FrameWidth 1920", "FrameWidth 1920.000000").replace(
        "FrameHeight 1080", "FrameHeight 1080.000000"
    )
    env = write(rig, points=RECT)
    assert env["ok"] is True and env["result"]["frameSize"] == FRAME, env


@pytest.mark.parametrize(
    ("extension", "size"), [("mask", None), ("mask", FRAME), ("action", FRAME)]
)
def test_an_unreadable_frame_is_refused_when_it_has_to_be_compared(
    rig: Rig, tracer: Tracer, extension: str, size: dict[str, int] | None
) -> None:
    tracer.extension, tracer.text = extension, NO_FRAME
    env = write(rig, points=RECT, frame_size=size)
    refused_untouched(rig, tracer, env)
    assert "cannot be read from its setup" in env["error"]


def test_an_action_without_frame_size_does_not_need_a_readable_frame(
    rig: Rig, tracer: Tracer
) -> None:
    tracer.extension, tracer.text = "action", NO_FRAME
    assert write(rig, points=RECT, frame_size=None)["ok"] is True


@pytest.mark.parametrize(
    "size",
    [
        {"width": True, "height": 1080},
        {"width": 1920.0, "height": 1080},
        {"width": "1920", "height": 1080},
        {"width": 0, "height": 1080},
        {"width": 1920, "height": -1},
        {"width": 100_001, "height": 1080},
        {"width": 10**400, "height": 1},
        {"width": 1920},
        {"width": 1920, "height": 1080, "depth": 1},
        {},
    ],
)
def test_a_badly_formed_frame_size_never_reaches_flame(
    rig: Rig, tracer: Tracer, size: dict[str, Any]
) -> None:
    env = write(rig, points=RECT, frame_size=size)
    assert env["errorCode"] == "INVALID_ARGS" and "frame_size" in env["error"], env
    assert rig.exec.calls == []


def test_a_plan_is_refused_the_same_way_without_frame_size(rig: Rig, tracer: Tracer) -> None:
    env = rig.do("plan.run", {"steps": [{"op": SHAPE, "args": {"target": TARGET, "points": RECT}}]})
    assert env["ok"] is False and "give frame_size" in str(env), env
    assert tracer.loads == 0 and read_mask(tracer.text, "gmask1").current == ()


def test_a_plan_can_take_the_frame_size_from_the_step_that_read_it(
    rig: Rig, tracer: Tracer
) -> None:
    first = {"target": TARGET, "points": RECT, "frame_size": {"width": 1920, "height": 1080}}
    moved = [{**point, "x": point["x"] + 10} for point in RECT]
    size = "{{ steps.r.result.frameSize }}"
    second = {"target": TARGET, "points": moved, "frame_size": size, "overwrite": True}
    steps = [
        {"op": SHAPE, "args": first},
        {"id": "r", "op": "action.read_shape", "args": {"target": TARGET}},
        {"op": SHAPE, "args": second},
    ]
    env = rig.do("plan.run", {"steps": steps})
    assert env["ok"] is True, env
    assert tracer.loads == 2
    assert read_mask(tracer.text, "gmask1").current[0][2] == moved[0]["x"]


def test_a_plan_keeps_the_steps_before_the_refused_one(rig: Rig, tracer: Tracer) -> None:
    good = {"target": TARGET, "points": RECT, "frame_size": {"width": 1920, "height": 1080}}
    bad = {"target": TARGET, "points": RECT, "overwrite": True}
    steps = [{"op": SHAPE, "args": good}, {"op": SHAPE, "args": bad}]
    env = rig.do("plan.run", {"steps": steps})
    assert env["ok"] is False and env["result"]["stoppedAt"] == 1, env
    assert tracer.loads == 1 and "give frame_size" in str(env)


def keyed(*shapes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"frame": 10 * n + 1, "points": points} for n, points in enumerate(shapes)]


def shifted(x: float) -> list[dict[str, Any]]:
    return [{**point, "x": point["x"] + x} for point in RECT]


def test_shape_keys_that_are_one_shape_in_motion_are_written_and_pointed_out(
    rig: Rig, tracer: Tracer
) -> None:
    env = write(rig, shapes=keyed(RECT, shifted(40), shifted(80)))
    assert env["ok"] is True, env
    assert env["result"]["after"]["shapeFrames"] == [1, 11, 21]
    assert env["result"]["fit"] == {
        "maxError": 0.0,
        "betweenKeys": {"maxDifference": 0.0, "frame": 2},
    }
    [note] = env["degraded"]
    assert "action.create_mask" in note and "3 keyed shapes" in note and "1.5 px" in note


def test_shape_keys_that_are_all_the_same_are_pointed_out(rig: Rig, tracer: Tracer) -> None:
    env = write(rig, shapes=keyed(RECT, RECT, RECT))
    assert env["ok"] is True and env["result"]["fit"]["maxError"] == 0.0, env
    [note] = env["degraded"]
    assert "the same" in note and "points" in note and "create_mask" not in note


@pytest.mark.parametrize(
    "shapes",
    [
        keyed(RECT, shifted(40)),
        keyed(RECT, shifted(40), [{**RECT[0], "x": -90}, *RECT[1:]]),
        keyed(*[[{"x": 5, "y": 5}] * 4] * 3),
    ],
    ids=["two shapes", "a shape that changes", "one place"],
)
def test_other_shape_keys_are_written_without_a_note(
    rig: Rig, tracer: Tracer, shapes: list[dict[str, Any]]
) -> None:
    env = write(rig, shapes=shapes)
    assert env["ok"] is True and env["degraded"] == [] and "fit" not in env["result"], env


def test_a_write_that_failed_has_no_note_about_the_shape_keys(rig: Rig, tracer: Tracer) -> None:
    tracer.on_load = lambda text: text.replace("PointData 20.5", "PointData 21.5")
    env = write(rig, shapes=keyed(RECT, shifted(40), shifted(80)))
    assert env["errorCode"] == "FLAME_API_ERROR" and "fit" not in env["result"], env


def test_a_shape_key_that_shrinks_to_a_place_has_no_note(rig: Rig, tracer: Tracer) -> None:
    env = write(rig, shapes=keyed(RECT, [{"x": 5, "y": 5}] * 4, RECT))
    assert env["ok"] is True and env["degraded"] == [] and "fit" not in env["result"], env
