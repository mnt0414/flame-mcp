"""Tests for `nodes` of `render.plan` and `render.batch`: which nodes render, which are bypassed
for the time of the render, and how each bypass comes back.

They run over the fake Flame of tests/test_ops_render.py; what a real Flame does is measured by
scripts/p120_render_nodes_e2e.py."""

from __future__ import annotations

import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from fake_media_tree import FakeAttr, PyRenderNode, PyWriteFileNode
from journal_test_helpers import BG1, FakeBridge, Rig, make_rig
from rig_fixtures import rig_fixture
from test_ops_render import (
    BG2,
    add_desktop_reel,
    add_render_node,
    add_writer,
    bg,
    blocked_groups,
    check,
    frames,
    intents,
    old_bridge,
    outcomes,
    pending_render,
    states,
)

rig = rig_fixture(make_rig)


def sel(name: str, pos: list[int] | None = None, batch: dict[str, Any] = BG1) -> dict[str, Any]:
    found: dict[str, Any] = {"kind": "node", "batch": batch, "name": name}
    return found if pos is None else {**found, "pos": pos}


def render_only(rig: Rig, *nodes: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return rig.do("render.batch", {"target": BG1, "nodes": list(nodes), **extra})


def plan_only(rig: Rig, *nodes: dict[str, Any]) -> dict[str, Any]:
    return rig.do("render.plan", {"target": BG1, "nodes": list(nodes)})


def bypassed(rig: Rig) -> dict[str, Any]:
    return {
        str(n.name.get_value()): n.bypass.get_value()
        for n in bg(rig).nodes
        if isinstance(n, PyWriteFileNode | PyRenderNode)
    }


def place(node: Any, x: int, y: int) -> None:
    node.pos_x.set_value(x)
    node.pos_y.set_value(y)


def problems(env: dict[str, Any]) -> list[tuple[str, Any]]:
    return [(p["code"], p["node"]) for p in env["result"]["problems"]]


class StuckAttr(FakeAttr):
    """A bypass that keeps its value (or raises) from the `after`-th write on."""

    def __init__(self, value: Any, *, after: int, raises: bool = False) -> None:
        super().__init__(value)
        self.writes = 0
        self.after = after
        self.raises = raises

    def set_value(self, value: Any) -> Any:
        self.writes += 1
        if self.writes <= self.after:
            return super().set_value(value)
        if self.raises:
            raise RuntimeError("bypass is locked")
        return None


StuckAttr.__name__ = "PyAttribute"


def nothing_happened(rig: Rig, env: dict[str, Any], code: str) -> None:
    assert env["ok"] is False and env["errorCode"] == code, env
    assert bg(rig).render_calls == [] and rig.records() == []


@pytest.fixture
def three(rig: Rig, tmp_path: Path) -> list[PyWriteFileNode]:
    """w1 and w2 would render; w3 is bypassed already."""
    return [
        add_writer(rig, tmp_path, "w1", last=3),
        add_writer(rig, tmp_path, "w2", last=4),
        add_writer(rig, tmp_path, "w3", last=5, bypass=True),
    ]


def test_only_the_named_node_renders_and_every_bypass_is_as_before(
    rig: Rig, tmp_path: Path, three: list[PyWriteFileNode]
) -> None:
    seen: list[dict[str, Any]] = []
    bg(rig).render_before_write = lambda _batch: seen.append(bypassed(rig))
    env = render_only(rig, sel("w1"))
    assert env["ok"] is True, env
    assert seen == [{"w1": False, "w2": True, "w3": True}]
    assert bypassed(rig) == {"w1": False, "w2": False, "w3": True}
    assert len(frames(tmp_path / "out_w1")) == 3
    assert frames(tmp_path / "out_w2") == [] and frames(tmp_path / "out_w3") == []
    result = env["result"]
    assert [n["node"] for n in result["nodes"]] == ["w1"]
    assert result["expectedFrames"] == result["writtenFrames"] == 3
    (row,) = result["temporaryBypass"]
    assert (row["name"], row["before"], row["after"], row["restored"]) == ("w2", False, False, True)
    assert result["bypassNotRestored"] is None and env["degraded"] == []


def test_without_nodes_nothing_is_bypassed_and_the_result_has_no_selection(
    rig: Rig, three: list[PyWriteFileNode]
) -> None:
    seen: list[dict[str, Any]] = []
    bg(rig).render_before_write = lambda _batch: seen.append(bypassed(rig))
    env = rig.do("render.batch", {"target": BG1})
    assert env["ok"] is True, env
    assert seen == [{"w1": False, "w2": False, "w3": True}]
    assert "temporaryBypass" not in env["result"] and "temporaryBypass" not in intents(rig)[0]
    assert "selection" not in rig.do("render.plan", {"target": BG1})["result"]


def test_the_intent_has_the_old_values_before_anything_is_bypassed(
    rig: Rig, three: list[PyWriteFileNode]
) -> None:
    render_only(rig, sel("w1"))
    call = next(c for c in rig.exec.calls if c.label == "render.batch")
    assert call.journal_types == ["intent"]
    assert intents(rig)[0]["temporaryBypass"] == [{"name": "w2", "pos": [0, 0], "before": False}]
    assert outcomes(rig)[0]["temporaryBypass"][0]["restored"] is True


def test_the_plan_names_what_renders_and_what_is_bypassed_and_changes_nothing(
    rig: Rig, three: list[PyWriteFileNode]
) -> None:
    env = plan_only(rig, sel("w1"))
    assert env["ok"] is True, env
    plan = env["result"]
    assert plan["selection"]["render"] == [{"name": "w1", "pos": [0, 0]}]
    assert plan["selection"]["bypass"] == [{"name": "w2", "pos": [0, 0]}]
    assert plan["summary"]["effectiveNodes"] == 1 and plan["summary"]["plannedFrames"] == 3
    reasons = {row["name"]: row["reason"] for row in plan["summary"]["skippedNodes"]}
    assert reasons["w3"] == "bypassed" and "not in nodes" in reasons["w2"]
    assert plan["summary"]["wouldRefuse"] == []
    assert bypassed(rig) == {"w1": False, "w2": False, "w3": True}
    assert bg(rig).render_calls == [] and rig.records() == []


def test_nodes_of_one_name_are_told_apart_by_pos(rig: Rig, tmp_path: Path) -> None:
    first = add_writer(rig, tmp_path, "same", last=2, directory=tmp_path / "a")
    second = add_writer(rig, tmp_path, "same", last=3, directory=tmp_path / "b")
    place(first, 10, 20)
    place(second, 30, 40)
    nothing_happened(rig, render_only(rig, sel("same")), "SELECTOR_AMBIGUOUS")
    env = render_only(rig, sel("same", [30, 40]))
    assert env["ok"] is True, env
    assert frames(tmp_path / "a") == [] and len(frames(tmp_path / "b")) == 3
    assert env["result"]["temporaryBypass"][0]["pos"] == [10, 20]
    assert first.bypass.get_value() is False and second.bypass.get_value() is False


def test_the_same_node_named_twice_is_one_node(rig: Rig, three: list[PyWriteFileNode]) -> None:
    env = render_only(rig, sel("w1"), sel("w1", [0, 0]))
    assert env["ok"] is True and env["result"]["expectedFrames"] == 3


@pytest.mark.parametrize("op", ["render.plan", "render.batch"])
@pytest.mark.parametrize(
    ("nodes", "code"),
    [
        ([], "INVALID_ARGS"),
        ([BG1], "INVALID_ARGS"),
        ([{"kind": "node", "batch": BG1}], "INVALID_ARGS"),
        ([{"kind": "node", "batch": BG2, "name": "w1"}], "INVALID_ARGS"),
        ([{"kind": "node", "batch": BG1, "name": "nope"}], "SELECTOR_EMPTY"),
        ([{"kind": "node", "batch": BG1, "name": "w1", "pos": [9, 9]}], "SELECTOR_EMPTY"),
        ([{"kind": "node", "batch": BG1, "name": "blur1"}], "SELECTOR_TYPE"),
    ],
)
def test_nodes_that_do_not_name_output_nodes_are_refused(
    rig: Rig, three: list[PyWriteFileNode], op: str, nodes: list[Any], code: str
) -> None:
    nothing_happened(rig, rig.do(op, {"target": BG1, "nodes": nodes}), code)


def test_a_node_that_is_bypassed_already_is_refused_and_stays_bypassed(
    rig: Rig, three: list[PyWriteFileNode]
) -> None:
    env = render_only(rig, sel("w1"), sel("w3"))
    nothing_happened(rig, env, "PRECONDITION_UNMET")
    assert problems(env) == [("node_bypassed", "w3")]
    assert bypassed(rig) == {"w1": False, "w2": False, "w3": True}
    refused = plan_only(rig, sel("w3"))["result"]["summary"]["wouldRefuse"]
    assert [p["code"] for p in refused] == ["node_bypassed"]


def test_a_node_without_an_input_is_refused(rig: Rig, tmp_path: Path) -> None:
    add_writer(rig, tmp_path, "w1")
    add_writer(rig, tmp_path, "loose", connected=False)
    env = render_only(rig, sel("w1"), sel("loose"))
    nothing_happened(rig, env, "PRECONDITION_UNMET")
    assert problems(env) == [("node_unwired", "loose")]


def test_a_node_whose_wiring_cannot_be_read_is_refused(
    rig: Rig, three: list[PyWriteFileNode]
) -> None:
    three[0].sockets_error = RuntimeError("no sockets")
    env = render_only(rig, sel("w1"))
    nothing_happened(rig, env, "PRECONDITION_UNMET")
    assert problems(env) == [("wiring_unreadable", "w1")]


def test_a_bypass_that_cannot_be_read_on_any_output_node_is_refused(
    rig: Rig, three: list[PyWriteFileNode]
) -> None:
    three[1].bypass = None  # type: ignore[assignment]
    env = render_only(rig, sel("w1"))
    nothing_happened(rig, env, "PRECONDITION_UNMET")
    assert problems(env) == [("bypass_unreadable", "w2")]


def test_what_the_other_nodes_would_write_does_not_stop_the_render(
    rig: Rig, tmp_path: Path
) -> None:
    add_writer(rig, tmp_path, "w1", last=3)
    other = add_writer(rig, tmp_path, "w2", last=5000)
    other.media_path.set_value("/var/tmp/")
    loose = PyRenderNode("r_open", 1, 3)
    bg(rig).nodes.append(loose)
    loose._owner = bg(rig)
    env = render_only(rig, sel("w1"))
    assert env["ok"] is True, env
    assert {row["name"] for row in env["result"]["temporaryBypass"]} == {"w2", "r_open"}


def test_an_existing_file_of_the_named_node_still_refuses(
    rig: Rig, tmp_path: Path, three: list[PyWriteFileNode]
) -> None:
    (tmp_path / "out_w2" / "w2000001.exr").write_bytes(b"old")
    assert render_only(rig, sel("w1"))["ok"] is True
    env = render_only(rig, sel("w2"))
    assert problems(env) == [("would_overwrite", "w2")]


def test_missing_outputs_names_only_nodes_that_were_to_render(rig: Rig) -> None:
    add_desktop_reel(rig, "RG", ("old1",))
    add_render_node(rig, "mine", ["Reel Groups", "RG"])
    add_render_node(rig, "lost", ["Reel Groups", "RG"], bypass=False)
    limited = bg(rig)
    named = render_only(rig, sel("mine"))
    assert named["ok"] is True and named["result"]["missingOutputs"] is None, named
    assert [n["node"] for n in named["result"]["nodes"]] == ["mine"]
    assert len(limited.render_calls) == 1


@pytest.mark.parametrize("how", ["raises", "false"])
def test_a_render_that_fails_still_puts_the_bypass_back(
    rig: Rig, three: list[PyWriteFileNode], how: str
) -> None:
    if how == "raises":
        bg(rig).render_raises = "Render failed."
    else:
        bg(rig).render_returns = False
        bg(rig).render_frames_limit = 0
    env = render_only(rig, sel("w1"))
    assert env["ok"] is False and env["errorCode"] == "FLAME_API_ERROR", env
    if how == "raises":
        assert "RuntimeError: Render failed." in env["error"]
    assert bypassed(rig) == {"w1": False, "w2": False, "w3": True}
    assert env["result"]["temporaryBypass"][0]["restored"] is True
    assert outcomes(rig)[0]["temporaryBypass"][0]["restored"] is True


@pytest.mark.parametrize("raises", [False, True])
def test_a_bypass_flame_does_not_take_ends_before_the_render(
    rig: Rig, tmp_path: Path, raises: bool
) -> None:
    add_writer(rig, tmp_path, "w1", last=3)
    ok = add_writer(rig, tmp_path, "w2", last=3)
    stuck = add_writer(rig, tmp_path, "w4", last=3)
    stuck.bypass = StuckAttr(False, after=0, raises=raises)
    env = render_only(rig, sel("w1"))
    assert env["ok"] is False and env["errorCode"] == "FLAME_API_ERROR", env
    assert bg(rig).render_calls == [] and env["result"]["ran"] is False
    assert ok.bypass.get_value() is False and stuck.bypass.get_value() is False
    assert all(row["restored"] for row in env["result"]["temporaryBypass"])


@pytest.mark.parametrize("raises", [False, True])
def test_a_bypass_that_stays_is_named_with_the_call_that_puts_it_back(
    rig: Rig, tmp_path: Path, raises: bool
) -> None:
    add_writer(rig, tmp_path, "w1", last=3)
    stuck = add_writer(rig, tmp_path, "w2", last=3)
    fine = add_writer(rig, tmp_path, "w4", last=3)
    stuck.bypass = StuckAttr(False, after=1, raises=raises)
    env = render_only(rig, sel("w1"))
    assert env["ok"] is True, env  # the frames are there
    assert fine.bypass.get_value() is False  # one that fails does not stop the others
    (left,) = env["result"]["bypassNotRestored"]
    assert left["name"] == "w2" and left["putBack"]["op"] == "node.set_attributes"
    assert any("bypass" in note and "w2" in note for note in env["degraded"])
    stuck.bypass = FakeAttr(True)
    assert rig.do(left["putBack"]["op"], left["putBack"]["args"])["ok"] is True
    assert stuck.bypass.get_value() is False


def test_a_group_that_changed_since_the_plan_is_a_conflict_and_nothing_is_touched(
    rig: Rig, three: list[PyWriteFileNode]
) -> None:
    def someone_bypasses(label: str | None) -> None:
        if label == "render.batch":
            three[1].bypass.set_value(True)

    rig.exec.before_run = someone_bypasses
    env = render_only(rig, sel("w1"))
    assert env["ok"] is False and env["errorCode"] == "CONFLICT", env
    assert bg(rig).render_calls == [] and env["result"]["ran"] is False
    assert bypassed(rig) == {"w1": False, "w2": True, "w3": True}
    assert states(rig)[env["journal"]["group"]] == "conflict"


def test_two_renders_in_a_row_each_render_their_own_node(
    rig: Rig, tmp_path: Path, three: list[PyWriteFileNode]
) -> None:
    assert render_only(rig, sel("w1"))["ok"] is True
    assert frames(tmp_path / "out_w2") == []
    assert render_only(rig, sel("w2"))["ok"] is True
    assert len(frames(tmp_path / "out_w1")) == 3 and len(frames(tmp_path / "out_w2")) == 4
    assert bypassed(rig) == {"w1": False, "w2": False, "w3": True}


def test_a_second_render_while_one_runs_is_refused_not_queued(
    rig: Rig, three: list[PyWriteFileNode]
) -> None:
    second: list[dict[str, Any]] = []

    def call_again(_batch: Any) -> None:
        thread = threading.Thread(target=lambda: second.append(render_only(rig, sel("w2"))))
        thread.start()
        thread.join(timeout=10)
        assert not thread.is_alive(), "the second call waited for the first"

    bg(rig).render_before_write = call_again
    env = render_only(rig, sel("w1"))
    assert env["ok"] is True, env
    assert second[0]["errorCode"] == "PRECONDITION_UNMET", second
    assert "render.batch" in second[0]["error"] and len(bg(rig).render_calls) == 1
    bg(rig).render_before_write = None
    assert render_only(rig, sel("w2"))["ok"] is True  # and the door is open again


def test_a_render_of_another_server_that_reaches_a_rendering_flame_is_refused(
    rig: Rig, tmp_path: Path, three: list[PyWriteFileNode], monkeypatch: pytest.MonkeyPatch
) -> None:
    other = make_rig(monkeypatch, tmp_path / "other")
    other.exec.flame = rig.flame
    monkeypatch.setattr("flame_mcp.transport.exec", rig.exec)
    second: list[dict[str, Any]] = []

    def other_server(_batch: Any) -> None:
        second.append(render_only(other, sel("w2")))

    bg(rig).render_before_write = other_server
    env = render_only(rig, sel("w1"))
    assert env["ok"] is True, env
    assert second[0]["ok"] is False and "is rendering" in second[0]["error"], second
    assert second[0]["errorCode"] == "PRECONDITION_UNMET"
    assert len(bg(rig).render_calls) == 1
    assert bypassed(rig) == {"w1": False, "w2": False, "w3": True}


def leave_bypassed(rig: Rig, node: Any) -> Callable[[], None]:
    """Flame died in the middle of the render: the bypass is still on."""
    return lambda: node.bypass.set_value(True)


def test_after_a_lost_answer_check_says_what_is_bypassed_and_revert_puts_it_back(
    rig: Rig, three: list[PyWriteFileNode]
) -> None:
    old_bridge(rig)
    rig.exec.fault("render.batch", "BRIDGE_LOST", when="before")
    env = render_only(rig, sel("w1"))
    group = env["journal"]["group"]
    assert env["errorCode"] == "BRIDGE_LOST" and "bypass" in env["hint"]
    leave_bypassed(rig, three[1])()
    early = rig.do("journal.revert", {"group": group})
    assert early["ok"] is False and three[1].bypass.get_value() is True
    entry = check(rig, group)
    (row,) = entry["temporaryBypass"]
    assert row["restored"] is False and "force=true" in entry["detail"]
    assert blocked_groups(rig) == []
    done = rig.do("journal.revert", {"group": group, "force": True})
    assert done["ok"] is True, done
    assert [r["name"] for r in done["result"]["bypassRestored"]] == ["w2"]
    assert bypassed(rig) == {"w1": False, "w2": False, "w3": True}
    again = rig.do("journal.revert", {"group": group})
    assert again["ok"] is False and again["errorCode"] == "PRECONDITION_UNMET"


def test_revert_asks_before_it_takes_off_a_bypass_that_someone_may_have_set(
    rig: Rig, three: list[PyWriteFileNode]
) -> None:
    group = lost_render(rig)
    three[1].bypass.set_value(True)  # by hand, after the render put its own back
    check(rig, group)
    env = rig.do("journal.revert", {"group": group})
    assert env["ok"] is False and env["errorCode"] == "PRECONDITION_UNMET", env
    assert "'w2'" in env["error"] and "force=true" in env["hint"]
    assert [r["name"] for r in env["result"]["bypassNotRestored"]] == ["w2"]
    assert three[1].bypass.get_value() is True
    assert rig.do("journal.revert", {"group": group, "force": True})["ok"] is True
    assert three[1].bypass.get_value() is False


def test_force_after_a_refusal_takes_off_only_what_the_refusal_named(
    rig: Rig, tmp_path: Path, three: list[PyWriteFileNode]
) -> None:
    extra = add_writer(rig, tmp_path, "w4", last=2)
    group = lost_render(rig)
    three[1].bypass.set_value(True)
    extra.bypass.set_value(True)
    check(rig, group)
    extra.bypass.set_value(False)
    env = rig.do("journal.revert", {"group": group})
    assert [r["name"] for r in env["result"]["bypassNotRestored"]] == ["w2"]
    extra.bypass.set_value(True)  # by hand
    done = rig.do("journal.revert", {"group": group, "force": True})
    assert [r["name"] for r in done["result"]["bypassRestored"]] == ["w2"]
    assert extra.bypass.get_value() is True


def test_a_row_without_the_mark_of_flames_answer_is_not_taken_off_without_force(
    rig: Rig, three: list[PyWriteFileNode]
) -> None:
    """Such rows are in a journal that 0.6.0 wrote."""
    group = lost_render(rig)
    three[1].bypass.set_value(True)
    (row,) = check(rig, group)["temporaryBypass"]
    assert "leftOnByFlame" not in row
    assert rig.do("journal.revert", {"group": group})["ok"] is False
    assert three[1].bypass.get_value() is True


def test_revert_takes_off_without_force_what_flame_said_it_left_on(
    rig: Rig, three: list[PyWriteFileNode]
) -> None:
    stuck = StuckAttr(False, after=1)
    three[1].bypass = stuck
    group = render_only(rig, sel("w1"))["journal"]["group"]
    assert stuck.get_value() is True
    assert outcomes(rig)[-1]["temporaryBypass"][0]["leftOnByFlame"] is True
    stuck.after = 99
    env = rig.do("journal.revert", {"group": group})
    assert env["ok"] is True, env
    assert stuck.get_value() is False


def test_the_answer_fetched_by_check_says_the_bypass_came_back(
    rig: Rig, three: list[PyWriteFileNode], monkeypatch: pytest.MonkeyPatch
) -> None:
    bridge: FakeBridge = rig.bridge
    scripted = rig.do
    monkeypatch.setattr(
        rig,
        "do",
        lambda op, args=None: scripted(
            op, {**(args or {}), "nodes": [sel("w1")]} if op == "render.batch" else args
        ),
    )
    group = pending_render(rig, bridge, monkeypatch)["journal"]["group"]
    entry = check(rig, group)
    assert entry["basis"] == "handle" and entry["verdict"] == "landed"
    assert entry["temporaryBypass"][0]["restored"] is True


def test_revert_leaves_a_bypass_that_was_put_back_and_set_again_by_someone(
    rig: Rig, three: list[PyWriteFileNode]
) -> None:
    group = render_only(rig, sel("w1"))["journal"]["group"]
    three[1].bypass.set_value(True)
    env = rig.do("journal.revert", {"group": group})
    assert env["ok"] is False and env["errorCode"] == "PRECONDITION_UNMET"
    assert "cannot be undone" in env["error"]
    assert three[1].bypass.get_value() is True


def test_revert_says_which_node_it_could_not_find(
    rig: Rig, tmp_path: Path, three: list[PyWriteFileNode]
) -> None:
    extra = add_writer(rig, tmp_path, "w4", last=2)
    old_bridge(rig)
    rig.exec.fault("render.batch", "BRIDGE_LOST", when="before")
    group = render_only(rig, sel("w1"))["journal"]["group"]
    three[1].bypass.set_value(True)
    extra.bypass.set_value(True)
    place(extra, 500, 500)
    check(rig, group)
    env = rig.do("journal.revert", {"group": group, "force": True})
    assert env["ok"] is False and "w4" in env["error"], env
    assert three[1].bypass.get_value() is False  # the one it found is back
    assert [r["name"] for r in env["result"]["bypassRestored"]] == ["w2"]


def test_a_node_no_op_could_put_back_is_not_bypassed(rig: Rig, tmp_path: Path) -> None:
    add_writer(rig, tmp_path, "w1", last=2)
    add_writer(rig, tmp_path, "\u51fa\u529b", last=2, directory=tmp_path / "jp")
    for part in ("a", "b"):
        add_writer(rig, tmp_path, "same", last=2, directory=tmp_path / part)
    env = render_only(rig, sel("w1"))
    nothing_happened(rig, env, "PRECONDITION_UNMET")
    assert [p["code"] for p in env["result"]["problems"]] == ["bypass_not_addressable"] * 3


def test_a_japanese_name_on_a_bypassed_node_is_no_problem_and_is_not_sent(
    rig: Rig, tmp_path: Path
) -> None:
    add_writer(rig, tmp_path, "w1", last=2)
    add_writer(rig, tmp_path, "\u51fa\u529b", last=2, directory=tmp_path / "jp", bypass=True)
    assert render_only(rig, sel("w1"))["ok"] is True
    assert all(call.code.isascii() for call in rig.exec.calls)


def lost_render(rig: Rig) -> str:
    """The group of a render whose answer never came and that Flame never ran."""
    old_bridge(rig)
    rig.exec.fault("render.batch", "BRIDGE_LOST", when="before")
    return str(render_only(rig, sel("w1"))["journal"]["group"])


@pytest.mark.parametrize("by_hand", [False, True])
def test_a_second_revert_leaves_what_someone_bypassed_after_the_first(
    rig: Rig, three: list[PyWriteFileNode], by_hand: bool
) -> None:
    group = lost_render(rig)
    three[1].bypass.set_value(True)
    check(rig, group)
    if by_hand:  # someone took it off; the first revert only sees that
        three[1].bypass.set_value(False)
    assert rig.do("journal.revert", {"group": group, "force": True})["ok"] is not by_hand
    three[1].bypass.set_value(True)
    assert rig.do("journal.revert", {"group": group, "force": True})["ok"] is False
    assert three[1].bypass.get_value() is True


def test_a_conflict_found_by_check_leaves_nothing_for_revert_to_take_off(
    rig: Rig, three: list[PyWriteFileNode], monkeypatch: pytest.MonkeyPatch
) -> None:
    def someone_bypasses(label: str | None) -> None:
        if label == "render.batch":
            three[1].bypass.set_value(True)

    rig.exec.before_run = someone_bypasses
    scripted = rig.do
    monkeypatch.setattr(
        rig,
        "do",
        lambda op, args=None: scripted(
            op, {**(args or {}), "nodes": [sel("w1")]} if op == "render.batch" else args
        ),
    )
    group = pending_render(rig, rig.bridge, monkeypatch)["journal"]["group"]
    assert check(rig, group)["temporaryBypass"] == []
    assert scripted("journal.revert", {"group": group})["ok"] is False
    assert three[1].bypass.get_value() is True


def test_a_flame_that_starts_rendering_after_the_plan_refuses_and_nothing_was_bypassed(
    rig: Rig, three: list[PyWriteFileNode], monkeypatch: pytest.MonkeyPatch
) -> None:
    def other_server(label: str | None) -> None:
        if label == "render.batch":
            monkeypatch.setattr(sys, "_flame_mcp_rendering", True, raising=False)

    rig.exec.before_run = other_server
    env = render_only(rig, sel("w1"))
    assert env["errorCode"] == "PRECONDITION_UNMET" and "is rendering" in env["error"]
    assert env["result"]["ran"] is False and env["result"]["temporaryBypass"] == []
    assert env["result"]["bypassNotRestored"] is None and bg(rig).render_calls == []


def test_the_mark_goes_when_the_render_raises(rig: Rig, three: list[PyWriteFileNode]) -> None:
    bg(rig).render_raises = "Render failed."
    render_only(rig, sel("w1"))
    bg(rig).render_raises = None
    assert render_only(rig, sel("w1"))["ok"] is True


def test_check_by_disk_does_not_count_the_reel_of_a_node_that_was_not_named(rig: Rig) -> None:
    add_desktop_reel(rig, "RG", ("old1", "old2"))
    add_render_node(rig, "mine", ["Batch Reels", "Batch Renders"])
    add_render_node(rig, "other", ["Reel Groups", "RG"])
    old_bridge(rig)
    rig.exec.fault("render.batch", "BRIDGE_LOST", when="before")
    group = render_only(rig, sel("mine"))["journal"]["group"]
    assert check(rig, group)["verdict"] == "not_landed"


def test_revert_stops_at_a_write_whose_end_is_not_known(
    rig: Rig, tmp_path: Path, three: list[PyWriteFileNode]
) -> None:
    extra = add_writer(rig, tmp_path, "w4", last=2)
    group = lost_render(rig)
    three[1].bypass.set_value(True)
    extra.bypass.set_value(True)
    check(rig, group)
    rig.exec.fault("node.set_attributes", "TIMEOUT", when="before")
    env = rig.do("journal.revert", {"group": group, "force": True})
    assert env["errorCode"] == "TIMEOUT" and env["journal"]["group"] in blocked_groups(rig)
    assert [r["error"] for r in env["result"]["bypassNotRestored"]][
        1
    ] == "left alone: the write before it has no known end"
