#!/usr/bin/env python3
"""Real-Flame end-to-end: `batch.append_setup` (run with the `.venv` Python;
`scripts/run_e2e.sh p126_append` starts Flame; `--dry-run` connects to nothing).

Checks: the setup of the current Batch group (a Clip node, a Colour Correct, a Write File and an
Action) appended to that same group, after its nodes were moved and its start frame and duration
changed, adds as many nodes as it holds, every one named the prefix and its name, with the names,
positions, wiring, start frame and duration that were there unchanged, the wiring of the added
nodes the same in number and none of it to the nodes that were there, and the added reel clip
renamed while the one that was there keeps its name. `journal.revert` takes the nodes and the reel
clip away. A prefix a node name starts with, a prefix outside the pattern, a missing file and a
group that is not current are refused with nothing journaled, and a `plan.run` of the append and a
late `node.connect` is one checkpoint that `journal.revert` takes back.

What is read back comes from Flame, not from what the op says. Everything is named `P126AP_<ts>_...`
and is deleted at the end by that prefix; then flame.exit().

Stages: a (append, revert), r (refusals, plan, not current), z.
"""

from __future__ import annotations

import argparse
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Final

import anyio

SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))
sys.path.insert(0, str(SCRIPTS_DIR.parent / "src"))

import e2e_guard  # noqa: E402
import p7_write_shape_e2e as p7ws  # noqa: E402
from p1_mcp_e2e import (  # noqa: E402
    RUN_DIR_DEFAULT,
    _result_of,
    check_envelope_shapes,
    check_logs_and_crash,
)
from p2_2a_journal_e2e import Ctx, do, guarded, rec, save, save_stage, server_session  # noqa: E402
from p2_4_common import flame_exit, journal_records, ops_used, print_observations  # noqa: E402
from p3_1a_read_e2e import PRELUDE, fill, tx_val  # noqa: E402
from p3_2a_e2e_common import OUTPUT_DIR, Results  # noqa: E402
from p126_common import DESKTOP, MAKE, test_clip  # noqa: E402

from flame_mcp.ops import register_all  # noqa: E402
from flame_mcp.registry import Registry  # noqa: E402

PREFIX: Final[str] = "P126AP"
APPEND: Final[str] = "batch.append_setup"
CLIP_SIZE: Final[tuple[int, int]] = (640, 360)
ADDED: Final[str] = "ap_"
PLANNED: Final[str] = "pl_"
WANTED_OPS: Final[frozenset[str]] = frozenset(
    {APPEND, "batch.save_setup", "plan.run", "journal.revert"}
)
FIRST_POSITION: Final[tuple[int, int]] = (1000, 800)
POSITION_STEP: Final[int] = 300
FRAMES: Final[tuple[int, int]] = (5, 40)
"""Start frame and duration set after the setup was saved (the group is made with 1 and 24)."""
MOVE: Final[str] = "\n".join(
    [
        DESKTOP,
        "_b = [_g for _g in _d.batch_groups if _v(_g.uid) == @UID@][0]",
        "_b.start_frame = @START@",
        "_b.duration = @DURATION@",
        "_result = True",
    ]
)
SNAP: Final[str] = "\n".join(
    [
        DESKTOP,
        "_b = [_g for _g in _d.batch_groups if _v(_g.uid) == @UID@][0]",
        "_ns = list(_b.nodes)",
        "_result = {",
        "    'names': [_v(_n.name) for _n in _ns],",
        "    'types': [type(_n).__name__ for _n in _ns],",
        "    'pos': [[int(_v(_n.pos_x)), int(_v(_n.pos_y))] for _n in _ns],",
        "    'links': [[_v(_n.name), str(_s), str(_to)] for _n in _ns",
        "              for _s, _l in _v(_n.sockets)['output'].items() for _to in _l],",
        "    'clips': sorted(_v(_c.name) for _r in _b.reels for _c in _r.clips),",
        "    'frames': [str(_v(_b.start_frame)), str(_v(_b.duration))],",
        "}",
    ]
)


