"""A Timeline-checkpointed write after which the target is of another type says so.

The journal of a real Flame holds PyClip -> PySequence after `segment.trim`; the fake reproduces it
by changing the class of the target inside the trim."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from fake_media_tree import PyClip, PySegment, PySequence
from journal_test_helpers import Rig
from p32b_helpers import PLAN, make_p32b_rig
from timeline_p32a_helpers import CLIPX, S1, TRIM, a_seg, seg_sel, trim

NOTE = (
    "the target was a PyClip before this call and is a PySequence now. journal.revert(group) "
    "restores the checkpoint taken before the call; segment.replace does not take a PySequence as "
    "its source."
)
CHANGE = {"before": "PyClip", "after": "PySequence"}
CLIP_SEG = seg_sel(CLIPX, 0, index=0)


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Rig:
    return make_p32b_rig(monkeypatch, tmp_path)


def becomes(monkeypatch: pytest.MonkeyPatch, target: Any, cls: type) -> None:
    original = PySegment.trim_head

    def trim_head(self: PySegment, *args: Any, **kwargs: Any) -> Any:
        answer = original(self, *args, **kwargs)
        target.__class__ = cls
        return answer

    monkeypatch.setattr(PySegment, "trim_head", trim_head)


def clip_step(edge: str, offset: int) -> dict[str, Any]:
    return {"op": TRIM, "args": {"target": CLIP_SEG, "edge": edge, "offset": offset}}


def test_a_single_call_reports_the_change_and_stays_ok(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    becomes(monkeypatch, rig.handles["clipx"], PySequence)
    env = trim(rig, CLIP_SEG, "head", 2)
    assert env["ok"] is True, env
    assert env["degraded"] == [NOTE]
    assert env["journal"]["targetTypeChanged"] == CHANGE


def test_another_change_of_type_names_the_types_and_does_not_mention_replace(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    becomes(monkeypatch, rig.handles["s1"], PyClip)
    env = trim(rig, a_seg(), "head", 2)
    assert env["journal"]["targetTypeChanged"] == {"before": "PySequence", "after": "PyClip"}
    assert env["degraded"] == [
        "the target was a PySequence before this call and is a PyClip now. "
        "journal.revert(group) restores the checkpoint taken before the call."
    ]


@pytest.mark.parametrize("target", [CLIP_SEG, a_seg(parent=S1)])
def test_the_same_type_adds_nothing(rig: Rig, target: dict[str, Any]) -> None:
    env = trim(rig, target, "head", 2)
    assert env["ok"] is True, env
    assert env["degraded"] == []
    assert "targetTypeChanged" not in env["journal"]


@pytest.mark.parametrize(
    ("label", "when", "skip", "code"),
    [
        ("segment.trim", "after", 1, "TIMEOUT"),  # the outcome is unknown
        ("timeline.fingerprint", "before", 0, "FLAME_API_ERROR"),  # the type cannot be read
    ],
)
def test_nothing_is_said_when_the_type_after_is_not_known(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, label: str, when: str, skip: int, code: str
) -> None:
    becomes(monkeypatch, rig.handles["clipx"], PySequence)
    rig.exec.fault(label, code, when=when, skip=skip)
    env = trim(rig, CLIP_SEG, "head", 2)
    assert "targetTypeChanged" not in env["journal"]
    assert NOTE not in env["degraded"]


@pytest.mark.parametrize("mode", ["full", "compact"])
@pytest.mark.parametrize("detail", ["auto", "full", "summary", "brief"])
def test_a_bundled_plan_reports_the_change_in_every_detail(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, detail: str, mode: str
) -> None:
    becomes(monkeypatch, rig.handles["clipx"], PySequence)
    rig.runtime.response_mode = mode  # type: ignore[assignment]
    env = rig.do(PLAN, {"steps": [clip_step("head", 2)], "result_detail": detail})
    assert env["ok"] is True, env
    assert env["result"]["timeline"]["typeChanged"] == {**CHANGE, "note": NOTE}
    assert env["degraded"] == []


def test_a_plan_that_stopped_half_way_reports_the_change(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    becomes(monkeypatch, rig.handles["clipx"], PySequence)
    env = rig.do(PLAN, {"steps": [clip_step("head", 2), clip_step("tail", -100)]})
    assert env["ok"] is False and env["result"]["stoppedAt"] == 1, env
    assert env["result"]["timeline"]["typeChanged"] == {**CHANGE, "note": NOTE}


def test_a_plan_on_an_unchanged_target_has_no_type_changed(rig: Rig) -> None:
    env = rig.do(PLAN, {"steps": [clip_step("head", 2)]})
    assert env["ok"] is True, env
    assert "typeChanged" not in env["result"]["timeline"]


def test_the_trim_description_says_a_change_of_type_is_reported(rig: Rig) -> None:
    op = rig.registry.get(TRIM)
    assert op is not None
    assert "targetTypeChanged" in op.description


def test_the_revert_puts_the_clip_back_and_can_be_reverted_itself(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    becomes(monkeypatch, rig.handles["clipx"], PySequence)
    env = trim(rig, CLIP_SEG, "head", 2)
    back = rig.do("journal.revert", {"group": env["journal"]["group"]})
    assert back["ok"] is True, back
    assert back["result"]["restored"]["type"] == "PyClip"
    again = rig.do("journal.revert", {"group": back["journal"]["group"]})
    assert again["ok"] is True, again
    assert again["result"]["restored"]["type"] == "PySequence"


def test_a_checkpoint_of_a_clip_is_restored_onto_the_sequence(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    becomes(monkeypatch, rig.handles["clipx"], PySequence)
    env = trim(rig, CLIP_SEG, "head", 2)
    args = {"checkpoint": env["journal"]["checkpoint"]}
    back = rig.do("journal.restore_checkpoint", args)
    assert back["ok"] is True, back
    assert back["result"]["restored"]["type"] == "PyClip"


def test_a_failed_call_keeps_its_error_beside_the_change(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    becomes(monkeypatch, rig.handles["clipx"], PySequence)
    rig.exec.fault("segment.trim", "FLAME_API_ERROR", when="after", skip=1)
    env = trim(rig, CLIP_SEG, "head", 2)
    assert env["ok"] is False and env["errorCode"] == "FLAME_API_ERROR", env
    assert env["journal"]["targetTypeChanged"] == CHANGE and NOTE in env["degraded"]


def test_a_loop_reports_the_change_on_the_group_of_the_item(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    becomes(monkeypatch, rig.handles["clipx"], PySequence)
    args = {"items": [{"name": "one"}], "key": "name", "steps": [clip_step("head", 2)]}
    listed = rig.do("plan.for_each", {**args, "dry_run": True})
    env = rig.do("plan.for_each", {**args, "approve": listed["result"]["digest"]})
    assert env["ok"] is True, env
    [group] = env["result"]["items"][0]["groups"]
    assert group["typeChanged"] == {**CHANGE, "note": NOTE}


def test_a_loop_on_an_unchanged_target_has_no_type_changed(rig: Rig) -> None:
    args = {"items": [{"name": "one"}], "key": "name", "steps": [clip_step("head", 2)]}
    listed = rig.do("plan.for_each", {**args, "dry_run": True})
    env = rig.do("plan.for_each", {**args, "approve": listed["result"]["digest"]})
    assert env["ok"] is True, env
    [group] = env["result"]["items"][0]["groups"]
    assert "typeChanged" not in group
