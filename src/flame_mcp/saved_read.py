"""Reads that need a file from Flame: Flame saves a setup into a work directory the server made, and
the server reads the files, so Flame's main thread is held for the save only.

Used by `batch.compare_setup`, `node.read_channels`, `action.read_shape`, and `node.write_channels`
and `action.write_shape` (which load an edited copy back). The work directory is
`<journal dir>/setups/<prefix>_<12 hex>`. It is removed before the call ends, except after
BRIDGE_LOST and after a TIMEOUT that was not `queued`, when Flame may still be writing into it; a
later call with the same prefix removes it once it is old enough. No journal record, no write
lock."""

from __future__ import annotations

import re
import shutil
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from flame_mcp import envelope as envelope_mod
from flame_mcp import execution, setup_edit, setup_work
from flame_mcp.journal import new_id
from flame_mcp.private_fs import make_private_dirs
from flame_mcp.registry import RegisteredOperation
from flame_mcp.transport import elapsed_ms

if TYPE_CHECKING:
    from flame_mcp.runtime import ServerContext
    from flame_mcp.types import ErrorCode

DIR_ARG: Final[str] = "_dir"
BASE_ARG: Final[str] = "_base"
"""Reserved args keys carrying the directory and file stem into `to_python`. They are not
declared parameters, so `validate_op_args` rejects them from a caller."""
SAVED_BASE: Final[str] = "setup"
"""The name given to the save; what it wrote is found by what the directory holds."""
SAVE_TIMEOUT_S: Final[float] = 30.0
"""Saving a big Batch or Action takes longer than an attribute write."""
KEPT_CODES: Final[frozenset[str]] = frozenset({"TIMEOUT", "BRIDGE_LOST"})
"""After these the work directory is left where it is: Flame may still be writing into it. A
TIMEOUT whose `timeoutPhase` is `queued` is the exception: Flame never started the call, so the
directory is removed."""
QUEUED_PHASE: Final[str] = "queued"
_SECONDS_PER_DAY: Final[int] = 86400

Finish = Callable[[dict[str, Any], Path, float], dict[str, Any]]
"""`(envelope of the save, work directory, start time) -> envelope`, called when the save is ok. It
may call Flame again: the envelope it returns decides whether the work directory stays."""


def sweep_work_dirs(root: Path, prefix: str) -> None:
    """Remove the work directories under `root` that are older than
    `setup_edit.WORKDIR_MAX_AGE_DAYS`: only a real directory (not a link) whose name is
    `<prefix>_<12 hex>`. A directory that cannot be removed is left."""
    pattern = re.compile(rf"{re.escape(prefix)}_[0-9a-f]{{12}}")
    cutoff = time.time() - setup_edit.WORKDIR_MAX_AGE_DAYS * _SECONDS_PER_DAY
    try:
        names = [entry.name for entry in root.iterdir()]
    except OSError:
        return
    for name in names:
        path = root / name
        if pattern.fullmatch(name) is None:
            continue
        try:
            if path.is_symlink() or not path.is_dir() or path.stat().st_mtime >= cutoff:
                continue
            shutil.rmtree(path)
        except OSError:
            continue


def _remove_work_dir(workdir: Path) -> str | None:
    try:
        shutil.rmtree(workdir)
    except FileNotFoundError:
        return None
    except OSError as exc:
        return f"{type(exc).__name__}: {exc}"
    return None


def _note_cleanup_error(env: dict[str, Any], problem: str) -> None:
    result = env.get("result")
    if isinstance(result, dict):
        result["cleanupError"] = problem
    elif result is None:
        env["result"] = {"cleanupError": problem}


def _keeps_work_dir(env: Mapping[str, Any]) -> bool:
    code = env.get("errorCode")
    if code == "TIMEOUT":
        return env.get("timeoutPhase") != QUEUED_PHASE
    return code in KEPT_CODES


def failure(
    op: RegisteredOperation,
    started: float,
    result: Any,
    message: str,
    error_code: ErrorCode = "FLAME_API_ERROR",
) -> dict[str, Any]:
    return envelope_mod.build_envelope(
        ok=False,
        result=result,
        error=message,
        error_code=error_code,
        execution=envelope_mod.execution_meta(op),
        duration_ms=elapsed_ms(started),
    )


def run_saved_read(
    rt: ServerContext,
    op: RegisteredOperation,
    flame_args: Mapping[str, Any],
    prefix: str,
    finish: Finish,
) -> dict[str, Any]:
    """Run `op` in Flame with a new work directory (`DIR_ARG`, `BASE_ARG`), then `finish` on what it
    saved. A work directory that cannot be made ends the call in an envelope and not in an
    exception."""
    started = time.monotonic()
    root = Path(setup_work.work_root())
    sweep_work_dirs(root, prefix)
    workdir = root / new_id(prefix)
    try:
        make_private_dirs(workdir)
    except OSError as exc:
        return failure(
            op,
            started,
            None,
            f"nothing was sent to Flame: the work directory could not be made ({exc})",
            "POLICY_DENIED",
        )
    args = {**flame_args, DIR_ARG: str(workdir), BASE_ARG: SAVED_BASE}
    keep = False
    env: dict[str, Any] | None = None
    try:
        env = execution.run_op(op, args, run_dir=rt.run_dir, timeout_s=SAVE_TIMEOUT_S)
        if env.get("ok") is True:
            env = finish(env, workdir, started)
        keep = _keeps_work_dir(env)
        return env
    finally:
        if not keep:
            problem = _remove_work_dir(workdir)
            if problem is not None and env is not None:
                _note_cleanup_error(env, problem)
