"""Tests `journal.purge_checkpoints` with kind='batch': the saved Batch setups on disk.

What is deleted is what a dry run listed, only entries that batch.checkpoint named, only when they
are old enough, and never one that an open write may still need. Flame is not called."""

from __future__ import annotations

import os
import shutil
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from flame_mcp import batch_purge, checkpoints
from flame_mcp.policy import Policy
from journal_test_helpers import BG1, Rig, make_rig
from rig_fixtures import rig_fixture

PURGE = "journal.purge_checkpoints"
DAY = 86_400

rig = rig_fixture(make_rig)


def folder(rig: Rig) -> Path:
    path: Path = rig.runtime.journal.directory / "checkpoints"
    path.mkdir(parents=True, exist_ok=True)
    return path


def saved(rig: Rig, number: int, *, days: float) -> str:
    """A saved setup of `days` ago that no journal record names (100 + 10 bytes)."""
    checkpoint_id = f"c_{number:012x}"
    file = folder(rig) / f"flame_mcp_{checkpoint_id}.batch"
    tree = folder(rig) / f"flame_mcp_{checkpoint_id}"
    file.write_bytes(b"x" * 100)
    tree.mkdir()
    (tree / "node.setup").write_bytes(b"y" * 10)
    then = time.time() - days * DAY
    os.utime(file, (then, then))
    os.utime(tree, (then, then))
    return checkpoint_id


def checkpointed(rig: Rig, monkeypatch: pytest.MonkeyPatch, *, days: float = 40) -> str:
    """A setup batch.checkpoint saved, that it and its record say is `days` old."""
    then = time.time() - days * DAY
    with monkeypatch.context() as patch:
        stamp = datetime.fromtimestamp(then, UTC).isoformat()
        patch.setattr(checkpoints, "now_iso", lambda: stamp)
        checkpoint = str(rig.do("batch.checkpoint", {"target": BG1})["result"]["checkpoint"])
    age(rig, checkpoint, days)
    return checkpoint


def age(rig: Rig, checkpoint: str, days: float) -> None:
    then = time.time() - days * DAY
    for path in folder(rig).glob(f"flame_mcp_{checkpoint}*"):
        os.utime(path, (then, then))


def another_server(rig: Rig) -> None:
    """The next call is one of a server that did not see the lost answer, only the journal."""
    for block in rig.runtime.guard.blocked():
        rig.runtime.guard.release(block.intent_id)


def names(rig: Rig) -> list[str]:
    return sorted(p.name for p in folder(rig).iterdir())


def purge(rig: Rig, **args: Any) -> dict[str, Any]:
    env: dict[str, Any] = rig.do(PURGE, {"kind": "batch", **args})
    return env


def purge_for_real(rig: Rig, **args: Any) -> dict[str, Any]:
    token = purge(rig, **args)["result"]["token"]
    return purge(rig, **args, dry_run=False, token=token)


def test_a_dry_run_lists_the_old_setups_and_deletes_nothing(rig: Rig) -> None:
    old = saved(rig, 1, days=40)
    saved(rig, 2, days=5)
    before = names(rig)
    result = purge(rig)["result"]
    assert [r["id"] for r in result["candidates"]] == [old]
    assert (result["count"], result["bytes"], result["recorded"]) == (1, 110, 0)
    assert result["byBatch"][0]["batch"] is None and result["byBatch"][0]["count"] == 1
    assert names(rig) == before and rig.records() == [] and rig.exec.calls == []


def test_a_real_run_deletes_the_file_and_the_folder_of_what_was_listed(rig: Rig) -> None:
    old = saved(rig, 1, days=40)
    new = saved(rig, 2, days=5)
    env = purge_for_real(rig)
    assert env["ok"] is True and env["affected"] == 1, env
    assert (env["result"]["purgedCount"], env["result"]["purgedBytes"]) == (1, 110)
    assert names(rig) == [f"flame_mcp_{new}", f"flame_mcp_{new}.batch"]
    (record,) = rig.records()
    assert (record["type"], record["kind"], record["purged"]) == ("purge", "batch", [old])
    assert rig.exec.calls == []


