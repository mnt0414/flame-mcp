"""What the plan 125 and plan 126 clients share: a Batch group on the desktop and its media."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Final

DESKTOP: Final[str] = "_d = flame.projects.current_project.current_workspace.desktop"
MAKE: Final[str] = "\n".join(
    [
        DESKTOP,
        "_b = _d.create_batch_group(@NAME@, start_frame=1, duration=24, reels=['sch'])",
        "_c = {_k: _v(_b.import_clip(_p, 'sch').name) for _k, _p in @PATHS@.items()}",
        "_result = {'uid': _v(_b.uid), 'clips': _c}",
    ]
)


def test_clip(folder: Path, name: str, size: tuple[int, int]) -> str:
    path = folder / f"p125_{name}.mov"
    source = f"testsrc=size={size[0]}x{size[1]}:rate=24:duration=1"
    command = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", source, "-c:v", "prores", str(path)]
    subprocess.run(command, check=True, timeout=60)
    return str(path)
