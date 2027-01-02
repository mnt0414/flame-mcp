"""`journal.purge_checkpoints`, server side: the stashed copies (kind='timeline', the default). The
saved Batch setups (kind='batch') are in `batch_purge`.

The stash (the checkpoint library, `timeline_checkpoints`) only grows: every Timeline checkpoint,
every restore's pre-restore copy and every `desktop.delete` leaves a copy in it. This is the one
place that deletes from it, and it deletes only what the journal records:

  scan     one Flame read (`_tp_scan` of `desktop_delete_prelude`): what the stash library holds,
           and for every candidate (a recorded timeline checkpoint older than the cutoff) whether
           its copy is still there, with the uid and the name the journal recorded. What the
           library holds that no recorded checkpoint accounts for is `unknown`: reported, never
           deleted.
  purge    (dry_run false) Flame deletes each candidate again checking, in Flame, that it is
           inside the library with the recorded uid and the recorded name; then the date reels
           (`timeline_<YYMMDD>`, directly in the library) this left empty. A `purge` record lists
           the checkpoint ids deleted (`purged`) and the ones whose copy was already gone (`gone`):
           from then on they are shown as purged and cannot be restored, and the journal's own
           cleanup (`Journal.cleanup_old`) may drop the file that holds their records.

The Flame side is an op of a registry of its own (like `timeline_restore.restore_op`): it gets the
registration checks and the execution path of every op but is not in the public catalog.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from functools import cache
from typing import TYPE_CHECKING, Any, Final

from flame_mcp import execution
from flame_mcp.checkpoints import BATCH_KIND, CHECKPOINT_TIMEOUT_S, TIMELINE_KIND, kind_named
from flame_mcp.errors import PARTIAL_PREFIX, as_error_code
from flame_mcp.execution import raise_on_error_src
from flame_mcp.journal import VERDICT_UNKNOWN, Index, new_id, now_iso
from flame_mcp.journal_records import CheckpointRecord, PurgeRecord
from flame_mcp.journaled_write import UNKNOWN_END_CODES
from flame_mcp.registry import RegisteredOperation, Registry
from flame_mcp.timeline_checkpoints import (
    LIBRARY_ARG,
    REEL_PREFIX,
    checkpoint_library_name,
)
from flame_mcp.types import (
    PHASE_ARG,
    Category,
    OperationSpec,
    PhaseSpec,
    Refusal,
    ServerOpError,
    ServerResult,
)

if TYPE_CHECKING:
    from flame_mcp.runtime import ServerContext

PHASE_SCAN: Final[str] = "scan"
PHASE_PURGE: Final[str] = "purge"
CANDIDATES_ARG: Final[str] = "_candidates"
KNOWN_ARG: Final[str] = "_known"
ITEMS_ARG: Final[str] = "_items"
BATCH_SIZE: Final[int] = 50
"""Most stashed copies one Flame call deletes (each call waits up to `CHECKPOINT_TIMEOUT_S`)."""
PURGE_OP_NAME: Final[str] = "journal.purge_checkpoints"
UNRECORDED_NOTE: Final[str] = (
    "the call ended without an answer and left no journal record; Flame answers a read now, so it "
    "is no longer running. What it did is not known: a copy it made is among `unknownInStash` (a "
    "stash copy no checkpoint accounts for; journal.purge_checkpoints never deletes it), a setup "
    "file of batch.checkpoint would be in the checkpoint directory without a record, and a "
    "purge's deleted copies show as `missing` in a dry run."
)
DEFAULT_OLDER_THAN_DAYS: Final[int] = 30
LAST_DAY_PREFIX_MIN: Final[int] = 4
"""The shortest `batch_prefix` that lets kind='batch' take setups of the last day."""
MAX_GROUPS: Final[int] = 50
TOKEN_LENGTH: Final[int] = 32


def _source(*blocks: str) -> str:
    return "\n\n".join(blocks)


def _purge_to_python(args: Mapping[str, Any]) -> str:
    library = args.get(LIBRARY_ARG)
    if args.get(PHASE_ARG) == PHASE_PURGE:
        return _source(
            f"_result = _tp_purge({library!r}, {list(args.get(ITEMS_ARG) or [])!r}, "
            f"{REEL_PREFIX!r})",
            raise_on_error_src(),
            "_affected = len(_result['deleted'])",
        )
    return _source(
        f"_result = _tp_scan({library!r}, {list(args.get(CANDIDATES_ARG) or [])!r}, "
        f"{list(args.get(KNOWN_ARG) or [])!r})",
        "_affected = 0",
    )


@cache
def purge_op() -> RegisteredOperation:
    registry = Registry()
    registry.register_category(
        Category(
            name="timeline",
            description="internal",
            default_thread="main",
            default_pacing="none",
            allowed_thread=frozenset({"main"}),
            allowed_pacing=frozenset({"none"}),
        )
    )
    return registry.register(
        OperationSpec(
            name="timeline.purge",
            category="timeline",
            description="internal: the Flame side of journal.purge_checkpoints",
            effect="destructive",
            to_python=_purge_to_python,
            phases=(PhaseSpec(PHASE_PURGE, {LIBRARY_ARG: "lib", ITEMS_ARG: [["u", "r"]]}),),
            requires=(
                "flame.delete",
                "PyWorkspace.libraries",
                "PyLibrary.reels",
                "PyLibrary.children",
                "PyReel.children",
                "flame.find_by_uid",
            ),
        )
    )


def _flame(ctx: ServerContext, args: dict[str, Any]) -> dict[str, Any]:
    env = execution.run_op(purge_op(), args, run_dir=ctx.run_dir, timeout_s=CHECKPOINT_TIMEOUT_S)
    if env.get("ok") is True and env.get("pending"):
        raise ServerOpError(
            "TIMEOUT",
            "the checkpoint library could not be read or cleaned: the main thread was still busy "
            f"(pending handle {(env.get('pending') or {}).get('handle')})",
        )
    if env.get("ok") is not True:
        raw = env.get("result")
        raise ServerOpError(
            as_error_code(str(env.get("errorCode"))),
            f"the checkpoint library could not be read or cleaned: {env.get('error')}",
            result=raw if isinstance(raw, dict) else None,
            hint=env.get("hint"),
        )
    raw = env.get("result")
    return dict(raw) if isinstance(raw, dict) else {}


def parse_ts(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def recorded_timeline_checkpoints(index: Index) -> list[CheckpointRecord]:
    return [r for r in index.checkpoints.values() if kind_named(r.get("kind")) is TIMELINE_KIND]


def _stash_uid(record: Mapping[str, Any]) -> str | None:
    stash = record.get("stash")
    uid = stash.get("uid") if isinstance(stash, dict) else None
    return uid if isinstance(uid, str) and uid else None


def cutoff_before(days: int) -> datetime:
    """`days` days ago; the beginning of time when that is before it."""
    try:
        return datetime.now(UTC) - timedelta(days=days)
    except OverflowError:
        return datetime.min.replace(tzinfo=UTC)


def purge_precheck(args: Mapping[str, Any], policy: Any) -> Refusal | None:
    """Refuse with INVALID_ARGS `batch_prefix` without kind='batch', kind='batch' with less than a
    day and no `batch_prefix` of `LAST_DAY_PREFIX_MIN` characters, or a `groups` argument that is
    not 1 to 50 distinct non-empty strings, or that comes with `older_than_days` (which has no
    default filled in, so its presence in `args` is the caller's own); nothing is sent to Flame. The
    type of the array and its elements and ASCII are checked against the schema before this runs."""
    is_batch = args.get("kind") == BATCH_KIND.name
    prefix = args.get("batch_prefix")
    if prefix is not None and not is_batch:
        return Refusal("INVALID_ARGS", "`batch_prefix` needs kind='batch'", result={"ran": False})
    days = args.get("older_than_days", DEFAULT_OLDER_THAN_DAYS)
    if is_batch and days < 1 and len(prefix or "") < LAST_DAY_PREFIX_MIN:
        return Refusal(
            "INVALID_ARGS",
            "`older_than_days` must be at least 1 with kind='batch' unless `batch_prefix` has at "
            f"least {LAST_DAY_PREFIX_MIN} characters: a setup of the last day may be the undo of "
            "a write that is running",
            result={"ran": False},
        )
    if "groups" not in args:
        return None
    groups = args["groups"]
    problems: list[str] = []
    if "older_than_days" in args:
        problems.append(
            "`groups` and `older_than_days` cannot be given together: groups selects by journal "
            "group and does not look at the date"
        )
    if not 1 <= len(groups) <= MAX_GROUPS:
        problems.append(f"`groups` must be 1 to {MAX_GROUPS} journal group ids")
    if "" in groups:
        problems.append("`groups` must hold non-empty strings")
    if is_batch:
        problems.append("`groups` cannot be given with kind='batch': choose by `older_than_days`")
    if len(set(groups)) != len(groups):
        problems.append("`groups` must not list a group twice")
    if not problems:
        return None
    return Refusal(
        "INVALID_ARGS",
        "nothing was sent to Flame: " + "; ".join(problems),
        result={"ran": False, "problems": problems},
    )


def _timeline_records_by_group(index: Index, groups: list[str]) -> dict[str, list[str]]:
    """`groups` -> the ids of the timeline checkpoints the journal records for each."""
    wanted = set(groups)
    found: dict[str, list[str]] = {}
    for record in recorded_timeline_checkpoints(index):
        group = record.get("group")
        if isinstance(group, str) and group in wanted:
            found.setdefault(group, []).append(str(record.get("id")))
    return found


def check_groups(index: Index, groups: list[str]) -> list[str]:
    """Refuse (INVALID_ARGS) a group the journal holds no Timeline checkpoint for; return the
    groups whose checkpoints are all purged already."""
    by_group = _timeline_records_by_group(index, groups)
    missing = [g for g in groups if g not in by_group]
    if missing:
        listed = ", ".join(missing)
        raise ServerOpError(
            "INVALID_ARGS",
            f"nothing was deleted: the journal records no Timeline checkpoint for group(s) "
            f"{listed}. Check the id (journal.list_checkpoints shows each checkpoint's `group`). "
            "A group that only has a Batch checkpoint is not selectable either: saved Batch setups "
            "are chosen by date, with kind='batch'",
            result={"ran": False, "groupsWithoutTimelineCheckpoint": missing},
            hint="Nothing was changed.",
        )
    return [g for g in groups if all(i in index.purged for i in by_group[g])]


def _candidates(
    index: Index, cutoff: datetime | None, groups: list[str] | None
) -> list[CheckpointRecord]:
    """The recorded, not yet purged timeline checkpoints that were recorded before `cutoff`, or
    (when `groups` is given, and the date is not looked at) that belong to one of `groups`,
    oldest first."""
    found = []
    for record in recorded_timeline_checkpoints(index):
        ts = parse_ts(record.get("ts"))
        uid = _stash_uid(record)
        if record.get("id") in index.purged or ts is None or uid is None:
            continue
        if groups is not None:
            if record.get("group") not in groups:
                continue
        elif cutoff is None or ts >= cutoff:
            continue
        found.append(record)
    return sorted(found, key=lambda r: str(r.get("ts")))


def _candidate_row(record: Mapping[str, Any], found: Mapping[str, Any]) -> dict[str, Any]:
    stash = record.get("stash") or {}
    source = record.get("source") or {}
    return {
        "id": record.get("id"),
        "ts": record.get("ts"),
        "label": record.get("label"),
        "group": record.get("group"),
        "sourceName": source.get("name"),
        "stash": {
            "uid": stash.get("uid"),
            "name": stash.get("name"),
            "library": stash.get("library"),
            "reel": found.get("reel") or stash.get("reel"),
        },
        "exists": found.get("exists") is True,
        "nameMatches": found.get("nameMatches") is True,
    }


def _scan(
    ctx: ServerContext,
    index: Index,
    library: str,
    cutoff: datetime | None,
    groups: list[str] | None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    records = _candidates(index, cutoff, groups)
    known = [
        uid for r in recorded_timeline_checkpoints(index) if (uid := _stash_uid(r)) is not None
    ]
    candidates = [
        {
            "id": r.get("id"),
            "uid": _stash_uid(r),
            "name": (r.get("stash") or {}).get("name"),
        }
        for r in records
    ]
    scan = _flame(
        ctx,
        {
            PHASE_ARG: PHASE_SCAN,
            LIBRARY_ARG: library,
            CANDIDATES_ARG: candidates,
            KNOWN_ARG: known,
        },
    )
    found = scan.get("candidates") or {}
    rows = [_candidate_row(r, found.get(str(r.get("id"))) or {}) for r in records]
    return rows, scan


def _purge_batches(
    ctx: ServerContext, library: str, items: list[dict[str, Any]]
) -> tuple[dict[str, Any], ServerOpError | None]:
    done: dict[str, Any] = {"deleted": [], "skipped": [], "notDeleted": [], "reelsDeleted": []}
    for start in range(0, len(items), BATCH_SIZE):
        batch = items[start : start + BATCH_SIZE]
        try:
            value = _flame(ctx, {PHASE_ARG: PHASE_PURGE, LIBRARY_ARG: library, ITEMS_ARG: batch})
        except ServerOpError as exc:
            return done, exc
        for key in done:
            done[key] += value.get(key) or []
    return done, None


def purge_token(rows: list[dict[str, Any]], groups: list[str] | None = None) -> str:
    """A digest of the candidate list (id, recorded uid and name, whether the copy is there and
    still has that name) and, when the candidates were chosen by `groups`, of the sorted groups:
    the dry run hands it out, and a real run is only allowed when the list it would delete from
    still digests to the same value."""
    material: list[Any] = [
        [r["id"], r["stash"]["uid"], r["stash"]["name"], r["exists"], r["nameMatches"]]
        for r in rows
    ]
    if groups is not None:
        material = [material, sorted(groups)]
    return hashlib.sha256(json.dumps(material).encode("utf-8")).hexdigest()[:TOKEN_LENGTH]


def token_refusal(given: Any, current: str, count: int) -> ServerOpError | None:
    if given is None:
        reason = "a real run (dry_run=false) needs the `token` that a dry run returned"
    elif given != current:
        reason = (
            "the `token` is not the one for what would be deleted now (the candidates changed "
            "since that dry run, or it was run with another older_than_days / groups / "
            "batch_prefix)"
        )
    else:
        return None
    return ServerOpError(
        "PRECONDITION_UNMET",
        f"nothing was deleted: {reason}. Run it again with dry_run=true, look at the {count} "
        "candidate(s) it lists, and pass its `token` with dry_run=false",
        result={"ran": False, "count": count},
        hint="Nothing was changed.",
    )


def settle_unrecorded(ctx: ServerContext, index: Index) -> list[dict[str, Any]]:
    """`journal.check` of the blocks that have no journal intent (a stash / checkpoint copy or a
    purge batch that ended without an answer, `unrecorded_end`). Flame is read once (the stash
    library): an answer means the main thread is free again, so the cut-off call is no longer
    running, and every such block is lifted; what the library holds that no recorded checkpoint
    accounts for is listed (the copy that call may have made is among it, and
    `journal.purge_checkpoints` never deletes it). A read that does not answer lifts nothing."""
    blocks = [b for b in ctx.guard.blocked() if not b.recorded]
    if not blocks:
        return []
    known = [
        uid for r in recorded_timeline_checkpoints(index) if (uid := _stash_uid(r)) is not None
    ]
    try:
        scan = _flame(
            ctx,
            {
                PHASE_ARG: PHASE_SCAN,
                LIBRARY_ARG: checkpoint_library_name(),
                CANDIDATES_ARG: [],
                KNOWN_ARG: known,
            },
        )
    except ServerOpError as exc:
        return [
            {
                "id": b.intent_id,
                "op": b.op,
                "group": b.group or None,
                "reason": b.reason,
                "released": False,
                "verdict": VERDICT_UNKNOWN,
                "detail": f"Flame could not be read ({exc.code}: {exc.message}); writes stay "
                "refused",
            }
            for b in blocks
        ]
    unknown = scan.get("unknown") or []
    for block in blocks:
        ctx.guard.release(block.intent_id)
    return [
        {
            "id": b.intent_id,
            "op": b.op,
            "group": b.group or None,
            "reason": b.reason,
            "released": True,
            "unknownInStash": unknown,
            "detail": UNRECORDED_NOTE,
        }
        for b in blocks
    ]


def _not_deleted_error(result: dict[str, Any], purged: int, failed: int) -> ServerOpError:
    """Some stashed copies were asked to be deleted, flame.delete was called and they are still
    there: none deleted = SILENT_NOOP, some = FLAME_API_ERROR `partial:` (the deleted ones are in
    the purge record already)."""
    still = ", ".join(str(d["id"]) for d in result["notDeleted"])
    if purged == 0:
        return ServerOpError(
            "SILENT_NOOP",
            f"flame.delete left all {failed} stashed copy(ies) where they were (result.notDeleted: "
            f"{still}); nothing was purged",
            result=result,
        )
    return ServerOpError(
        "FLAME_API_ERROR",
        f"{PARTIAL_PREFIX} {purged} stashed copy(ies) were deleted and {failed} are still there "
        f"after flame.delete (result.notDeleted: {still}); the deleted ones are recorded as "
        "purged, a purge again retries the rest",
        result=result,
        partial={"purged": purged, "notDeleted": failed},
        affected=purged,
    )


def purge_checkpoints(args: Mapping[str, Any], ctx: ServerContext) -> ServerResult:
    raw_groups = args.get("groups")
    groups = [str(g) for g in raw_groups] if raw_groups is not None else None
    days = None if groups is not None else int(args.get("older_than_days", DEFAULT_OLDER_THAN_DAYS))
    dry_run = bool(args["dry_run"])
    library = checkpoint_library_name()
    cutoff = cutoff_before(days) if days is not None else None
    with ctx.write_lock:
        index = Index(ctx.journal.read_all().records)
        already_purged = check_groups(index, groups) if groups is not None else []
        rows, scan = _scan(ctx, index, library, cutoff, groups)
        token = purge_token(rows, groups)
        if not dry_run:
            refusal = token_refusal(args.get("token"), token, len(rows))
            if refusal is not None:
                raise refusal
        deletable = [r for r in rows if r["exists"] and r["nameMatches"]]
        gone = [r for r in rows if not r["exists"]]
        base: dict[str, Any] = {
            "dryRun": dry_run,
            "olderThanDays": days,
            "groups": groups,
            "groupsAlreadyPurged": already_purged,
            "library": library,
            "libraryFound": scan.get("libraryFound"),
            "candidates": rows,
            "token": token,
            "count": len(deletable),
            "missing": [r["id"] for r in gone],
            "unknown": scan.get("unknown") or [],
            "note": (
                "unknown = what the checkpoint library holds that no recorded checkpoint "
                "accounts for: it is never deleted here. A candidate whose name is not the "
                "recorded one is not deleted either."
            ),
        }
        if scan.get("librariesOpened"):
            base["librariesOpened"] = scan["librariesOpened"]
            base["notes"] = scan.get("notes") or []
        if dry_run:
            return ServerResult(result=base)
        items = [
            {"id": r["id"], "uid": r["stash"]["uid"], "name": r["stash"]["name"]}
            for r in rows
            if r["exists"]
        ]
        done, failure = _purge_batches(ctx, library, items)
        if failure is not None and failure.code in UNKNOWN_END_CODES:
            ctx.guard.block_unrecorded(None, PURGE_OP_NAME, failure.code)
        purged = [d["id"] for d in done["deleted"]]
        record_id = new_id("p")
        record: PurgeRecord = {
            "type": "purge",
            "id": record_id,
            "ts": now_iso(),
            "olderThanDays": days,
            "groups": groups,
            "library": library,
            "purged": purged,
            "gone": [r["id"] for r in gone] if failure is None else [],
            "skipped": done["skipped"],
            "notDeleted": [d["id"] for d in done["notDeleted"]],
            "reelsDeleted": done["reelsDeleted"],
        }
        journal_error: str | None = None
        if purged or record["gone"]:
            try:
                ctx.journal.append(record)
            except OSError as exc:
                journal_error = str(exc)
        result = {
            **base,
            "purged": done["deleted"],
            "gone": record["gone"],
            "skipped": done["skipped"],
            "notDeleted": done["notDeleted"],
            "warnings": [d["warning"] for d in done["deleted"] if d.get("warning")],
            "reelsDeleted": done["reelsDeleted"],
            "purgeRecord": record_id if journal_error is None else None,
        }
        if journal_error is not None:
            result["journalError"] = (
                f"the journal could not take the purge record ({journal_error}): the checkpoints "
                "stay listed as not purged; a purge again finds their copies gone"
            )
        if failure is not None:
            raise ServerOpError(
                failure.code,
                f"{failure.message} -- {len(purged)} of {len(items)} stashed copies were deleted "
                "before it (a purge with dry_run=true shows what is left)",
                result=result,
                hint=failure.hint,
                affected=len(purged),
            )
        if done["notDeleted"]:
            raise _not_deleted_error(result, len(purged), len(done["notDeleted"]))
        return ServerResult(result=result, affected=len(purged))