def test_a_real_run_needs_the_token_of_the_same_list(rig: Rig) -> None:
    saved(rig, 1, days=40)
    assert purge(rig, dry_run=False)["errorCode"] == "PRECONDITION_UNMET"
    token = purge(rig)["result"]["token"]
    saved(rig, 2, days=50)
    before = names(rig)
    assert purge(rig, dry_run=False, token=token)["errorCode"] == "PRECONDITION_UNMET"
    assert names(rig) == before


def test_what_batch_checkpoint_did_not_name_is_never_deleted(rig: Rig, tmp_path: Path) -> None:
    outside = tmp_path / "mine"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    here = folder(rig)
    (here / "my_comp.batch").write_text("mine")
    (here / "flame_mcp_c_00000000000G.batch").write_text("mine")
    (here / "flame_mcp_c_0000000000aa").symlink_to(outside)
    (here / "flame_mcp_c_0000000000bb").write_text("a file where a folder belongs")
    then = time.time() - 90 * DAY
    for path in here.iterdir():
        os.utime(path, (then, then), follow_symlinks=False)
    before = names(rig)
    result = purge_for_real(rig)["result"]
    assert result["count"] == 0 and sorted(result["unknown"]) == before
    assert names(rig) == before and (outside / "keep.txt").read_text() == "keep"


def test_a_link_inside_a_saved_setup_does_not_take_what_it_points_to(
    rig: Rig, tmp_path: Path
) -> None:
    outside = tmp_path / "plates"
    outside.mkdir()
    (outside / "a.exr").write_bytes(b"z" * 5000)
    old = saved(rig, 1, days=40)
    tree = folder(rig) / f"flame_mcp_{old}"
    (tree / "link").symlink_to(outside)
    then = time.time() - 40 * DAY
    os.utime(tree, (then, then))
    assert purge(rig)["result"]["bytes"] < 5000
    assert purge_for_real(rig)["ok"] is True
    assert names(rig) == [] and (outside / "a.exr").exists()


def test_a_recorded_setup_is_as_old_as_its_record_when_that_is_newer(rig: Rig) -> None:
    env = rig.do("batch.checkpoint", {"target": BG1})
    age(rig, env["result"]["checkpoint"], 90)
    assert Path(env["result"]["path"]).exists() and purge(rig)["result"]["count"] == 0