async def step(session: Any, ctx: Ctx, op: str, **args: Any) -> dict[str, Any]:
    env = await do(session, ctx, op, args)
    if env.get("ok") is not True:
        raise RuntimeError(f"{op}: {env.get('error')}")
    return dict(_result_of(env) or {})


async def snap(ctx: Ctx) -> dict[str, Any]:
    got = await tx_val(ctx, fill(SNAP, UID=ctx.ids["uid"]), "p126ap_snap")
    if not isinstance(got, dict):
        raise RuntimeError(str(got))
    got["links"] = sorted(got["links"])
    return got


async def append(session: Any, ctx: Ctx, **args: Any) -> dict[str, Any]:
    sent = {"target": p7ws.batch(ctx), "path": ctx.ids["setup"], "prefix": ADDED, **args}
    return await do(session, ctx, APPEND, sent)


def added_rows(result: dict[str, Any]) -> list[dict[str, Any]]:
    """`result.added` as rows, from the list or the compact columns/rows form."""
    added = result.get("added") or []
    if isinstance(added, dict):
        return [dict(zip(added["columns"], row, strict=True)) for row in added["rows"]]
    return list(added)


async def prepare(ctx: Ctx) -> None:
    files = OUTPUT_DIR / f"files_p126ap_{ctx.ts}"
    (files / "media").mkdir(parents=True)
    paths = {"clip": test_clip(files / "media", "ap", CLIP_SIZE)}
    code = fill(MAKE, NAME=f"{PREFIX}_{ctx.ts}_B", PATHS=paths)
    made = await tx_val(ctx, code, "p126ap_make", 180.0)
    ctx.ids.update(uid=made["uid"], clip=made["clips"]["clip"])
    async with server_session(ctx, "p126ap-prepare") as session:
        target = p7ws.batch(ctx)
        for name, kind in (("cc", "Colour Correct"), ("wf", "Write File"), ("ac", "Action")):
            await step(session, ctx, "node.create", target=target, type=kind, name=name)
        for source, sink in ((ctx.ids["clip"], "cc"), ("cc", "wf")):
            wire = {"source": p7ws.node(ctx, source), "target": p7ws.node(ctx, sink)}
            await step(session, ctx, "node.connect", **wire)
        saved = await step(
            session, ctx, "batch.save_setup", target=target, path=str(files / "source")
        )
    ctx.ids.update(setup=saved["path"], ready=True)


async def set_apart(session: Any, ctx: Ctx) -> None:
    """Positions and frames the saved setup does not have."""
    made = await snap(ctx)
    for index, name in enumerate(made["names"]):
        x, y = FIRST_POSITION[0] + POSITION_STEP * index, FIRST_POSITION[1]
        values = {"pos_x": x, "pos_y": y}
        target = p7ws.node(ctx, name)
        await step(session, ctx, "node.set_attributes", target=target, values=values)
    code = fill(MOVE, UID=ctx.ids["uid"], START=FRAMES[0], DURATION=FRAMES[1])
    await tx_val(ctx, code, "p126ap_frames")
    moved = await snap(ctx)
    rec(
        ctx,
        "a_the_nodes_are_set_apart_and_the_frames_changed",
        len({tuple(p) for p in moved["pos"]}) == len(moved["names"])
        and moved["frames"] == [str(v) for v in FRAMES],
        pos=moved["pos"],
        frames=moved["frames"],
    )


def positions(state: dict[str, Any]) -> dict[str, list[int]]:
    return dict(zip(state["names"], state["pos"], strict=True))


