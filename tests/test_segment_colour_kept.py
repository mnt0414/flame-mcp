"""Tests that a replacement keeps the segment's colour.

`smart_replace` and `PySequence.overwrite` clear the colour of the segment, `smart_replace_media`
leaves it (measured on Flame 2025.2.4 and 2026.2.3; the fake does the same). `segment.replace` and
`timeline.overwrite` write it back in a Flame call of its own."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest

from fake_media_tree import NO_COLOUR, SEGMENT_COLOURS, PyClip, PySegment, PySequence
from flame_mcp import execution
from journal_test_helpers import Rig
from p33_helpers import REPLACE, a_seg, add_media_clip, clip_sel, seg_a, sel_at
from rig_fixtures import rig_fixture
from timeline_p32a_helpers import S1, make_timeline_rig

OVERWRITE = "timeline.overwrite"
SET = "segment.set_attributes"
A_IN, A_LENGTH = 10, 24

rig = rig_fixture(make_timeline_rig)


def a_replace(rig: Rig, mode: str = "media_and_fx") -> dict[str, Any]:
    clip = add_media_clip(rig, "newclip", length=48)
    return rig.do(REPLACE, {"target": a_seg(), "source": clip_sel(clip), "mode": mode})


def an_overwrite(rig: Rig, at: int = A_IN, length: int = A_LENGTH) -> dict[str, Any]:
    clip = add_media_clip(rig, "newclip", length=length)
    return rig.do(OVERWRITE, {"sequence": S1, "source": clip_sel(clip), "at": at})


def look(seg: PySegment) -> tuple[Any, Any]:
    return seg.colour_label.get_value(), tuple(seg.colour.get_value())


def count_runs(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    ran: list[str] = []
    original = execution.run_op

    def run_op(op: Any, args: Any, **kw: Any) -> dict[str, Any]:
        ran.append(op.name)
        return original(op, args, **kw)

    monkeypatch.setattr(execution, "run_op", run_op)
    return ran


def answer_the_put_back(monkeypatch: pytest.MonkeyPatch, **changes: Any) -> None:
    """The colour write is not run and answers an envelope with `changes`."""
    original = execution.run_op

    def run_op(op: Any, args: Any, **kw: Any) -> dict[str, Any]:
        if op.name != SET:
            return original(op, args, **kw)
        env = original(op, {**args, "values": {"comment": ""}, "_expected": None}, **kw)
        return {**env, "ok": False, "result": None, **changes}

    monkeypatch.setattr(execution, "run_op", run_op)


@pytest.mark.parametrize("run", [a_replace, an_overwrite])
def test_a_colour_that_the_replacement_cleared_is_written_back(
    rig: Rig, run: Callable[[Rig], dict[str, Any]]
) -> None:
    seg_a(rig).colour_label.set_value("Red")
    env = run(rig)
    assert env["ok"] is True, env
    assert seg_a(rig).source_name == "newclip"
    assert look(seg_a(rig)) == ("Red", SEGMENT_COLOURS["Red"])
    colour = env["result"]["colour"]
    assert colour["before"]["label"] == "Red" and colour["after"]["label"] == ""
    assert colour["cleared"] is True and colour["restored"] is True
    assert env["degraded"] == []


def test_a_colour_that_stayed_is_not_written(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    seg_a(rig).colour_label.set_value("Red")
    ran = count_runs(monkeypatch)
    env = a_replace(rig, "media")
    assert env["ok"] is True and SET not in ran
    assert look(seg_a(rig))[0] == "Red"
    assert env["result"]["colour"]["cleared"] is False
    assert env["result"]["colour"]["restored"] is None


@pytest.mark.parametrize("run", [a_replace, an_overwrite])
def test_a_segment_without_a_colour_gets_none(
    rig: Rig, run: Callable[[Rig], dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    ran = count_runs(monkeypatch)
    env = run(rig)
    assert env["ok"] is True and SET not in ran
    assert look(seg_a(rig)) == ("", NO_COLOUR)
    assert env["result"]["colour"]["cleared"] is False


def test_a_colour_without_a_label_is_written_back_as_rgb(rig: Rig) -> None:
    seg_a(rig).colour.set_value((0.1, 0.2, 0.3))
    env = a_replace(rig)
    assert env["ok"] is True, env
    assert look(seg_a(rig)) == ("", (0.1, 0.2, 0.3))
    assert env["result"]["colour"]["restored"] is True


def test_a_colour_that_the_new_segment_brings_is_left_alone(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    seg_a(rig).colour_label.set_value("Red")
    original = PySegment.smart_replace

    def smart_replace(self: PySegment, clip: PyClip) -> None:
        original(self, clip)
        self.colour_label.set_value("Green")

    monkeypatch.setattr(PySegment, "smart_replace", smart_replace)
    env = a_replace(rig)
    assert env["ok"] is True and look(seg_a(rig))[0] == "Green"
    assert env["result"]["colour"]["after"]["label"] == "Green"
    assert env["result"]["colour"]["restored"] is None


def test_a_replace_that_changed_nothing_writes_no_colour(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    seg_a(rig).colour_label.set_value("Red")
    ran = count_runs(monkeypatch)
    short = add_media_clip(rig, "short", length=12)
    args = {"target": a_seg(), "source": clip_sel(short), "mode": "media_and_fx"}
    env = rig.do(REPLACE, args)
    assert env["errorCode"] == "SILENT_NOOP" and SET not in ran


def test_a_colour_that_cannot_be_read_is_reported_and_nothing_is_written(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    seg = seg_a(rig)
    seg.attributes = ["name"]
    del seg.colour_label, seg.colour
    ran = count_runs(monkeypatch)
    env = an_overwrite(rig)
    assert env["ok"] is True and SET not in ran
    assert env["result"]["colour"]["cleared"] is None
    assert any("colour" in note for note in env["degraded"])


# -- the write of the colour fails ----------------------------------------------------------------


def test_a_failed_colour_write_leaves_the_replacement_ok_and_says_how_to_put_it_back(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    seg_a(rig).colour_label.set_value("Red")
    with monkeypatch.context() as patched:
        answer_the_put_back(patched, errorCode="FLAME_API_ERROR", error="it said no")
        env = a_replace(rig)
    assert env["ok"] is True and look(seg_a(rig))[0] == ""
    colour = env["result"]["colour"]
    assert colour["restored"] is False
    assert any("colour" in note and "it said no" in note for note in env["degraded"])
    fixed = rig.do(colour["putBack"]["op"], colour["putBack"]["args"])
    assert fixed["ok"] is True and look(seg_a(rig))[0] == "Red"


@pytest.mark.parametrize("code", ["BRIDGE_LOST", "TIMEOUT", "BRIDGE_UNAVAILABLE"])
def test_a_colour_write_without_an_answer_ends_the_call_as_unknown_and_shuts_the_guard(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    seg_a(rig).colour_label.set_value("Red")
    with monkeypatch.context() as patched:
        answer_the_put_back(patched, errorCode=code, error="gone")
        env = a_replace(rig)
    assert env["ok"] is False and env["errorCode"] == code
    assert "colour" in env["error"] and env["result"]["colour"]["restored"] is None
    assert env["result"]["colour"]["putBack"]["args"]["values"] == {"colour_label": "Red"}
    assert env["execution"]["op"] == REPLACE and env["retryable"] is False
    refused = rig.do(SET, {"target": sel_at(1), "values": {"comment": "x"}})
    assert refused["ok"] is False and "journal.check" in (refused["hint"] or refused["error"])


def test_a_policy_that_forbids_segment_writes_leaves_the_colour_and_says_so(rig: Rig) -> None:
    seg_a(rig).colour_label.set_value("Red")
    rig.runtime.policy = replace(rig.runtime.policy, allowed_categories=frozenset({"timeline"}))
    env = an_overwrite(rig)
    assert env["ok"] is True, env
    assert look(seg_a(rig))[0] == ""
    assert env["result"]["colour"]["restored"] is False and env["degraded"]


# -- timeline.overwrite: which segment the colour belongs to ---------------------------------------


@pytest.mark.parametrize(("at", "length"), [(A_IN, 12), (A_IN, 30), (15, 5)])
def test_an_overwrite_of_another_range_writes_no_colour_and_lists_what_it_covered(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, at: int, length: int
) -> None:
    seg_a(rig).colour_label.set_value("Red")
    ran = count_runs(monkeypatch)
    env = an_overwrite(rig, at, length)
    assert env["ok"] is True and SET not in ran
    result = env["result"]
    assert result["colour"] is None
    [covered] = result["markedBefore"]
    assert (covered["recordIn"], covered["recordOut"], covered["label"]) == (10, 33, "Red")
    assert any("colour" in note for note in env["degraded"])


def test_an_overwrite_beside_a_coloured_segment_says_nothing_about_it(rig: Rig) -> None:
    seg_a(rig).colour_label.set_value("Red")
    env = an_overwrite(rig, 70, 12)
    assert env["ok"] is True, env
    assert env["result"]["markedBefore"] is None and env["degraded"] == []


def test_a_comment_that_an_overwrite_cleared_is_reported_not_written_back(rig: Rig) -> None:
    seg_a(rig).comment.set_value("check the edge")
    env = an_overwrite(rig)
    assert env["ok"] is True and seg_a(rig).comment.get_value() == ""
    assert env["result"]["clearedComment"] == "check the edge"
    assert any("comment" in note for note in env["degraded"])


def test_the_same_clip_laid_again_on_a_coloured_segment_writes_the_colour_back(rig: Rig) -> None:
    """The layout stays the same: that the marks went is all that shows the overwrite."""
    args = lay_again(rig, colour_label="Red")
    env = rig.do(OVERWRITE, args)
    assert env["ok"] is True, env
    assert look(seg_a(rig)) == ("Red", SEGMENT_COLOURS["Red"])
    assert env["result"]["changed"] is True and env["result"]["colour"]["restored"] is True
    assert any("layout" in warning for warning in env["result"]["warnings"])


def test_the_same_clip_laid_again_says_that_the_comment_went(rig: Rig) -> None:
    args = lay_again(rig, comment="check the edge")
    env = rig.do(OVERWRITE, args)
    assert env["ok"] is True, env
    assert env["result"]["clearedComment"] == "check the edge"


def lay_again(rig: Rig, **marks: str) -> dict[str, Any]:
    """The arguments of an overwrite that was made once; `marks` are then set on its segment."""
    clip = clip_sel(add_media_clip(rig, "newclip", length=A_LENGTH))
    args = {"sequence": S1, "source": clip, "at": A_IN}
    assert rig.do(OVERWRITE, args)["ok"] is True
    for name, value in marks.items():
        getattr(seg_a(rig), name).set_value(value)
    return args


def test_the_same_clip_laid_again_can_be_reverted(rig: Rig) -> None:
    args = lay_again(rig, colour_label="Red", comment="check the edge")
    env = rig.do(OVERWRITE, args)
    assert env["ok"] is True and env["journal"]["changed"] is False
    back = rig.do("journal.revert", {"group": env["journal"]["group"]})
    assert back["ok"] is True, back
    sequence = rig.flame.find_by_wiretap_node_id(back["result"]["restored"]["selector"]["id"])
    segment = sequence.versions[0].tracks[0].segments[1]
    assert look(segment) == ("Red", SEGMENT_COLOURS["Red"])
    assert segment.comment.get_value() == "check the edge"


def test_the_same_clip_laid_again_in_a_plan_writes_the_colour_back(rig: Rig) -> None:
    args = lay_again(rig, colour_label="Red")
    env = rig.do("plan.run", {"steps": [{"op": OVERWRITE, "args": args}]})
    assert env["ok"] is True, env
    assert look(seg_a(rig)) == ("Red", SEGMENT_COLOURS["Red"])


def test_a_noop_whose_marks_could_not_be_read_says_so(rig: Rig) -> None:
    args = lay_again(rig, colour_label="Red")
    seg = seg_a(rig)
    seg.attributes = ["name"]
    del seg.colour_label, seg.colour
    env = rig.do(OVERWRITE, args)
    assert env["errorCode"] == "SILENT_NOOP" and "is not known" in env["error"]
    assert env["result"]["markedBefore"][0]["recordIn"] == A_IN


def test_the_same_clip_laid_again_on_a_segment_without_marks_is_a_silent_noop(rig: Rig) -> None:
    args = lay_again(rig)
    assert rig.do(OVERWRITE, args)["errorCode"] == "SILENT_NOOP"


def test_an_insert_has_no_colour_to_keep(rig: Rig) -> None:
    seg_a(rig).colour_label.set_value("Red")
    clip = add_media_clip(rig, "newclip", length=12)
    env = rig.do("timeline.insert", {"sequence": S1, "source": clip_sel(clip), "at": A_IN})
    assert env["ok"] is True and "colour" not in env["result"]


# -- plan.run and journal.revert -------------------------------------------------------------------


def test_a_bundled_plan_writes_the_colour_back_too(rig: Rig) -> None:
    seg_a(rig).colour_label.set_value("Red")
    clip = add_media_clip(rig, "newclip", length=48)
    args = {"target": a_seg(), "source": clip_sel(clip), "mode": "media_and_fx"}
    env = rig.do("plan.run", {"steps": [{"op": REPLACE, "args": args}]})
    assert env["ok"] is True, env
    assert look(seg_a(rig)) == ("Red", SEGMENT_COLOURS["Red"])


@pytest.mark.parametrize("run", [a_replace, an_overwrite])
def test_one_revert_puts_the_segment_back_with_its_colour(
    rig: Rig, run: Callable[[Rig], dict[str, Any]]
) -> None:
    seg_a(rig).colour_label.set_value("Red")
    env = run(rig)
    assert env["ok"] is True, env
    back = rig.do("journal.revert", {"group": env["journal"]["group"]})
    assert back["ok"] is True, back
    sequence = rig.flame.find_by_wiretap_node_id(back["result"]["restored"]["selector"]["id"])
    segment = sequence.versions[0].tracks[0].segments[1]
    assert (segment.source_name, *look(segment)) == ("clip1", "Red", SEGMENT_COLOURS["Red"])


# -- what a plan shows, and what the write is given ------------------------------------------------


def replace_step(rig: Rig) -> dict[str, Any]:
    clip = add_media_clip(rig, "newclip", length=48)
    args = {"target": a_seg(), "source": clip_sel(clip), "mode": "media_and_fx"}
    return {"op": REPLACE, "args": args}


def test_a_loop_writes_the_colour_back_too(rig: Rig) -> None:
    seg_a(rig).colour_label.set_value("Red")
    args = {"items": [{"name": "one"}], "key": "name", "steps": [replace_step(rig)]}
    listed = rig.do("plan.for_each", {**args, "dry_run": True})
    env = rig.do("plan.for_each", {**args, "approve": listed["result"]["digest"]})
    assert env["ok"] is True, env
    assert look(seg_a(rig))[0] == "Red"


@pytest.mark.parametrize("detail", ["summary", "brief"])
def test_a_plan_that_shows_briefs_still_says_how_to_put_the_colour_back(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, detail: str
) -> None:
    seg_a(rig).colour_label.set_value("Red")
    answer_the_put_back(monkeypatch, errorCode="FLAME_API_ERROR", error="no " * 200)
    env = rig.do("plan.run", {"steps": [replace_step(rig)], "result_detail": detail})
    [step] = env["result"]["steps"]
    [note] = step["degraded"]
    assert SET in note[:200] and '{"colour_label": "Red"}' in note and "record_in 10" in note


def test_a_plan_stops_at_a_colour_write_without_an_answer(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    seg_a(rig).colour_label.set_value("Red")
    answer_the_put_back(monkeypatch, errorCode="BRIDGE_LOST", error="gone")
    after = {"op": "timeline.cut", "args": {"sequence": S1, "at": 45, "track": 0}}
    before = len(rig.handles["s1"].versions[0].tracks[0].segments)
    env = rig.do("plan.run", {"steps": [replace_step(rig), after]})
    assert env["ok"] is False
    assert len(rig.handles["s1"].versions[0].tracks[0].segments) == before


@pytest.mark.parametrize("detail", ["summary", "brief"])
def test_a_plan_that_shows_briefs_still_says_what_an_overwrite_cleared(
    rig: Rig, detail: str
) -> None:
    seg_a(rig).comment.set_value("check the edge")
    clip = add_media_clip(rig, "newclip", length=30)
    args = {"sequence": S1, "source": clip_sel(clip), "at": A_IN}
    steps = [{"op": OVERWRITE, "args": args}]
    env = rig.do("plan.run", {"steps": steps, "result_detail": detail})
    [step] = env["result"]["steps"]
    assert any("comment" in note for note in step["degraded"])
    assert step["brief"]["markedBefore"][0]["comment"] == "check the edge"


@pytest.mark.parametrize("run", [a_replace, an_overwrite])
def test_the_write_is_ascii_and_compares_with_the_cleared_colour(
    rig: Rig, run: Callable[[Rig], dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[dict[str, Any]] = []
    original = execution.run_op

    def run_op(op: Any, args: Any, **kw: Any) -> dict[str, Any]:
        if op.name == SET:
            seen.append(args)
        env = original(op, args, **kw)
        for key in ("position", "placed"):
            if op.name in (REPLACE, OVERWRITE) and env["result"].get(key):
                env["result"][key]["selector"]["expect_source_name"] = "\u7d20\u6750"
        return env

    monkeypatch.setattr(execution, "run_op", run_op)
    seg_a(rig).colour_label.set_value("Red")
    env = run(rig)
    assert env["result"]["colour"]["restored"] is True, env
    [args] = seen
    assert "expect_source_name" not in args["target"]
    assert args["_expected"] == {"colour_label": ""}


def test_a_label_that_is_not_ascii_is_written_back_as_rgb(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(SEGMENT_COLOURS, "\u8d64", (0.4, 0.1, 0.1))
    seg_a(rig).colour_label.set_value("\u8d64")
    env = a_replace(rig)
    assert env["result"]["colour"]["restored"] is True, env
    assert look(seg_a(rig)) == ("", (0.4, 0.1, 0.1))


def test_a_colour_of_which_only_one_half_can_be_read_is_not_taken_for_none(rig: Rig) -> None:
    seg = seg_a(rig)
    seg.attributes = [name for name in seg.attributes if name != "colour"]
    del seg.colour
    env = an_overwrite(rig, A_IN, 30)
    assert env["result"]["markedBefore"][0]["rgb"] is None and env["degraded"]


def test_a_comment_of_the_new_segment_is_not_reported_as_cleared(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    seg_a(rig).comment.set_value("old")
    original = PySequence.overwrite

    def overwrite(self: PySequence, *args: Any) -> Any:
        done = original(self, *args)
        seg_a(rig).comment.set_value("new")
        return done

    monkeypatch.setattr(PySequence, "overwrite", overwrite)
    env = an_overwrite(rig)
    assert env["result"]["clearedComment"] is None and env["degraded"] == []
