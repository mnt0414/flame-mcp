"""Runs scripts/p120_render_nodes_e2e.py against the fake Flame in this process. NOT evidence about
a real Flame: it shows that the stages, selectors and judgements of the script hang together."""

from __future__ import annotations

import json
import time
from functools import partial
from pathlib import Path
from typing import Any

import anyio
import pytest

import e2e_inprocess
from fake_media_tree import FakeFlame, PyBatch, PyNode
from test_p2_3d_e2e_inprocess import failed_steps, load


def import_clip(self: PyBatch, path: str, reel: str) -> PyNode:
    del path, reel
    clip = PyNode("clip1", "Clip")
    self.nodes.append(clip)
    clip._owner = self
    return clip


DIRECT = e2e_inprocess.FakeSession.call_tool


async def in_a_thread(self: Any, name: str, arguments: dict[str, Any] | None = None) -> Any:
    """As the server runs a call: several at a time."""
    direct = partial(anyio.run, DIRECT, self, name, arguments)
    return await anyio.to_thread.run_sync(direct)


def test_every_stage_of_the_script_passes_against_the_fake(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = load("p120_render_nodes_e2e")
    monkeypatch.setattr(e2e_inprocess.FakeSession, "call_tool", in_a_thread)
    monkeypatch.setattr(PyBatch, "import_clip", import_clip, raising=False)
    made = PyBatch.__init__

    def slow_render(self: PyBatch, *args: Any, **kwargs: Any) -> None:
        made(self, *args, **kwargs)
        self.render_before_write = lambda _batch: time.sleep(0.05)

    monkeypatch.setattr(PyBatch, "__init__", slow_render)
    flame = FakeFlame()
    e2e_inprocess.install(module, monkeypatch, flame, tmp_path)
    for name in ("out", "e2e_journal", "run"):
        (tmp_path / name).mkdir()
    results: dict[str, Any] = {
        "ok": True,
        "steps": [],
        "servers": [],
        "observations": [],
        "journalDir": str(tmp_path / "e2e_journal"),
        "_out_path": tmp_path / "out" / "p120.json",
    }
    ctx = module.Ctx(tmp_path / "run", results, "261225_000000", tmp_path / "e2e_journal")
    e2e_inprocess.run(module, ctx)
    assert failed_steps(results) == [], json.dumps(failed_steps(results), indent=1, default=str)
    names = {s["name"][:2] for s in results["steps"]}
    assert {f"{stage}_" for stage in (*module.STAGES, "z")} <= names