async def stage_a(ctx: Ctx) -> None:
    async with server_session(ctx, "p126ap-a") as session:
        await set_apart(session, ctx)
        old = await snap(ctx)
        env = await append(session, ctx)
        new = await snap(ctx)
        result = _result_of(env) or {}
        rows = added_rows(result)
        count = len(old["names"])
        names = [ADDED + str(row.get("was")) for row in rows]
        rec(ctx, "a_the_append_is_made", env.get("ok") is True, **p7ws.told(env))
        rec(
            ctx,
            "a_every_added_node_has_the_prefix",
            len(rows) == count
            and new["names"] == old["names"] + names
            and sorted(new["types"][count:]) == sorted(old["types"]),
            names=new["names"],
        )
        mine = set(names)
        kept = [x for x in new["links"] if x[0] not in mine and x[2] not in mine]
        inside = [x for x in new["links"] if x[0] in mine and x[2] in mine]
        rec(
            ctx,
            "a_the_wiring_is_kept_and_none_crosses",
            kept == old["links"]
            and len(inside) == len(old["links"])
            and len(new["links"]) == len(kept) + len(inside),
            links=new["links"],
        )
        rec(
            ctx,
            "a_only_the_added_reel_clip_is_renamed",
            new["clips"] == sorted([*old["clips"], ADDED + ctx.ids["clip"]]),
            before=old["clips"],
            after=new["clips"],
        )
        now = positions(new)
        rec(
            ctx,
            "a_the_nodes_that_were_there_keep_their_positions",
            all(now.get(name) == pos for name, pos in positions(old).items()),
            before=positions(old),
            after=now,
        )
        rec(ctx, "a_the_frames_are_unchanged", new["frames"] == old["frames"], after=new["frames"])
        added = len(new["names"]) == 2 * count and len(new["clips"]) == len(old["clips"]) + 1
        ctx.ids["was"] = [str(row.get("was")) for row in rows]
        group = (env.get("journal") or {}).get("group")
        out = await do(session, ctx, "journal.revert", {"group": group})
        back = await snap(ctx)
        same = sorted(back["names"]) == sorted(old["names"]) and back["links"] == old["links"]
        ok = added and out.get("ok") is True and same
        rec(ctx, "a_the_revert_takes_the_nodes_away", ok, added=added, after=back)
        ok = added and back["clips"] == old["clips"]
        rec(ctx, "a_the_revert_takes_the_reel_clip_away", ok, added=added)


async def refused(session: Any, ctx: Ctx, label: str, code: str, said: str, **args: Any) -> None:
    before = len(journal_records(ctx))
    env = await append(session, ctx, **args)
    ok = env.get("errorCode") == code and said in str(env.get("error"))
    same = len(journal_records(ctx)) == before
    rec(ctx, f"r_refused_{label}", ok and same, **p7ws.told(env))


async def plan_with_a_connect(session: Any, ctx: Ctx) -> None:
    corrected = PLANNED + next(n for n in ctx.ids["was"] if n.startswith("cc"))
    old = await snap(ctx)
    count = sum(r["type"] == "checkpoint" for r in journal_records(ctx))
    args = {"target": p7ws.batch(ctx), "path": ctx.ids["setup"], "prefix": PLANNED}
    wire = {"source": p7ws.node(ctx, ctx.ids["clip"]), "target": p7ws.node(ctx, corrected)}
    steps = [{"op": APPEND, "args": args}, {"op": "node.connect", "args": wire, "late": True}]
    env = await do(session, ctx, "plan.run", {"steps": steps})
    new = await snap(ctx)
    one = sum(r["type"] == "checkpoint" for r in journal_records(ctx)) == count + 1
    linked = any(x[0] == ctx.ids["clip"] and x[2] == corrected for x in new["links"])
    added = len(new["names"]) == 2 * len(old["names"])
    ok = env.get("ok") is True and one and linked and added
    rec(ctx, "r_a_plan_with_a_late_connect_is_one_checkpoint", ok, **p7ws.told(env))
    group = (env.get("journal") or {}).get("group")
    out = await do(session, ctx, "journal.revert", {"group": group})
    back = await snap(ctx)
    same = sorted(back["names"]) == sorted(old["names"])
    same = same and back["links"] == old["links"] and back["clips"] == old["clips"]
    rec(ctx, "r_the_plan_is_reverted", added and out.get("ok") is True and same, after=back)


