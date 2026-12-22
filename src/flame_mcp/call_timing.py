"""One line per bridge call: how long it waited and how long it ran on Flame's main thread.

`queuedMs` is the whole wait before the call started; the bridge splits it into `relayWaitMs`
(until its relay timer handed the call to `schedule_idle_event`) and `idleWaitMs` (until Flame
ran it). `runMs` is the time the call held the main thread. `durationMs` is the client's own
clock, so a TIMEOUT has it even though the bridge sent no times. The code is not written.

A line is written for each exchange that reached the bridge: an `exec`, and a `poll` (thread
"poll", no label) that fetches a result which outlived the exec's wait. `idleWaitMs` also holds
the time Flame spent on other idle callbacks queued ahead of this one.

Files: `<run dir's parent>/timing/timing_<UTC date>.jsonl`, 0600 in a 0700 directory.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Final

from flame_mcp.private_fs import PRIVATE_FILE_MODE, make_private_dirs

if TYPE_CHECKING:
    from flame_mcp.transport import BridgeResult

TIMING_DIR_NAME: Final[str] = "timing"

_logger = logging.getLogger(__name__)


def timing_dir_for(run_dir: Path) -> Path:
    return run_dir.parent / TIMING_DIR_NAME


def record(run_dir: Path, label: str | None, thread: str, result: BridgeResult) -> None:
    """Appends one line for `result`. A failure to write is logged, never raised: the call
    itself already happened."""
    now = datetime.now(UTC)
    row = {
        "ts": now.isoformat(timespec="milliseconds"),
        "label": label,
        "thread": thread,
        "ok": result.ok,
        "errorCode": result.error_code,
        "timeoutPhase": result.timeout_phase,
        "queuedMs": result.queued_ms,
        "relayWaitMs": result.relay_wait_ms,
        "idleWaitMs": result.idle_wait_ms,
        "runMs": result.run_ms,
        "durationMs": result.duration_ms,
    }
    directory = timing_dir_for(run_dir)
    path = directory / f"timing_{now:%Y%m%d}.jsonl"
    line = (json.dumps(row, separators=(",", ":")) + "\n").encode("utf-8")
    try:
        make_private_dirs(directory)
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, PRIVATE_FILE_MODE)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)
    except OSError:
        _logger.warning("could not write the timing log %s", path, exc_info=True)
