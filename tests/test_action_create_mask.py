"""Tests `action.create_mask` through the real Runtime over the fake Flame tree: the mask and its
Axis are made, written through the saved setup and read back. The edit of the points is tested in
test_setup_shape_write.py, the split into a shape and its motion in test_mask_motion.py."""

from __future__ import annotations

from typing import Any

import pytest

from fake_media_tree import FakeAttr, PyActionNode, PyCoNode
from flame_mcp import setup_shape_write, setup_write
from flame_mcp.ops import action_create_mask
from flame_mcp.setup_channels import SetupFormatError
from flame_mcp.setup_shapes import read_mask
from journal_test_helpers import BG1, Rig, make_rig
from rig_fixtures import rig_fixture
from saved_setup_helpers import Tracer, install, leftovers
from setup_text_helpers import axis, camera, gmask, line_channel, mask_text
from test_setup_shape_write import RECT

CREATE = "action.create_mask"
NODE = {"kind": "node", "batch": BG1, "name": "action1"}
FRAME = {"width": 1920, "height": 1080}
CENTRE = (-10.0, 5.25)
"""The mean of the points of RECT."""
AXIS_CHANNELS = (
    ("position/x", 0),
    ("position/y", 0),
    ("rotation/z", 0),
    ("scaling/x", 100),
    ("scaling/y", 100),
)

rig = rig_fixture(make_rig)


def action_node(rig: Rig) -> PyActionNode:
    found = next(n for n in rig.handles["bg1"].nodes if n.name.get_value() == "action1")
    assert isinstance(found, PyActionNode)
    return found


def inner_names(rig: Rig) -> list[str]:
    return [str(n.name.get_value()) for n in action_node(rig).nodes]


def flame_mask(name: str) -> str:
    """A GMask without points, with the lines of its own that Flame writes around them."""
    text = gmask(name, points=())
    text = text.replace("\t\tCurrentShape", "\t\tDegreeAngles no\n\t\tCurrentShape", 1)
    return text.replace("\t\tChannel shape", "\t\tClosure 0\n\t\tChannel shape", 1)


def setup_of(rig: Rig) -> str:
    """The saved setup of the inner GMasks and Axes, as the fake tree has them now."""
    nodes = []
    for node in action_node(rig).nodes:
        name = str(node.name.get_value())
        if node.type == "GMask":
            nodes.append(flame_mask(name))
        elif node.type == "Axis":
            nodes.append(axis(name, [line_channel(c, v) for c, v in AXIS_CHANNELS]))
    return mask_text(camera(), *nodes)


class Made:
    """What `create_node('GMask')` does beyond adding the mask, and the setup that follows."""

    def __init__(self, tracer: Tracer) -> None:
        self.tracer = tracer
        self.under: PyCoNode | None = None
        """The Surface the new Axis is linked under."""
        self.axes = 1
        self.nothing = False
        self.stale = False
        """A mask was made and the setup text does not hold it yet."""


@pytest.fixture
def made(monkeypatch: pytest.MonkeyPatch, rig: Rig) -> Made:
    tracer = install(monkeypatch, mask_text(camera()))
    state = Made(tracer)

    def create(self: PyActionNode, node_type: str) -> PyCoNode:
        mask = PyCoNode(self._unique("gmask"), "GMask")
        if state.nothing:
            return mask
        for _ in range(state.axes):
            new = PyCoNode(self._unique("axis"), "Axis")
            self.nodes.append(new)
            self.connect_nodes(new, mask, "Default")
            if state.under is not None:
                self.connect_nodes(state.under, new, "Default")
        self.nodes.append(mask)
        state.stale = True
        return mask

    def saved(current: Tracer) -> None:
        if state.stale:
            current.text = setup_of(rig)
            state.stale = False

    monkeypatch.setattr(PyActionNode, "create_node", create)
    tracer.on_save = saved
    return state


def create(rig: Rig, **args: Any) -> dict[str, Any]:
    """With the frame size of the fake setups; frame_size=None leaves it out."""
    sent = {"target": NODE, "frame_size": FRAME, **args}
    env = rig.do(CREATE, {key: value for key, value in sent.items() if value is not None})
    assert isinstance(env, dict)
    return env


