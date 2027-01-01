"""A listing cut by the default `limit` says so: `result.nextOffset` and one `degraded` line."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from fake_media_tree import FakeFlame, PyLibrary
from flame_mcp import execution, transport
from flame_mcp import server as server_mod
from flame_mcp.envelope import build_envelope
from flame_mcp.journal import Journal
from flame_mcp.ops import register_all
from flame_mcp.policy import Policy
from flame_mcp.registry import Registry
from flame_mcp.runtime import Runtime
from journal_test_helpers import FakeBridge, ScriptedExec

NOTE = (
    "50 of 51 items returned (default limit 50): more follow. Continue with offset=50, "
    "or pass limit (up to 500)."
)


def make_runtime(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, count: int) -> Runtime:
    libs = [PyLibrary(f"Lib{i}", uid=f"u{i}", wiretap_id=f"/l{i}") for i in range(count)]
    registry = Registry()
    register_all(registry)
    journal = Journal(tmp_path / "journal")
    scripted = ScriptedExec(FakeFlame(libraries=libs), journal, FakeBridge())
    monkeypatch.setattr(transport, "exec", scripted)
    return Runtime(registry, Policy.from_env({}), journal, run_dir=tmp_path / "run")


def test_a_page_cut_by_the_default_limit_says_how_to_go_on(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env = make_runtime(monkeypatch, tmp_path, 51).call("library.list", {})
    assert env["ok"] is True, env
    assert env["result"]["nextOffset"] == 50
    assert env["degraded"] == [NOTE]


def test_a_caller_that_passes_limit_gets_next_offset_and_no_note(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env = make_runtime(monkeypatch, tmp_path, 51).call("library.list", {"limit": 50})
    assert env["result"]["nextOffset"] == 50
    assert env["degraded"] == []


@pytest.mark.parametrize(("count", "args"), [(50, {}), (51, {"offset": 50})])
def test_a_page_with_nothing_after_it_has_no_next_offset_and_no_note(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, count: int, args: dict[str, Any]
) -> None:
    env = make_runtime(monkeypatch, tmp_path, count).call("library.list", args)
    assert env["result"]["truncated"] is False
    assert "nextOffset" not in env["result"]
    assert env["degraded"] == []


def test_the_note_stays_in_a_compact_answer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env = make_runtime(monkeypatch, tmp_path, 51).call("library.list", {})
    sent = json.loads(server_mod._tool_result(env, "compact").content[0].text)  # type: ignore[union-attr]
    assert sent["degraded"] == [NOTE]
    assert sent["result"]["nextOffset"] == 50


def test_a_read_step_of_a_plan_keeps_the_note(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runtime = make_runtime(monkeypatch, tmp_path, 51)
    env = runtime.call("plan.run", {"steps": [{"op": "library.list", "args": {}}]})
    assert env["result"]["steps"][0]["degraded"] == [NOTE]


@pytest.mark.parametrize(
    "result",
    [
        # stopped by the time budget: the default limit is not why more follow
        {
            "total": 51,
            "shown": 3,
            "truncated": True,
            "nextOffset": 3,
            "stoppedEarly": {"reason": "time budget"},
        },
        # truncated by a paging of its own (timeline.usage), no nextOffset
        {"total": 0, "shown": 0, "truncated": True, "nextSequenceOffset": 2},
    ],
)
def test_other_reasons_for_more_get_no_note(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, result: dict[str, Any]
) -> None:
    runtime = make_runtime(monkeypatch, tmp_path, 1)
    monkeypatch.setattr(
        execution, "run_op", lambda *a, **k: build_envelope(ok=True, result=dict(result))
    )
    env = runtime.call("library.list", {})
    assert env["degraded"] == []
