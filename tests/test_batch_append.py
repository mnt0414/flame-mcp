"""`batch.append_setup`: the nodes of a setup file added to the current Batch group and renamed to
`prefix` + their names, run through the real Runtime over the fake Flame tree."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from fake_media_tree import PyBatch, PyNode
from journal_test_helpers import BG1, Rig, make_rig

OP = "batch.append_setup"
ORIGINAL = ["blur1", "comp1", "exposure1", "action1"]


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Rig:
    made = make_rig(monkeypatch, tmp_path)
    desktop = made.flame.projects.current_project.current_workspace.desktop
    desktop.current_batch_group = made.handles["bg1"]
    return made


@pytest.fixture
def setup_path(rig: Rig, tmp_path: Path) -> str:
    group(rig).save_setup(str(tmp_path / "source"))
    return str(tmp_path / "source.batch")


def group(rig: Rig) -> PyBatch:
    batch: PyBatch = rig.handles["bg1"]
    return batch


def names(rig: Rig) -> list[str]:
    return [str(n.name.get_value()) for n in group(rig).nodes]


def append(rig: Rig, path: str, prefix: str = "x_", **target: Any) -> dict[str, Any]:
    return rig.do(OP, {"target": target or BG1, "path": path, "prefix": prefix})


def test_adds_the_nodes_and_renames_every_one_with_the_prefix(rig: Rig, setup_path: str) -> None:
    env = append(rig, setup_path)

    assert env["ok"] is True, env
    result = env["result"]
    assert result["addedCount"] == 4 and result["returned"] is True and result["sameName"] == []
    assert [row["was"] for row in result["added"]] == ["blur1", "comp1", "exposure1", "action2"]
    assert [row["name"] for row in result["added"]] == ["x_" + r["was"] for r in result["added"]]
    assert {"type", "pos"} <= set(result["added"][0])
    assert names(rig) == ORIGINAL + [row["name"] for row in result["added"]]
    assert result["reelsBefore"] == [] and result["reelsAfter"] == []
    assert env["journal"]["revert"]["op"] == "journal.revert"


def test_revert_takes_the_added_nodes_away(rig: Rig, setup_path: str) -> None:
    env = append(rig, setup_path)

    out = rig.do("journal.revert", {"group": env["journal"]["group"]})

    assert out["ok"] is True, out
    assert names(rig) == ORIGINAL


@pytest.mark.parametrize("prefix", ["1x", "_x", "x-y", "x y", "a" * 25])
def test_a_prefix_outside_the_pattern_is_refused(rig: Rig, setup_path: str, prefix: str) -> None:
    env = append(rig, setup_path, prefix)

    assert env["errorCode"] == "INVALID_ARGS", env
    assert rig.records() == [] and rig.exec.labels() == []


@pytest.mark.parametrize("name", ["missing.batch", "folder.batch"])
def test_a_path_that_is_not_a_file_is_refused_before_flame(
    rig: Rig, setup_path: str, name: str
) -> None:
    Path(setup_path).with_name("folder.batch").mkdir()

    env = append(rig, str(Path(setup_path).with_name(name)))

    assert env["errorCode"] == "PRECONDITION_UNMET", env
    assert rig.records() == [] and rig.exec.labels() == []


def test_a_path_without_the_batch_extension_is_refused_before_flame(
    rig: Rig, setup_path: str
) -> None:
    other = Path(setup_path).with_suffix(".setup")
    other.write_text("x", encoding="utf-8")

    env = append(rig, str(other))

    assert env["errorCode"] == "INVALID_ARGS", env
    assert rig.records() == [] and rig.exec.labels() == []


def test_the_target_is_described_as_the_current_group(rig: Rig) -> None:
    op = rig.registry.get(OP)
    assert op is not None
    [target] = [p for p in op.params if p.name == "target"]
    assert "must be the current" in target.description


def test_a_relative_path_is_refused(rig: Rig) -> None:
    assert append(rig, "source.batch")["errorCode"] == "INVALID_ARGS"


def test_a_file_that_is_gone_when_flame_runs_is_not_appended(rig: Rig, setup_path: str) -> None:
    def remove(label: str | None) -> None:
        if label == OP:
            Path(setup_path).unlink()

    rig.exec.before_run = remove

    env = append(rig, setup_path)

    assert env["errorCode"] == "PRECONDITION_UNMET", env
    assert "NOT called" in env["error"] and names(rig) == ORIGINAL


def test_a_name_that_starts_with_the_prefix_is_refused_before_the_checkpoint(
    rig: Rig, setup_path: str
) -> None:
    env = append(rig, setup_path, "comp")

    assert env["errorCode"] == "PRECONDITION_UNMET", env
    assert "comp1" in env["error"]
    assert rig.records() == [] and names(rig) == ORIGINAL


def test_a_group_that_is_not_current_is_refused(rig: Rig, setup_path: str) -> None:
    env = append(rig, setup_path, kind="batch", name="BG2")

    assert env["errorCode"] == "PRECONDITION_UNMET", env
    assert "current" in env["error"] and rig.records() == []


def test_no_new_node_is_a_silent_noop(
    rig: Rig, setup_path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(group(rig), "append_setup", lambda path, confirm=True: True)

    env = append(rig, setup_path)

    assert env["errorCode"] == "SILENT_NOOP", env
    assert env["result"]["addedCount"] == 0


def test_a_raise_that_adds_nothing_is_a_flame_error(
    rig: Rig, setup_path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(path: str, confirm: bool = True) -> bool:
        raise RuntimeError("no")

    monkeypatch.setattr(group(rig), "append_setup", fail)

    env = append(rig, setup_path)

    assert env["errorCode"] == "FLAME_API_ERROR", env
    assert not env["error"].startswith("partial:")


def test_nodes_added_by_a_call_that_does_not_answer_true_are_not_renamed(
    rig: Rig, setup_path: str
) -> None:
    group(rig).append_returns = False

    env = append(rig, setup_path)

    assert env["errorCode"] == "FLAME_API_ERROR", env
    assert env["error"].startswith("partial:")
    assert env["result"]["renamed"] == [] and len(env["result"]["notRenamed"]) == 4
    assert len(names(rig)) == 8 and not any(n.startswith("x_") for n in names(rig))


def test_existing_nodes_that_moved_mean_nothing_is_renamed(
    rig: Rig, setup_path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    bg = group(rig)
    original = bg.append_setup

    def in_front(path: str, confirm: bool = True) -> bool:
        original(path, confirm=confirm)
        bg.nodes = bg.nodes[::-1]
        return True

    monkeypatch.setattr(bg, "append_setup", in_front)

    env = append(rig, setup_path)

    assert env["error"].startswith("partial:"), env
    assert env["result"]["renamed"] == [] and env["result"]["added"] == []
    assert not any(n.startswith("x_") for n in names(rig))


class Stubborn(PyNode):
    def __setattr__(self, name: str, value: Any) -> None:
        if name == "name" and "name" in self.__dict__:
            raise RuntimeError("cannot rename")
        super().__setattr__(name, value)


def test_a_rename_that_fails_is_partial_and_revertible(
    rig: Rig, setup_path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    bg = group(rig)
    original = bg.append_setup

    def with_stubborn(path: str, confirm: bool = True) -> bool:
        original(path, confirm=confirm)
        bg.nodes[-1].__class__ = Stubborn
        return True

    monkeypatch.setattr(bg, "append_setup", with_stubborn)

    env = append(rig, setup_path)

    assert env["errorCode"] == "FLAME_API_ERROR", env
    assert env["error"].startswith("partial:")
    result = env["result"]
    assert result["renamed"] == ["x_blur1", "x_comp1", "x_exposure1"]
    [left] = result["notRenamed"]
    assert (left["was"], left["wanted"], left["now"]) == ("action2", "x_action2", "action2")
    assert "cannot rename" in left["error"]
    assert len(result["added"]) == 4
    out = rig.do("journal.revert", {"group": env["journal"]["group"]})
    assert out["ok"] is True and names(rig) == ORIGINAL, out


@pytest.mark.parametrize("code", ["TIMEOUT", "BRIDGE_LOST"])
def test_an_unknown_end_is_not_retried(rig: Rig, setup_path: str, code: str) -> None:
    rig.exec.fault(OP, code, when="after")

    env = append(rig, setup_path)

    assert env["errorCode"] == code, env
    assert rig.exec.labels().count(OP) == 1


def test_a_plan_can_connect_an_added_node_late(rig: Rig, setup_path: str) -> None:
    steps = [
        {"op": OP, "args": {"target": BG1, "path": setup_path, "prefix": "x_"}},
        {
            "op": "node.connect",
            "args": {
                "source": {"kind": "node", "batch": BG1, "name": "blur1"},
                "target": {"kind": "node", "batch": BG1, "name": "x_comp1"},
            },
            "late": True,
        },
    ]

    env = rig.do("plan.run", {"steps": steps})

    assert env["ok"] is True, env
    assert sum(r["type"] == "checkpoint" for r in rig.records()) == 1
    assert "x_comp1" in names(rig)


def before_the_run(rig: Rig, change: Callable[[], None]) -> None:
    def hook(label: str | None) -> None:
        if label == OP:
            change()

    rig.exec.before_run = hook


def test_a_group_that_stopped_being_current_is_not_appended_to(rig: Rig, setup_path: str) -> None:
    desktop = rig.flame.projects.current_project.current_workspace.desktop

    def switch() -> None:
        desktop.current_batch_group = rig.handles["bg2"]

    before_the_run(rig, switch)

    env = append(rig, setup_path)

    assert env["errorCode"] == "PRECONDITION_UNMET", env
    assert "NOT called" in env["error"] and names(rig) == ORIGINAL


def test_a_prefixed_name_that_appeared_before_the_run_is_not_appended_to(
    rig: Rig, setup_path: str
) -> None:
    bg = group(rig)

    def add() -> None:
        bg.nodes = [*bg.nodes, PyNode("x_late", "Blur")]

    before_the_run(rig, add)

    env = append(rig, setup_path)

    assert env["errorCode"] == "PRECONDITION_UNMET", env
    assert "NOT called" in env["error"] and names(rig) == [*ORIGINAL, "x_late"]


def after_the_append(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, change: Callable[[PyBatch], None]
) -> None:
    bg = group(rig)
    original = bg.append_setup

    def changed(path: str, confirm: bool = True) -> Any:
        returned = original(path, confirm=confirm)
        change(bg)
        return returned

    monkeypatch.setattr(bg, "append_setup", changed)


def test_nodes_of_one_name_that_swapped_places_mean_nothing_is_renamed(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bg = group(rig)
    twin = PyNode("blur1", "Blur", pos=(100.0, 0.0))
    twin._owner = bg
    bg.nodes = [*bg.nodes, twin]
    bg.save_setup(str(tmp_path / "twins"))

    def swap(batch: PyBatch) -> None:
        nodes = list(batch.nodes)
        nodes[0], nodes[4] = nodes[4], nodes[0]
        batch.nodes = nodes

    after_the_append(rig, monkeypatch, swap)

    env = append(rig, str(tmp_path / "twins.batch"))

    assert env["error"].startswith("partial:"), env
    assert env["result"]["renamed"] == []
    assert not any(n.startswith("x_") for n in names(rig))


def test_two_added_nodes_of_one_name_are_told_with_a_note(rig: Rig, tmp_path: Path) -> None:
    bg = group(rig)
    twin = PyNode("blur1", "Blur", pos=(100.0, 0.0))
    twin._owner = bg
    bg.nodes = [*bg.nodes, twin]
    bg.save_setup(str(tmp_path / "twins"))

    env = append(rig, str(tmp_path / "twins.batch"))

    assert env["ok"] is True, env
    assert env["result"]["sameName"] == ["x_blur1"]
    assert any("x_blur1" in note and "pos" in note for note in env["degraded"])
    assert "degradedNotes" not in env["result"]


def test_a_raise_after_nodes_were_added_is_partial(
    rig: Rig, setup_path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(batch: PyBatch) -> None:
        raise RuntimeError("half way")

    after_the_append(rig, monkeypatch, fail)

    env = append(rig, setup_path)

    assert env["errorCode"] == "FLAME_API_ERROR", env
    assert env["error"].startswith("partial:") and "half way" in env["error"]
    assert env["result"]["addedCount"] == 4 and env["result"]["renamed"] == []


def test_a_read_that_raises_after_the_append_is_partial(
    rig: Rig, setup_path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    after_the_append(rig, monkeypatch, lambda batch: setattr(batch, "reels", None))

    env = append(rig, setup_path)

    assert env["errorCode"] == "FLAME_API_ERROR", env
    assert env["error"].startswith("partial:") and "journal.revert" in env["error"]
    assert env["result"]["addedCount"] == 4


def test_after_a_timeout_journal_check_opens_writes_and_revert_takes_the_nodes_away(
    rig: Rig, setup_path: str
) -> None:
    rig.exec.fault(OP, "TIMEOUT", when="after")
    env = append(rig, setup_path)
    group_id = env["journal"]["group"]

    [entry] = rig.do("journal.check")["result"]["checked"]

    assert entry["verdict"] == "diverged"
    assert rig.do("journal.revert", {"group": group_id})["errorCode"] == "CONFLICT"
    out = rig.do("journal.revert", {"group": group_id, "force": True})
    assert out["ok"] is True and names(rig) == ORIGINAL, out


def test_a_partial_append_stops_a_plan_and_the_plan_is_revertible(
    rig: Rig, setup_path: str
) -> None:
    group(rig).append_returns = False
    steps = [
        {"op": OP, "args": {"target": BG1, "path": setup_path, "prefix": "x_"}},
        {"op": "node.create", "args": {"target": BG1, "type": "Blur", "name": "after"}},
    ]

    env = rig.do("plan.run", {"steps": steps})

    assert env["ok"] is False and env["result"]["stoppedAt"] == 0, env
    assert env["partial"] == {"done": 0, "failed": 1, "notRun": 1}
    out = rig.do("journal.revert", {"group": env["journal"]["group"]})
    assert out["ok"] is True and names(rig) == ORIGINAL, out