def shifted(x: float) -> list[dict[str, Any]]:
    return [{**point, "x": point["x"] + x} for point in RECT]


def keyed(*shapes: list[dict[str, Any]], step: int = 10) -> list[dict[str, Any]]:
    return [{"frame": 1 + step * n, "points": points} for n, points in enumerate(shapes)]


def value(made: Made, name: str, channel: str) -> Any:
    found = setup_write.by_place(made.tracer.text)[name, channel, 0]
    assert found is not None
    return [(k.frame, k.value) for k in found.keys] or found.value


def refused_before_anything(rig: Rig, made: Made, env: dict[str, Any], code: str) -> None:
    assert env["errorCode"] == code, env
    assert env["result"]["ran"] is False
    assert (rig.records(), made.tracer.loads, leftovers()) == ([], 0, [])
    assert inner_names(rig) == ["axis1", "Default"]


def test_a_still_mask_is_made_around_its_pivot_and_the_axis_holds_the_place(
    rig: Rig, made: Made
) -> None:
    env = create(rig, points=RECT, name="m1")
    assert env["ok"] is True, env
    result = env["result"]
    assert result["created"] == {"mask": "m1", "axis": "axis2"}
    assert inner_names(rig) == ["axis1", "Default", "axis2", "m1"]
    points = read_mask(made.tracer.text, "m1").current
    assert [p[2:4] for p in points] == [(p["x"] - CENTRE[0], p["y"] - CENTRE[1]) for p in RECT]
    assert (value(made, "axis2", "position/x"), value(made, "axis2", "position/y")) == CENTRE
    assert value(made, "axis2", "scaling/x") == 100 and value(made, "axis2", "rotation/z") == 0
    assert result["pivot"] == {"x": CENTRE[0], "y": CENTRE[1]}
    assert result["shape"] == {"pointCount": 4, "gradientPoints": 0}
    assert result["motion"] == {"keyCount": 0}
    assert result["links"] == [{"parent": "axis2", "child": "m1", "linkType": "default"}]
    assert (result["mismatched"], result["otherDifferences"], result["unlinked"]) == ({}, [], [])
    assert result["file"] == "mask" and result["frameSize"] == FRAME and "fit" not in result
    assert env["degraded"] == [] and leftovers() == [] and made.tracer.loads == 1
    assert [r["type"] for r in rig.records()] == ["checkpoint", "intent", "outcome"]


def test_motion_is_keyed_on_the_axis_and_still_channels_are_constants(rig: Rig, made: Made) -> None:
    motion = [{"frame": 41, "dx": 90, "rotation": 30, "scale": 1.5}, {"frame": 1}]
    env = create(rig, points=RECT, motion=motion, pivot={"x": 100, "y": 50})
    assert env["ok"] is True, env
    x, y = 100, 50
    assert value(made, "axis2", "position/x") == [(1, x), (41, x + 90)]
    assert value(made, "axis2", "position/y") == y
    sigma = action_create_mask.AXIS_ROTATION_SIGN
    assert value(made, "axis2", "rotation/z") == [(1, 0), (41, sigma * 30)]
    assert value(made, "axis2", "scaling/x") == [(1, 100), (41, 150)]
    assert value(made, "axis2", "scaling/y") == [(1, 100), (41, 150)]
    assert env["result"]["motion"] == {"keyCount": 2, "firstFrame": 1, "lastFrame": 41}
    points = read_mask(made.tracer.text, "gmask1").current
    assert points[0][2:4] == (RECT[0]["x"] - x, RECT[0]["y"] - y)