def test_a_setup_the_journal_still_names_is_counted_with_its_group(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkpointed(rig, monkeypatch)
    result = purge(rig)["result"]
    (row,) = result["candidates"]
    assert result["recorded"] == 1 and row["recorded"] is True and row["batch"] == "BG1"


def test_the_undo_of_a_write_with_no_known_end_is_held(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    then = datetime.fromtimestamp(time.time() - 40 * DAY, UTC).isoformat()
    monkeypatch.setattr(checkpoints, "now_iso", lambda: then)
    rig.exec.fault("node.create", "BRIDGE_LOST", when="after")
    assert rig.do("node.create", {"target": BG1, "type": "Blur"})["ok"] is False
    assert purge(rig)["ok"] is False  # this server refuses every write
    another_server(rig)
    (checkpoint,) = {p.stem.removeprefix("flame_mcp_") for p in folder(rig).glob("*.batch")}
    age(rig, checkpoint, 40)
    result = purge(rig)["result"]
    assert (result["count"], result["held"]) == (0, [checkpoint])


@pytest.mark.parametrize("op", ["journal.restore_checkpoint", "batch.load_setup"])
def test_the_setup_that_a_load_with_no_known_end_reads_is_held(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, op: str
) -> None:
    checkpoint = checkpointed(rig, monkeypatch)
    path = str(folder(rig) / f"flame_mcp_{checkpoint}.batch")
    args = {"checkpoint": checkpoint} if op.startswith("journal") else {"target": BG1, "path": path}
    rig.exec.fault("batch.load_setup", "BRIDGE_LOST", when="after")
    env = rig.do(op, args)
    assert env["ok"] is False and env["errorCode"] == "BRIDGE_LOST", env
    another_server(rig)
    result = purge(rig)["result"]
    assert (result["count"], result["held"]) == (0, [checkpoint])


def test_a_journal_that_cannot_be_read_stops_the_purge(rig: Rig) -> None:
    saved(rig, 1, days=40)
    rig.do("batch.checkpoint", {"target": BG1})
    (file,) = rig.runtime.journal.files()
    file.chmod(0)
    try:
        env = purge(rig)
    finally:
        file.chmod(0o600)
    assert env["ok"] is False and env["errorCode"] == "PRECONDITION_UNMET"


def test_a_journal_folder_that_cannot_be_listed_stops_the_purge(rig: Rig) -> None:
    saved(rig, 1, days=40)
    directory = rig.runtime.journal.directory
    directory.chmod(0o300)
    try:
        env = purge(rig)
    finally:
        directory.chmod(0o700)
    assert env["ok"] is False and env["errorCode"] == "PRECONDITION_UNMET", env


def test_a_broken_line_in_the_journal_stops_a_real_run(rig: Rig) -> None:
    old = saved(rig, 1, days=40)
    rig.do("batch.checkpoint", {"target": BG1})
    (file,) = rig.runtime.journal.files()
    with file.open("a", encoding="utf-8") as out:
        out.write('{"type": "intent", "id"\n')
    assert purge(rig)["result"]["journalSkippedLines"] == 1
    env = purge_for_real(rig)
    assert env["errorCode"] == "PRECONDITION_UNMET" and "cannot be read" in env["error"]
    assert f"flame_mcp_{old}.batch" in names(rig)


def test_a_setup_of_the_last_day_cannot_be_asked_for(rig: Rig) -> None:
    env = purge(rig, older_than_days=0)
    assert env["errorCode"] == "INVALID_ARGS" and "at least 1" in env["error"]
    assert purge(rig, older_than_days=10**9)["result"]["count"] == 0


def test_a_deleted_setup_is_listed_as_purged_and_a_restore_says_it(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkpoint = checkpointed(rig, monkeypatch)
    assert purge_for_real(rig)["ok"] is True
    env = rig.do("journal.restore_checkpoint", {"checkpoint": checkpoint})
    assert env["errorCode"] == "PRECONDITION_UNMET" and "was purged" in env["error"], env
    (row,) = rig.do("journal.list_checkpoints", {})["result"]["items"]
    assert row["purged"] is True and row["purgedAt"]


def test_a_setup_with_a_linked_half_is_left_whole(rig: Rig, tmp_path: Path) -> None:
    old = saved(rig, 1, days=40)
    tree = folder(rig) / f"flame_mcp_{old}"
    shutil.move(tree, tmp_path / "moved")
    tree.symlink_to(tmp_path / "moved")
    before = names(rig)
    assert purge_for_real(rig)["result"]["unknown"] == before
    assert names(rig) == before


def test_a_setup_that_cannot_be_read_is_named_and_the_others_go(rig: Rig) -> None:
    shut = saved(rig, 1, days=50)
    saved(rig, 2, days=40)
    tree = folder(rig) / f"flame_mcp_{shut}"
    tree.chmod(0)
    try:
        result = purge_for_real(rig)["result"]
    finally:
        tree.chmod(0o700)
    assert [r["id"] for r in result["unreadable"]] == [shut] and result["purgedCount"] == 1
    assert names(rig) == [f"flame_mcp_{shut}", f"flame_mcp_{shut}.batch"]


@pytest.mark.parametrize("others", [0, 1])
def test_a_setup_cut_off_half_way_is_said_and_is_a_candidate_again(rig: Rig, others: int) -> None:
    stuck = saved(rig, 1, days=50)
    for number in range(others):
        saved(rig, 2 + number, days=40)
    tree = folder(rig) / f"flame_mcp_{stuck}"
    locked = tree / "locked"
    locked.mkdir()
    (locked / "a.setup").write_text("a")
    age(rig, stuck, 50)
    locked.chmod(0o500)
    try:
        env = purge_for_real(rig)
    finally:
        locked.chmod(0o700)
    assert env["errorCode"] == "FLAME_API_ERROR" and env["error"].startswith("partial:"), env
    (row,) = env["result"]["notDeleted"]
    assert row["id"] == stuck and row["usable"] is False
    assert stuck in rig.records()[-1]["purged"] and env["result"]["purgedCount"] == others
    assert names(rig) == [f"flame_mcp_{stuck}"]
    assert purge_for_real(rig)["result"]["purgedCount"] == 1
    assert names(rig) == []


def test_a_folder_that_lets_nothing_go_deletes_nothing(rig: Rig) -> None:
    old = saved(rig, 1, days=50)
    folder(rig).chmod(0o500)
    try:
        env = purge_for_real(rig)
    finally:
        folder(rig).chmod(0o700)
    assert env["errorCode"] == "PRECONDITION_UNMET" and env["result"]["notDeleted"][0]["usable"]
    assert names(rig) == [f"flame_mcp_{old}", f"flame_mcp_{old}.batch"] and rig.records() == []


def test_a_read_only_server_refuses_it(rig: Rig) -> None:
    rig.runtime.policy = Policy.from_env({"FLAME_MCP_READONLY": "1"})
    assert purge(rig)["errorCode"] == "POLICY_DENIED"


def test_a_long_list_is_cut_but_counted_and_covered_by_the_token(rig: Rig) -> None:
    for number in range(batch_purge.MAX_LISTED + 1):
        saved(rig, number, days=40)
    result = purge(rig)["result"]
    assert result["count"] == batch_purge.MAX_LISTED + 1 and result["candidatesTruncated"] is True
    assert len(result["candidates"]) == batch_purge.MAX_LISTED
    assert purge_for_real(rig)["result"]["purgedCount"] == batch_purge.MAX_LISTED + 1


def test_groups_choose_timeline_checkpoints_only(rig: Rig) -> None:
    env = purge(rig, groups=["g_1"])
    assert env["errorCode"] == "INVALID_ARGS" and "kind" in env["error"]


def test_no_folder_is_an_empty_list(rig: Rig) -> None:
    assert purge(rig)["result"]["count"] == 0


def named(rig: Rig, number: int, batch: str, *, days: float) -> str:
    """A saved setup of `days` ago that the journal records for the Batch group `batch`."""
    checkpoint_id = saved(rig, number, days=days)
    stamp = datetime.fromtimestamp(time.time() - days * DAY, UTC).isoformat()
    rig.runtime.journal.append(
        {
            "type": "checkpoint",
            "id": checkpoint_id,
            "ts": stamp,
            "kind": "batch",
            "batch": {"name": batch},
        }
    )
    return checkpoint_id


def test_a_prefix_keeps_only_the_setups_of_the_groups_that_start_with_it(rig: Rig) -> None:
    mine = named(rig, 1, "test_a", days=40)
    other = named(rig, 2, "shot_test_", days=40)
    unnamed = saved(rig, 3, days=40)
    result = purge(rig, batch_prefix="test_")["result"]
    assert [r["id"] for r in result["candidates"]] == [mine]
    assert (result["batchPrefix"], result["count"], result["unnamedCount"]) == ("test_", 1, 1)
    env = purge_for_real(rig, batch_prefix="test_")
    assert env["ok"] is True and env["result"]["purgedCount"] == 1, env
    left = {n.removeprefix("flame_mcp_").removesuffix(".batch") for n in names(rig)}
    assert left == {other, unnamed}
    record = next(r for r in rig.records() if r["type"] == "purge")
    assert record["batchPrefix"] == "test_" and record["purged"] == [mine]


def test_a_purge_without_a_prefix_says_nothing_of_one(rig: Rig) -> None:
    saved(rig, 1, days=40)
    result = purge_for_real(rig)["result"]
    assert "batchPrefix" not in result and "unnamedCount" not in result
    (record,) = rig.records()
    assert "batchPrefix" not in record


@pytest.mark.parametrize("real", [{}, {"batch_prefix": "test_a"}])
def test_the_token_is_bound_to_the_prefix(rig: Rig, real: dict[str, str]) -> None:
    named(rig, 1, "test_a", days=40)
    token = purge(rig, batch_prefix="test_")["result"]["token"]
    before = names(rig)
    env = purge(rig, **real, dry_run=False, token=token)
    assert env["errorCode"] == "PRECONDITION_UNMET" and names(rig) == before, env


@pytest.mark.parametrize(
    "args",
    [
        {"batch_prefix": ""},
        {"batch_prefix": "caf\u00e9_"},
        {"batch_prefix": "test_", "kind": "timeline"},
        {"batch_prefix": "test_", "older_than_days": -1},
        {"older_than_days": 0},
        {"batch_prefix": "tes", "older_than_days": 0},
    ],
)
def test_a_prefix_that_cannot_be_used_is_invalid_args(rig: Rig, args: dict[str, Any]) -> None:
    named(rig, 1, "test_a", days=40)
    before = names(rig)
    assert purge(rig, **args)["errorCode"] == "INVALID_ARGS"
    assert names(rig) == before and rig.exec.calls == []


def test_a_short_prefix_is_enough_for_setups_older_than_a_day(rig: Rig) -> None:
    mine = named(rig, 1, "test_a", days=40)
    result = purge(rig, batch_prefix="t", older_than_days=1)["result"]
    assert [r["id"] for r in result["candidates"]] == [mine]
    assert result["lastDay"] == {"count": 0, "bytes": 0, "recorded": 0, "batches": []}


def test_with_a_prefix_zero_days_takes_today_and_says_what_that_costs(rig: Rig) -> None:
    today = named(rig, 1, "test_a", days=0.1)
    old = named(rig, 2, "test_a", days=40)
    env = purge(rig, batch_prefix="test", older_than_days=0)
    result = env["result"]
    assert [r["id"] for r in result["candidates"]] == [old, today]
    assert result["lastDay"] == {"count": 1, "bytes": 110, "recorded": 1, "batches": ["test_a"]}
    (line,) = env["degraded"]
    assert "last day" in line and "journal.revert" in line
    done = purge_for_real(rig, batch_prefix="test", older_than_days=0)
    assert done["affected"] == 2 and done["degraded"] == [] and names(rig) == []


def test_zero_days_leaves_what_was_saved_a_moment_ago(rig: Rig) -> None:
    named(rig, 1, "test_a", days=5 / 1440)
    settled = named(rig, 2, "test_a", days=15 / 1440)
    result = purge(rig, batch_prefix="test", older_than_days=0)["result"]
    assert [r["id"] for r in result["candidates"]] == [settled]


def test_zero_days_still_holds_what_an_open_write_uses(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(batch_purge, "SETTLING", timedelta(0))
    rig.exec.fault("node.create", "BRIDGE_LOST", when="after")
    assert rig.do("node.create", {"target": BG1, "type": "Blur"})["ok"] is False
    another_server(rig)
    (checkpoint,) = {p.stem.removeprefix("flame_mcp_") for p in folder(rig).glob("*.batch")}
    rig.runtime.journal.append(
        {
            "type": "checkpoint",
            "id": checkpoint,
            "ts": datetime.now(UTC).isoformat(),
            "kind": "batch",
            "batch": {"name": "test_held"},
        }
    )
    result = purge(rig, batch_prefix="test", older_than_days=0)["result"]
    assert (result["count"], result["held"]) == (0, [checkpoint])
