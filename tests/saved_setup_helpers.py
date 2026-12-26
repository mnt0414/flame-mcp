"""A fake node (a GMask Tracer by default) whose setup is a text: the saves and loads of `PyNode`
in the fake Flame tree work on it. Used by the tests of the ops that write an edited setup back."""

from __future__ import annotations

import re
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from fake_media_tree import PyNode
from flame_mcp import setup_write
from flame_mcp.setup_work import work_root


class Tracer:
    """The setup of the fake node, and what goes wrong with it."""

    def __init__(self, text: str, extension: str) -> None:
        self.text, self.extension = text, extension
        self.saves = self.loads = 0
        self.loaded_modes: set[int] = set()
        self.on_save: Callable[[Tracer], None] = lambda _tracer: None
        self.on_load: Callable[[str], str] = lambda text: text
        self.load_returns = True
        self.failing_save = 0
        self.twin: Callable[[int], str] | None = None
        """The text of the `.correct` file beside the node's, by the number of loads."""
        self.beside: dict[str, Callable[[int], str]] = {}
        """Other files of the setup, by extension: their text by the number of saves."""
        self.loaded_beside: dict[str, str] = {}
        """What the last load found in them."""
        self.loaded: list[str] = []
        self.renames_to: str | None = None

    def value(self, name: str) -> Any:
        channel = setup_write.by_place(self.text)["axis1", name, 0]
        assert channel is not None
        return [(k.frame, k.value) for k in channel.keys] or channel.value


def install(monkeypatch: pytest.MonkeyPatch, text: str, *, extension: str = "mask") -> Tracer:
    state = Tracer(text, extension)

    def save(self: PyNode, path: str) -> bool:
        state.saves += 1
        state.on_save(state)
        if state.saves == state.failing_save:
            return False
        if state.extension.endswith("_node"):
            noisy = state.text.replace("<State>", f"<CUIDsec>{state.saves}</CUIDsec><State>")
        elif state.text.startswith("<"):
            noisy = state.text
        else:
            noisy = f"{state.text}\n\tFrontClipUID 0 {state.saves}\n"
        Path(f"{path}.{state.extension}").write_text(noisy)
        if state.twin is not None:
            Path(f"{path}.correct").write_text(state.twin(state.loads))
        for extension, text in state.beside.items():
            Path(f"{path}.{extension}").write_text(text(state.saves))
        if state.extension in ("mask", "action", "image"):
            Path(f"{path}.{state.extension}_node").write_text("<Setup><NAME>m</NAME></Setup>")
        return True

    def load(self: PyNode, path: str) -> bool:
        state.loads += 1
        state.loaded.append(path.rpartition("/")[2])
        if state.renames_to is not None:
            self.name.set_value(state.renames_to)
        content = Path(f"{path.rpartition('.')[0]}.{state.extension}")
        for extension in state.beside:
            beside = Path(f"{path.rpartition('.')[0]}.{extension}").read_text()
            state.loaded_beside[extension] = beside
        state.loaded_modes = {stat.S_IMODE(p.stat().st_mode) for p in content.parent.iterdir()}
        loaded = re.sub(r"<CUIDsec>\d+</CUIDsec>", "", content.read_text())
        state.text = state.on_load(loaded.split("\n\tFrontClipUID")[0])
        return state.load_returns

    monkeypatch.setattr(PyNode, "save_node_setup", save)
    monkeypatch.setattr(PyNode, "load_node_setup", load)
    return state


def leftovers() -> list[Path]:
    root = Path(work_root())
    return list(root.iterdir()) if root.exists() else []
