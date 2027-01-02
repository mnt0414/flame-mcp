"""`journal.purge_checkpoints` with kind='batch': deletes old Batch setups saved for undo.

`batch.checkpoint` writes `flame_mcp_<checkpoint id>.batch` and a folder of the same name into
`<journal directory>/checkpoints/`, and nothing else ever deletes them. The journal that names them
is deleted after 30 days (`Journal.cleanup_old`), so most old setups have no record any more: the
folder, not the journal, says what is there. Only an entry with exactly such a name is a candidate;
anything else in the folder, a symbolic link included, is listed in `unknown` and left alone. Flame
is not called.

A setup is as old as the latest of its record and its files. One that a write with no known end
saved or loads is `held`; when the journal cannot be read that is not known, so nothing is deleted.
A setup of the last day is a candidate only with a `batch_prefix`, and one of the last `SETTLING`
never is: another server may have saved it and not yet journaled the write it is for. The `.batch`
file goes first: a setup cut off half way is no longer offered for a restore, and what is left of it
keeps its age, so that it is a candidate of the next run.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from flame_mcp.checkpoints import BATCH_KIND, FILE_PREFIX, checkpoint_dir
from flame_mcp.errors import PARTIAL_PREFIX
from flame_mcp.journal import Index, Journal, new_id, now_iso
from flame_mcp.journal_records import PurgeRecord
from flame_mcp.timeline_purge import (
    DEFAULT_OLDER_THAN_DAYS,
    TOKEN_LENGTH,
    cutoff_before,
    parse_ts,
    token_refusal,
)
from flame_mcp.types import ServerOpError, ServerResult

if TYPE_CHECKING:
    from flame_mcp.runtime import ServerContext

SETUP_SUFFIX: Final[str] = ".batch"
MAX_LISTED: Final[int] = 50
_LOADED_KEYS: Final[tuple[str, ...]] = ("path", "checkpointPath")
_ID_KEYS: Final[tuple[str, ...]] = ("checkpoint", "revertCheckpoint")
_NAME: Final[re.Pattern[str]] = re.compile(
    re.escape(FILE_PREFIX) + r"(c_[0-9a-f]{12})(" + re.escape(SETUP_SUFFIX) + r")?"
)
NOTE: Final[str] = (
    "recorded = how many of them the journal still names: once deleted, journal.revert and "
    "journal.restore_checkpoint of those are no longer possible. The others are of no use to these "
    "two any more; batch.load_setup with the path still works. unknown = what the folder holds "
    "that is not a setup batch.checkpoint wrote: it is never deleted here."
)
SETTLING: Final[timedelta] = timedelta(minutes=10)
"""Far longer than a write takes from its checkpoint to its intent."""
LAST_DAY_NOTE: Final[str] = (
    " lastDay = the candidates saved within the last day: deleting them means the writes of today "
    "that they are the undo of can no longer be reverted."
)


@dataclass(frozen=True)
class SavedSetup:
    id: str
    paths: tuple[Path, ...]
    """The `.batch` file before the folder (either may be missing)."""
    saved: datetime
    size: int
    batch: str | None
    recorded: bool

    def row(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "saved": self.saved.isoformat(timespec="seconds"),
            "bytes": self.size,
            "batch": self.batch,
            "recorded": self.recorded,
            "path": str(self.paths[0]),
        }


def _tree_size(path: Path) -> int:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode):
        return info.st_size
    return sum(_tree_size(entry) for entry in path.iterdir())


def _named_entries(directory: Path) -> tuple[dict[str, list[Path]], list[str]]:
    """Checkpoint id -> its entries (the file first), and the names that are no saved setup. When
    one entry of an id is not what batch.checkpoint makes, neither of the two is a saved setup."""
    found: dict[str, list[Path]] = {}
    unknown: list[str] = []
    odd: set[str] = set()
    if not directory.exists():
        return found, unknown
    for path in sorted(directory.iterdir(), key=lambda p: (p.suffix != SETUP_SUFFIX, p.name)):
        match = _NAME.fullmatch(path.name)
        mode = path.lstat().st_mode
        expected = stat.S_ISREG if path.suffix == SETUP_SUFFIX else stat.S_ISDIR
        if match is None:
            unknown.append(path.name)
            continue
        found.setdefault(match[1], []).append(path)
        if not expected(mode):
            odd.add(match[1])
    unknown += [path.name for checkpoint_id in odd for path in found.pop(checkpoint_id)]
    return found, sorted(unknown)


def _saved_setup(
    checkpoint_id: str, paths: list[Path], record: Mapping[str, Any] | None
) -> SavedSetup:
    times = [datetime.fromtimestamp(p.lstat().st_mtime, UTC) for p in paths]
    recorded_at = parse_ts(record.get("ts")) if record is not None else None
    batch = record.get("batch") if record is not None else None
    return SavedSetup(
        id=checkpoint_id,
        paths=tuple(paths),
        saved=max([*times, *([recorded_at] if recorded_at is not None else [])]),
        size=sum(_tree_size(p) for p in paths),
        batch=batch.get("name") if isinstance(batch, Mapping) else None,
        recorded=record is not None,
    )


def _held_ids(index: Index) -> set[str]:
    """The setups that a write with no known end saved before it ran, or loads."""
    held: set[str] = set()
    for view in index.in_doubt():
        intent: Mapping[str, Any] = view.intent
        held.update(str(intent[key]) for key in _ID_KEYS if intent.get(key))
        names = [Path(str(intent[key])).name for key in _LOADED_KEYS if intent.get(key)]
        held.update(match[1] for name in names if (match := _NAME.fullmatch(name)))
    return held


@dataclass(frozen=True)
class Folder:
    """What the folder of the saved setups holds, against one cutoff."""

    candidates: list[SavedSetup]
    """Oldest first."""
    held: list[str]
    unreadable: list[dict[str, Any]]
    unknown: list[str]


def read_folder(directory: Path, index: Index, cutoff: datetime) -> Folder:
    entries, unknown = _named_entries(directory)
    held = _held_ids(index)
    old: list[SavedSetup] = []
    unreadable: list[dict[str, Any]] = []
    for checkpoint_id, paths in entries.items():
        try:
            setup = _saved_setup(checkpoint_id, paths, index.checkpoints.get(checkpoint_id))
        except OSError as exc:
            unreadable.append({"id": checkpoint_id, "reason": str(exc)})
            continue
        if setup.saved < cutoff:
            old.append(setup)
    return Folder(
        candidates=sorted((s for s in old if s.id not in held), key=lambda s: (s.saved, s.id)),
        held=sorted(s.id for s in old if s.id in held),
        unreadable=unreadable,
        unknown=unknown,
    )


def _refuse_unreadable_journal(journal: Journal) -> None:
    """`Journal.read_all` passes over a folder or a file it cannot read; the open writes in it
    would not be seen, and their setups not held."""
    if journal.directory.exists():
        os.listdir(journal.directory)
    for path in journal.files():
        with path.open("rb"):
            pass


def _refuse_broken_lines(count: int) -> None:
    """A line that cannot be read may be the intent of a write with no known end."""
    if count:
        raise ServerOpError(
            "PRECONDITION_UNMET",
            f"nothing was deleted: {count} line(s) of the journal cannot be read, so it is not "
            "known whether a write still needs one of these setups",
            result={"ran": False, "journalSkippedLines": count},
            hint="The server drops a journal file 30 days after its last line; purge after that.",
        )


def _last_day(setups: list[SavedSetup]) -> dict[str, Any]:
    since = cutoff_before(1)
    recent = [s for s in setups if s.saved >= since]
    return {
        "count": len(recent),
        "bytes": sum(s.size for s in recent),
        "recorded": sum(s.recorded for s in recent),
        "batches": sorted({s.batch for s in recent if s.batch is not None})[:MAX_LISTED],
    }


def _token(setups: Iterable[SavedSetup], days: int, prefix: str | None) -> str:
    material = [[s.id, s.saved.isoformat(), s.size, [p.name for p in s.paths]] for s in setups]
    text = json.dumps([BATCH_KIND.name, days, prefix, material])
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:TOKEN_LENGTH]


def _by_batch(setups: list[SavedSetup]) -> list[dict[str, Any]]:
    """One row per Batch group name (null: not known, the record is gone), largest first."""
    grouped: dict[str | None, list[SavedSetup]] = {}
    for setup in setups:
        grouped.setdefault(setup.batch, []).append(setup)
    rows = [
        {
            "batch": name,
            "count": len(found),
            "bytes": sum(s.size for s in found),
            "oldest": found[0].saved.isoformat(timespec="seconds"),
            "newest": found[-1].saved.isoformat(timespec="seconds"),
        }
        for name, found in grouped.items()
    ]
    return sorted(rows, key=lambda row: -row["bytes"])


def _keep_age(setup: SavedSetup) -> str | None:
    """Gives what is left of a setup its old time back: deleting inside a folder makes it new."""
    then = setup.saved.timestamp()
    try:
        for path in setup.paths:
            if path.exists():
                os.utime(path, (then, then))
    except OSError as exc:
        return str(exc)
    return None


def _delete(setups: list[SavedSetup]) -> tuple[list[SavedSetup], list[dict[str, Any]]]:
    """(what is gone, {id, reason, usable} of what is not: usable false = a part of it is gone)."""
    deleted: list[SavedSetup] = []
    failed: list[dict[str, Any]] = []
    for setup in setups:
        begun = False
        try:
            for path in setup.paths:
                if path.suffix == SETUP_SUFFIX:
                    path.unlink()
                else:
                    begun = True
                    shutil.rmtree(path)
                begun = True
        except OSError as exc:
            row = {"id": setup.id, "reason": f"{type(exc).__name__}: {exc}", "usable": not begun}
            unkept = _keep_age(setup)
            if unkept is not None:
                row["note"] = f"its old time could not be put back ({unkept}): it now counts as new"
            failed.append(row)
        else:
            deleted.append(setup)
    return deleted, failed


def _journal_purge(
    ctx: ServerContext,
    days: int,
    prefix: str | None,
    deleted: list[SavedSetup],
    failed: list[dict[str, Any]],
) -> tuple[str | None, str | None]:
    """(the id of the purge record, why it could not be written). A setup of which a part is gone
    counts as purged: nothing can be restored from it."""
    purged = [s.id for s in deleted] + [str(row["id"]) for row in failed if not row["usable"]]
    if not purged:
        return None, None
    record: PurgeRecord = {
        "type": "purge",
        "id": new_id("p"),
        "ts": now_iso(),
        "kind": BATCH_KIND.name,
        "olderThanDays": days,
        "groups": None,
        "library": None,
        "purged": purged,
        "gone": [],
        "skipped": [],
        "notDeleted": [str(row["id"]) for row in failed],
        "reelsDeleted": [],
    }
    if prefix is not None:
        record["batchPrefix"] = prefix
    try:
        ctx.journal.append(record)
    except OSError as exc:
        return None, f"the setups are deleted, but the journal could not take the record ({exc})"
    return record["id"], None


def _raise_not_deleted(result: dict[str, Any], deleted: int, rows: list[dict[str, Any]]) -> None:
    failed = len(rows)
    broken = sum(not row["usable"] for row in rows)
    if deleted == 0 and broken == 0:
        raise ServerOpError(
            "PRECONDITION_UNMET",
            f"none of the {failed} saved setup(s) could be deleted (result.notDeleted)",
            result=result,
            hint="Check who owns the files and whether the disk can be written to.",
        )
    raise ServerOpError(
        "FLAME_API_ERROR",
        f"{PARTIAL_PREFIX} {deleted} saved setup(s) were deleted and {failed} were not, {broken} "
        "of which lost a part and are of no use any more (result.notDeleted); a purge again "
        "retries them",
        result=result,
        hint="Check who owns the files that are left. Flame was not called.",
        partial={"purged": deleted, "notDeleted": failed},
        affected=deleted,
    )


def _listing(folder: Folder) -> dict[str, Any]:
    setups = folder.candidates
    return {
        "count": len(setups),
        "bytes": sum(s.size for s in setups),
        "recorded": sum(s.recorded for s in setups),
        "byBatch": _by_batch(setups),
        "candidates": [s.row() for s in setups[:MAX_LISTED]],
        "candidatesTruncated": len(setups) > MAX_LISTED,
        "held": folder.held,
        "unreadable": folder.unreadable[:MAX_LISTED],
        "unreadableCount": len(folder.unreadable),
        "unknown": folder.unknown[:MAX_LISTED],
        "unknownCount": len(folder.unknown),
    }


def purge_saved_setups(args: Mapping[str, Any], ctx: ServerContext) -> ServerResult:
    days = int(args.get("older_than_days", DEFAULT_OLDER_THAN_DAYS))
    dry_run = bool(args["dry_run"])
    prefix: str | None = args.get("batch_prefix")
    directory = checkpoint_dir(ctx.journal)
    cutoff = min(cutoff_before(days), datetime.now(UTC) - SETTLING)
    with ctx.write_lock:
        try:
            _refuse_unreadable_journal(ctx.journal)
            read = ctx.journal.read_all()
            folder = read_folder(directory, Index(read.records), cutoff)
        except OSError as exc:
            raise ServerOpError(
                "PRECONDITION_UNMET",
                "nothing was deleted: the journal or the folder of the saved setups could not be "
                f"read ({exc})",
                result={"ran": False, "directory": str(directory)},
            ) from exc
        by_prefix: dict[str, Any] = {}
        if prefix is not None:
            unnamed = sum(s.batch is None for s in folder.candidates)
            named = [s for s in folder.candidates if (s.batch or "").startswith(prefix)]
            folder = replace(folder, candidates=named)
            by_prefix = {"batchPrefix": prefix, "unnamedCount": unnamed}
        setups = folder.candidates
        token = _token(setups, days, prefix)
        if not dry_run:
            refusal = token_refusal(args.get("token"), token, len(setups))
            if refusal is not None:
                raise refusal
            _refuse_broken_lines(read.skipped_lines)
        result: dict[str, Any] = {
            "kind": BATCH_KIND.name,
            "dryRun": dry_run,
            "olderThanDays": days,
            **by_prefix,
            "directory": str(directory),
            **_listing(folder),
            "journalSkippedLines": read.skipped_lines,
            "token": token,
            "note": NOTE,
        }
        if dry_run:
            result["lastDay"] = _last_day(setups)
            if result["lastDay"]["count"]:
                result["note"] += LAST_DAY_NOTE
            return ServerResult(result=result)
        deleted, failed = _delete(setups)
        record_id, journal_error = _journal_purge(ctx, days, prefix, deleted, failed)
        result |= {
            "purgedCount": len(deleted),
            "purgedBytes": sum(s.size for s in deleted),
            "notDeleted": failed[:MAX_LISTED],
            "purgeRecord": record_id,
        }
        if journal_error is not None:
            result["journalError"] = journal_error
        if failed:
            _raise_not_deleted(result, len(deleted), failed)
        return ServerResult(result=result, affected=len(deleted))