async def stage_r(ctx: Ctx) -> None:
    async with server_session(ctx, "p126ap-r") as session:
        unmet, invalid = "PRECONDITION_UNMET", "INVALID_ARGS"
        await refused(session, ctx, "prefix_taken", unmet, "starts with", prefix="c")
        await refused(session, ctx, "bad_prefix", invalid, "prefix must", prefix="1x")
        missing = str(Path(ctx.ids["setup"]).with_name("missing.batch"))
        await refused(session, ctx, "missing_file", unmet, "no setup file", path=missing)
        try:
            await plan_with_a_connect(session, ctx)
        except Exception:
            # the refusal below is still checked when stage a left no names to plan with
            rec(ctx, "r_the_plan_ran", False, error=traceback.format_exc())
        code = fill(MAKE, NAME=f"{PREFIX}_{ctx.ts}_C", PATHS={})
        await tx_val(ctx, code, "p126ap_other", 180.0)
        await refused(session, ctx, "not_current", unmet, "current")


async def stage_z(ctx: Ctx) -> None:
    used = ops_used(ctx.results)
    rec(ctx, "z_every_op_was_called", WANTED_OPS <= set(used), used=used)
    check_envelope_shapes(ctx.results)
    check_logs_and_crash(ctx.results)
    prefix = f"{PREFIX}_{ctx.ts}"
    gone, still = await p7ws.tx(ctx, "cleanup", P=prefix), await p7ws.tx(ctx, "left", P=prefix)
    ok = still == {"reelGroups": [], "batchGroups": [], "libraries": []}
    rec(ctx, "z_everything_this_run_made_is_deleted", ok, deleted=gone, stillThere=still)


async def async_main(ctx: Ctx) -> None:
    try:
        await guarded(ctx, "prepare", prepare)
        if ctx.ids.get("ready"):
            for name, stage in (("a", stage_a), ("r", stage_r)):
                await guarded(ctx, name, stage)
        await guarded(ctx, "z", stage_z)
    finally:
        flame_exit(ctx, "p126ap_exit")
        save_stage(ctx)
        save(ctx.results)


def dry_run() -> int:
    move = fill(MOVE, UID="x", START=FRAMES[0], DURATION=FRAMES[1])
    for code in (fill(MAKE, NAME="x", PATHS={}), fill(SNAP, UID="x"), move):
        compile(PRELUDE + "\n" + code, "<tx>", "exec")
    registry = Registry()
    register_all(registry)
    op = registry.get(APPEND)
    assert op is not None and op.precheck is not None
    for prefix in (ADDED, PLANNED):
        args = {"path": str(Path(__file__).resolve().with_suffix(".batch")), "prefix": prefix}
        refusal = op.precheck(args, None)
        if refusal is not None and refusal.code != "PRECONDITION_UNMET":
            print(f"NG  {prefix}: {refusal.message}")
            return 1
        print(f"OK  {prefix}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", default=str(RUN_DIR_DEFAULT))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.dry_run:
        return dry_run()
    run_dir = Path(args.run_dir)
    refusal = e2e_guard.require_probe_project(run_dir)
    if refusal is not None:
        return refusal
    ts = time.strftime("%y%m%d_%H%M%S")
    journal_dir = OUTPUT_DIR / f"journal_p126ap_e2e_{ts}"
    journal_dir.mkdir(parents=True, exist_ok=True)
    results: Results = {
        "ok": True,
        "steps": [],
        "servers": [],
        "observations": [],
        "journalDir": str(journal_dir),
        "_out_path": OUTPUT_DIR / f"p126_append_e2e_{ts}.json",
    }
    ctx = Ctx(run_dir, results, ts, journal_dir)
    try:
        anyio.run(async_main, ctx)
    except BaseException:
        results["ok"] = False
        results["fatal_error"] = traceback.format_exc()
    save(results)
    failed = [s["name"] for s in results["steps"] if not s["ok"]]
    print(f"Result: {results['_out_path']}")
    print(f"steps={len(results['steps'])} failed={len(failed)}: {failed}")
    print_observations(results)
    return 0 if results.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