def test_keyed_shapes_become_one_shape_and_the_keys_of_the_axis(rig: Rig, made: Made) -> None:
    env = create(rig, shapes=keyed(RECT, shifted(40), shifted(80)), name="m1")
    assert env["ok"] is True, env
    assert read_mask(made.tracer.text, "m1").shapes == ()
    assert value(made, "axis2", "position/x") == [
        (1, CENTRE[0]),
        (11, CENTRE[0] + 40),
        (21, CENTRE[0] + 80),
    ]
    assert env["result"]["fit"] == {
        "maxError": 0.0,
        "worst": [],
        "betweenKeys": {"maxDifference": 0.0, "frame": 2},
    }
    assert env["degraded"] == []


def test_a_difference_between_keys_is_told_and_does_not_refuse(rig: Rig, made: Made) -> None:
    turned = [
        {"x": -y, "y": x} for x, y in ((p["x"] - CENTRE[0], p["y"] - CENTRE[1]) for p in RECT)
    ]
    around = [{"x": p["x"] - CENTRE[0], "y": p["y"] - CENTRE[1]} for p in RECT]
    env = create(rig, shapes=keyed(around, turned))
    assert env["ok"] is True, env
    assert env["result"]["fit"]["betweenKeys"]["maxDifference"] > 1.5
    [note] = env["degraded"]
    assert "betweenKeys" in note


def test_shapes_that_are_not_one_shape_in_motion_are_refused(rig: Rig, made: Made) -> None:
    other = [{**RECT[0], "x": -90}, *RECT[1:]]
    env = create(rig, shapes=keyed(RECT, shifted(40), other))
    refused_before_anything(rig, made, env, "PRECONDITION_UNMET")
    assert rig.exec.calls == []
    fit = env["result"]["fit"]
    assert fit["maxError"] > 1.5 and fit["worst"][0]["frame"] == 21
    assert all(row["error"] > 1.5 for row in fit["worst"])


def test_max_error_can_be_raised(rig: Rig, made: Made) -> None:
    other = [{**RECT[0], "x": -33}, *RECT[1:]]
    env = create(rig, shapes=keyed(RECT, other), max_error=50)
    assert env["ok"] is True, env


@pytest.mark.parametrize(
    ("args", "said"),
    [
        ({}, "points and shapes"),
        ({"points": RECT, "shapes": keyed(RECT)}, "points and shapes"),
        ({"shapes": keyed(RECT), "motion": [{"frame": 1}]}, "motion"),
        ({"points": RECT, "motion": []}, "motion"),
        ({"points": RECT, "motion": [{"dx": 1}]}, "motion[0]"),
        ({"points": RECT, "motion": [{"frame": 1, "turn": 2}]}, "motion[0]"),
        ({"points": RECT, "motion": [{"frame": 1, "scale": 0}]}, "scale"),
        ({"points": RECT, "motion": [{"frame": 1, "scale": -1}]}, "scale"),
        ({"points": RECT, "motion": [{"frame": 1}, {"frame": 1}]}, "frame 1"),
        ({"shapes": [*keyed(RECT), *keyed(RECT)]}, "frame 1"),
        ({"shapes": keyed(RECT, RECT[:3])}, "same number"),
        ({"shapes": keyed([{"x": 5, "y": 5}] * 4)}, "one place"),
        ({"shapes": keyed(RECT, [{"x": 5, "y": 5}] * 4)}, "frame 11"),
        ({"points": RECT, "pivot": {"x": 1}}, "pivot"),
        ({"points": RECT, "max_error": -1}, "max_error"),
        ({"points": RECT, "name": "m\u00e9"}, "ASCII"),
        ({"points": RECT, "frame_size": {"width": 0, "height": 1}}, "frame_size"),
    ],
)
def test_bad_arguments_never_reach_flame(
    rig: Rig, made: Made, args: dict[str, Any], said: str
) -> None:
    env = create(rig, **args)
    assert env["errorCode"] == "INVALID_ARGS" and said in env["error"], env
    assert rig.exec.calls == []


def test_more_than_a_thousand_keys_are_refused(rig: Rig, made: Made) -> None:
    env = create(rig, points=RECT, motion=[{"frame": n} for n in range(1001)])
    assert env["errorCode"] == "INVALID_ARGS" and "1000" in env["error"], env


def test_many_shapes_are_not_limited_by_their_points_in_all(rig: Rig, made: Made) -> None:
    ring = [{"x": x, "y": y} for x in range(0, 100, 10) for y in (0, 40)]
    env = create(rig, shapes=keyed(*[ring] * 300, step=1))
    assert env["ok"] is True, env


@pytest.mark.parametrize(
    ("args", "said"),
    [
        ({"frame_size": None}, "give frame_size"),
        ({"frame_size": {"width": 1280, "height": 720}, "name": "Default"}, "Default"),
    ],
)
def test_what_the_check_refuses_leaves_no_checkpoint(
    rig: Rig, made: Made, args: dict[str, Any], said: str
) -> None:
    env = create(rig, points=RECT, **args)
    refused_before_anything(rig, made, env, "PRECONDITION_UNMET")
    assert said in env["error"]


def test_a_frame_size_that_does_not_fit_masks_with_points_is_refused(rig: Rig, made: Made) -> None:
    drawn = mask_text(gmask("other"))
    made.tracer.on_save = lambda tracer: setattr(tracer, "text", drawn)
    env = create(rig, points=RECT, frame_size={"width": 1280, "height": 720})
    refused_before_anything(rig, made, env, "PRECONDITION_UNMET")
    assert env["result"]["frameSize"] == FRAME


def test_a_tracer_without_points_gets_the_frame_in_the_same_load(rig: Rig, made: Made) -> None:
    env = create(rig, points=RECT, frame_size={"width": 2400, "height": 1350})
    assert env["ok"] is True, env
    assert env["result"]["frameSize"] == {"width": 2400, "height": 1350}
    assert made.tracer.loads == 1


def test_a_node_that_is_not_an_action_is_refused(rig: Rig, made: Made) -> None:
    target = {**NODE, "name": "blur1"}
    env = create(rig, target=target, points=RECT)
    assert env["errorCode"] == "SELECTOR_TYPE" and rig.records() == [], env


def test_a_node_without_a_setup_of_inner_masks_is_refused(rig: Rig, made: Made) -> None:
    made.tracer.extension = "image"
    env = create(rig, points=RECT)
    assert env["errorCode"] == "SELECTOR_TYPE" and env["result"]["ran"] is False, env
    assert rig.records() == []


def test_the_link_of_the_new_axis_under_a_node_that_was_there_is_cut(
    rig: Rig, made: Made, monkeypatch: pytest.MonkeyPatch
) -> None:
    surface = PyCoNode("surface1", "Surface")
    action_node(rig).nodes.append(surface)
    made.under = surface
    cut: list[str] = []
    original = PyActionNode.disconnect_nodes

    def disconnect(self: PyActionNode, parent: PyCoNode, child: PyCoNode, kind: str) -> bool:
        cut.append(kind)
        return original(self, parent, child, kind)

    monkeypatch.setattr(PyActionNode, "disconnect_nodes", disconnect)
    env = create(rig, points=RECT, name="m1")
    assert env["ok"] is True and cut == ["Default"], env
    assert env["result"]["unlinked"] == [
        {"parent": "surface1", "child": "axis2", "linkType": "default"}
    ]
    new_axis = next(n for n in action_node(rig).nodes if n.name.get_value() == "axis2")
    assert new_axis.parents() == []


def test_nothing_made_is_a_silent_noop(rig: Rig, made: Made) -> None:
    made.nothing = True
    env = create(rig, points=RECT)
    assert env["errorCode"] == "SILENT_NOOP" and made.tracer.loads == 0, env


def failed_after_creation(rig: Rig, env: dict[str, Any]) -> None:
    assert env["errorCode"] == "FLAME_API_ERROR", env
    assert env["error"].startswith("partial:")
    assert env["result"].get("ran") is not False
    assert "revert" in env["journal"]
    assert "Do not call action.create_mask again" in env["hint"]


def test_two_new_axes_are_a_partial_failure(rig: Rig, made: Made) -> None:
    made.axes = 2
    env = create(rig, points=RECT)
    failed_after_creation(rig, env)
    assert env["result"]["created"]["mask"] == "gmask1" and made.tracer.loads == 0


def test_a_rename_that_does_not_stick_is_a_partial_failure(
    rig: Rig, made: Made, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = FakeAttr.set_value

    def refuse(self: FakeAttr, new: Any) -> Any:
        return None if new == "m1" else original(self, new)

    monkeypatch.setattr(FakeAttr, "set_value", refuse)
    env = create(rig, points=RECT, name="m1")
    failed_after_creation(rig, env)
    assert env["result"]["created"] == {"mask": "gmask1", "axis": "axis2"}


def test_a_node_that_changed_before_the_load_is_partial_and_not_conflict(
    rig: Rig, made: Made
) -> None:
    original = made.tracer.on_save
    after_creation = []

    def artist(state: Tracer) -> None:
        original(state)
        if "Node GMask" in state.text and state.loads == 0:
            after_creation.append(state.saves)
            if len(after_creation) == 2:
                state.text += "Extra 1\n"

    made.tracer.on_save = artist
    env = create(rig, points=RECT)
    failed_after_creation(rig, env)
    assert made.tracer.loads == 0
    assert env["result"]["created"] == {"mask": "gmask1", "axis": "axis2"}


def test_a_read_back_that_differs_is_partial_and_can_be_reverted(rig: Rig, made: Made) -> None:
    made.tracer.on_load = lambda text: text.replace("PointData 20", "PointData 21", 1)
    env = create(rig, points=RECT)
    failed_after_creation(rig, env)
    assert "points" in env["result"]["mismatched"]
    out = rig.do("journal.revert", {"group": env["journal"]["group"]})
    assert out["ok"] is True, out


def test_a_second_parent_of_the_mask_after_the_load_is_partial(rig: Rig, made: Made) -> None:
    extra = PyCoNode("axis9", "Axis")

    def link(text: str) -> str:
        node = action_node(rig)
        mask = next(n for n in node.nodes if n.type == "GMask")
        node.connect_nodes(extra, mask, "Default")
        return text

    made.tracer.on_load = link
    env = create(rig, points=RECT)
    failed_after_creation(rig, env)
    assert "parent" in env["error"]


def test_a_plan_makes_two_masks_under_one_checkpoint(rig: Rig, made: Made) -> None:
    def step(name: str) -> dict[str, Any]:
        args = {"target": NODE, "points": RECT, "frame_size": FRAME, "name": name}
        return {"op": CREATE, "args": args}

    env = rig.do("plan.run", {"steps": [step("m1"), step("m2")]})
    assert env["ok"] is True, env
    created = [done["result"]["created"]["mask"] for done in env["result"]["steps"]]
    assert created == ["m1", "m2"]
    assert [r["type"] for r in rig.records()].count("checkpoint") == 1


@pytest.mark.parametrize("allowed", [0, 1], ids=["at the check", "after the mask was made"])
def test_a_frame_that_cannot_be_written_is_refused_or_partial(
    rig: Rig, made: Made, monkeypatch: pytest.MonkeyPatch, allowed: int
) -> None:
    calls: list[int] = []
    original = setup_shape_write.with_frame

    def fail_later(text: str, width: int, height: int) -> str:
        calls.append(1)
        if len(calls) > allowed:
            raise SetupFormatError("the camera is keyed")
        return original(text, width, height)

    monkeypatch.setattr(setup_shape_write, "with_frame", fail_later)
    env = create(rig, points=RECT, frame_size={"width": 2400, "height": 1350})
    assert "the camera is keyed" in env["error"] and made.tracer.loads == 0, env
    if allowed:
        failed_after_creation(rig, env)
    else:
        refused_before_anything(rig, made, env, "PRECONDITION_UNMET")


def test_the_gradient_is_written_with_the_shape(rig: Rig, made: Made) -> None:
    soft = [{"at": 1.5, "width": 12.5}]
    env = create(rig, points=RECT, gradient=soft)
    assert env["ok"] is True, env
    assert env["result"]["shape"] == {"pointCount": 4, "gradientPoints": 1}
    [point] = read_mask(made.tracer.text, "gmask1").gradient
    assert (point.at, point.width) == (1.5, 12.5)


SQUARE_AROUND = [{"x": x, "y": y} for x, y in ((-20, -20), (-20, 20), (20, 20), (20, -20))]


@pytest.mark.parametrize("args", [{}, {"max_error": 10_000}], ids=["default", "any error"])
def test_a_mirrored_shape_is_refused_and_not_called_one_place(
    rig: Rig, made: Made, args: dict[str, Any]
) -> None:
    mirrored = [{"x": -p["x"], "y": p["y"]} for p in SQUARE_AROUND]
    env = create(rig, shapes=keyed(SQUARE_AROUND, mirrored), **args)
    refused_before_anything(rig, made, env, "PRECONDITION_UNMET")
    assert "frame 11" in env["error"] and "one place" not in env["error"]


def test_a_name_flame_gives_an_axis_is_refused(rig: Rig, made: Made) -> None:
    env = create(rig, points=RECT, name="axis2")
    assert env["errorCode"] == "INVALID_ARGS" and "axis" in env["error"], env
    assert rig.exec.calls == []


def test_what_create_node_refuses_before_it_makes_is_not_partial(rig: Rig, made: Made) -> None:
    action_node(rig).node_types = ["Axis"]
    env = create(rig, points=RECT)
    assert env["errorCode"] == "INVALID_ARGS" and not env["error"].startswith("partial:"), env
    assert env["result"]["ran"] is False


CALLS_BEFORE = {"the first call": 1, "the load": 2}
"""Calls of the op before the one that gets no answer: the check's save, then each in turn."""


@pytest.mark.parametrize("code", ["TIMEOUT", "BRIDGE_LOST"])
@pytest.mark.parametrize("call", CALLS_BEFORE)
def test_a_call_without_an_answer_stays_unresolved(
    rig: Rig, made: Made, call: str, code: str
) -> None:
    rig.exec.fault(CREATE, code, when="after", skip=CALLS_BEFORE[call])
    env = create(rig, points=RECT)
    assert env["errorCode"] == code, env
    result = env["result"] or {}
    assert result.get("ran") is not False
    assert ("created" in result) is (call == "the load")
    types = [r["type"] for r in rig.records()]
    assert "unresolved" in types and "outcome" not in types


def test_links_that_cannot_be_read_are_partial_with_the_reason(rig: Rig, made: Made) -> None:
    rig.exec.fault("action.list_nodes", "FLAME_API_ERROR", skip=1)
    env = create(rig, points=RECT)
    failed_after_creation(rig, env)
    assert "FLAME_API_ERROR: scripted FLAME_API_ERROR" in env["error"], env


def test_a_first_save_that_fails_is_partial(rig: Rig, made: Made) -> None:
    made.tracer.failing_save = 2
    env = create(rig, points=RECT)
    failed_after_creation(rig, env)
    assert env["result"]["created"] == {"mask": "gmask1", "axis": "axis2"}
    assert made.tracer.loads == 0


def test_a_plan_with_a_partial_second_step_is_reverted(rig: Rig, made: Made) -> None:
    def second_gets_two_axes(text: str) -> str:
        made.axes = 2
        return text

    made.tracer.on_load = second_gets_two_axes
    step = {"op": CREATE, "args": {"target": NODE, "points": RECT, "frame_size": FRAME}}
    env = rig.do("plan.run", {"steps": [step, step]})
    assert env["ok"] is False and env["result"]["stoppedAt"] == 1, env
    assert env["result"]["steps"][1]["error"].startswith("partial:")
    out = rig.do("journal.revert", {"group": env["journal"]["group"]})
    assert out["ok"] is True, out


def test_the_mask_of_an_action_is_made_without_frame_size(rig: Rig, made: Made) -> None:
    made.tracer.extension = "action"
    env = create(rig, points=RECT, frame_size=None)
    assert env["ok"] is True, env
    assert env["result"]["file"] == "action" and env["result"]["frameSize"] == FRAME
