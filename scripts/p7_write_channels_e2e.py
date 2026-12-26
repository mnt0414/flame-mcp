#!/usr/bin/env python3
"""Real-Flame end-to-end: `node.write_channels` on a GMask Tracer and an Action, and what
`node.save_setup` / `node.load_setup` say about a GMask Tracer (run with the `.venv` Python;
`scripts/run_e2e.sh p7_write_channels` starts Flame; `--dry-run` connects to nothing).

Checks: `node.write_channels` writes a constant, 48 keys and a scale with an offset to the Axis of a
GMask Tracer, and an independent save of the setup holds the same numbers. The connections of the
node stay, `journal.revert` puts the group back, and a `plan.run` of two writes is one checkpoint.
The same write works on an Axis of an Action, also while another Batch group is the current one. A
channel that is not there, one that already is as asked and the `shape` channel are refused without
a journal record. `node.save_setup` of a GMask Tracer answers ok and names the `.mask_node` file,
and `node.load_setup` of the file of another Tracer lists the connections it cut.

The transport builds the material and reads every state back on its own: it saves the node's setup
and takes the lines of the channel out of the file with a pattern, not with the server's parser.
Everything is named `P7WC_<ts>_...` and is deleted at the end by that prefix; then flame.exit().

Stages: t (the Tracer), a (the Action), l (save and load of another Tracer's file), z.
"""

from __future__ import annotations

import argparse
import re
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
from p1_mcp_e2e import (  # noqa: E402
    MEDIA_DIR,
    RUN_DIR_DEFAULT,
    _result_of,
    check_envelope_shapes,
    check_logs_and_crash,
)
from p2_2a_journal_e2e import Ctx, do, guarded, rec, save, save_stage, server_session  # noqa: E402
from p2_4_common import flame_exit, journal_records, ops_used, print_observations  # noqa: E402
from p3_1a_read_e2e import PRELUDE, fill, tx_val  # noqa: E402
from p3_1b_e2e_common import CLEANUP_CODE, LEFT_CODE  # noqa: E402
from p3_2a_e2e_common import OUTPUT_DIR, Results  # noqa: E402

PREFIX: Final[str] = "P7WC"
WRITE: Final[str] = "node.write_channels"
LAST_FRAME: Final[int] = 48
KEYS: Final[list[list[float]]] = [[f, 10.5 * (f - 1)] for f in range(1, LAST_FRAME + 1)]
WANTED_OPS: Final[frozenset[str]] = frozenset(
    {WRITE, "node.save_setup", "node.load_setup", "plan.run", "journal.revert"}
)

FIND: Final[str] = "\n".join(
    [
        "_d = flame.projects.current_project.current_workspace.desktop",
        "_b = [_x for _x in list(_d.batch_groups) if _v(_x.uid) == @UID@][0]",
        "_n = [_x for _x in list(_b.nodes) if _v(_x.name) == @NODE@][0]",
    ]
)
TEMPLATES: Final[dict[str, str]] = {
    "make": "\n".join(
        [
            "_d = flame.projects.current_project.current_workspace.desktop",
            "_b = _d.create_batch_group(@NAME@, start_frame=1, duration=72, reels=['sch'])",
            "_c = _b.import_clip(@PATH@, 'sch')",
            "_result = {'uid': _v(_b.uid), 'clip': _v(_c.name)}",
        ]
    ),
    "save": FIND + "\n_result = _n.save_node_setup(@PATH@)",
    "sockets": FIND + "\n_result = _v(_n.sockets)",
    "current": "_result = _v(flame.batch.uid)",
    "cleanup": CLEANUP_CODE,
    "left": LEFT_CODE,
}


def batch(ctx: Ctx) -> dict[str, Any]:
    return {"kind": "batch", "uid": ctx.ids["uid"]}


def node(ctx: Ctx, name: str) -> dict[str, Any]:
    return {"kind": "node", "batch": batch(ctx), "name": name}


def inner(ctx: Ctx, name: str) -> dict[str, Any]:
    return {"kind": "action_node", "node": node(ctx, name), "name": ctx.ids[f"{name}Axis"]}


async def tx(ctx: Ctx, template: str, **values: Any) -> Any:
    return await tx_val(ctx, fill(TEMPLATES[template], **values), f"p7wc_{template}", 180.0)


async def sockets(ctx: Ctx, name: str) -> Any:
    return await tx(ctx, "sockets", UID=ctx.ids["uid"], NODE=name)


async def numbers(ctx: Ctx, name: str, channel: str) -> list[list[float]] | float | None:
    """The keys (or the constant) of a channel of the node's Axis, from a save of the transport's
    own; None when the file does not have the channel once."""
    ctx.ids["saves"] = ctx.ids.get("saves", 0) + 1
    directory = ctx.ids["files"] / f"{ctx.ids['saves']:03d}_{name}"
    directory.mkdir(parents=True)
    await tx(ctx, "save", UID=ctx.ids["uid"], NODE=name, PATH=str(directory / "s"))
    found = [*directory.glob("s.mask"), *directory.glob("s.action")]
    if len(found) != 1:
        return None
    text = found[0].read_text(encoding="utf-8")
    axis = re.escape(ctx.ids[f"{name}Axis"])
    owner = re.search(rf"^Node Axis\n\tName {axis}\n.*?^End$", text, re.M | re.S)
    block = owner and re.search(
        rf"^\t\tChannel {re.escape(channel)}\n(.*?)^\t\t\tEnd$", owner.group(0), re.M | re.S
    )
    if not block:
        return None
    pairs = re.findall(r"^\t+Frame (\S+)\n\t+Value (\S+)$", block.group(1), re.M)
    if pairs:
        return [[float(f), float(v)] for f, v in pairs]
    value = re.search(r"^\t\t\tValue (\S+)$", block.group(1), re.M)
    return float(value.group(1)) if value else None


def near(got: Any, wanted: Any) -> bool:
    if isinstance(got, list) and isinstance(wanted, list):
        return len(got) == len(wanted) and all(near(a, b) for a, b in zip(got, wanted, strict=True))
    if isinstance(got, list) or isinstance(wanted, list) or got is None or wanted is None:
        return False
    return abs(got - wanted) < 1e-3


async def write(session: Any, ctx: Ctx, name: str, channels: dict[str, Any]) -> dict[str, Any]:
    started = time.monotonic()
    env = await do(session, ctx, WRITE, {"target": inner(ctx, name), "channels": channels})
    print(f"{WRITE} {sorted(channels)}: ok={env.get('ok')} {time.monotonic() - started:.2f} s")
    return dict(env)


def flame_own_lines(result: dict[str, Any]) -> bool:
    """Nothing outside the channels differs but the lines Flame rewrites on the first load."""
    lines = [
        line.split()[0]
        for entry in result.get("otherFilesChanged") or []
        for hunk in entry.get("hunks") or [{"before": ["?"], "after": []}]
        for line in hunk["before"] + hunk["after"]
    ]
    return result.get("otherDifferences") == [] and set(lines) <= {"SceneLinear", "DegreeAngles"}


def told(env: dict[str, Any]) -> dict[str, Any]:
    keys = ("ok", "error", "errorCode", "degraded", "result")
    return {f"env_{key}": env.get(key) for key in keys}


async def prepare(ctx: Ctx) -> None:
    ctx.ids["files"] = OUTPUT_DIR / f"files_p7wc_{ctx.ts}"
    path = str(MEDIA_DIR / "p2" / "p2_len72.mov")
    ctx.ids.update(await tx(ctx, "make", NAME=f"{PREFIX}_{ctx.ts}_B", PATH=path))
    answers = []
    async with server_session(ctx, "p7wc-prepare") as session:

        async def step(op: str, args: dict[str, Any]) -> dict[str, Any]:
            env = await do(session, ctx, op, args)
            answers.append([op, env.get("ok"), env.get("error")])
            return dict(_result_of(env) or {})

        for name, kind in (("tr", "GMask Tracer"), ("tr2", "GMask Tracer"), ("ac", "Action")):
            await step("node.create", {"target": batch(ctx), "type": kind, "name": name})
            wire = {"source": node(ctx, ctx.ids["clip"]), "target": node(ctx, name)}
            await step("node.connect", wire)
            wanted = "GMask" if kind == "GMask Tracer" else "Axis"
            await step("action.create_node", {"target": node(ctx, name), "type": wanted})
            listed = await step("action.list_nodes", {"target": node(ctx, name)})
            axes = [n["name"] for n in listed.get("nodes") or [] if n["type"] == "Axis"]
            ctx.ids[f"{name}Axis"] = axes[-1]
            out = f"{name}_out"
            await step("node.create", {"target": batch(ctx), "type": "Blur", "name": out})
            await step("node.connect", {"source": node(ctx, name), "target": node(ctx, out)})
    ctx.ids["ready"] = all(ok for _op, ok, _error in answers)
    rec(ctx, "prepare_the_nodes_are_there_and_wired", ctx.ids["ready"], answers=answers)


async def judge_refusals(session: Any, ctx: Ctx) -> None:
    before = len(journal_records(ctx))
    for label, channels, code in (
        ("not_there", {"position/w": {"value": 1}}, "PRECONDITION_UNMET"),
        ("already_so", {"position/x": {"scale": 1}}, "PRECONDITION_UNMET"),
        ("shape", {"shape": {"value": 1}}, "INVALID_ARGS"),
    ):
        env = await write(session, ctx, "tr", channels)
        ok = env.get("errorCode") == code and len(journal_records(ctx)) == before
        rec(ctx, f"t_refused_{label}", ok, **told(env))


async def stage_t(ctx: Ctx) -> None:
    wired = await sockets(ctx, "tr")
    start = [await numbers(ctx, "tr", c) for c in ("position/x", "position/y", "scaling/x")]
    async with server_session(ctx, "p7wc-t") as session:
        await judge_refusals(session, ctx)
        channels = {
            "position/x": {"value": 12.5},
            "position/y": {"keys": KEYS},
            "scaling/x": {"scale": 0.5, "offset": 3},
        }
        env = await write(session, ctx, "tr", channels)
        result = _result_of(env) or {}
        got = [await numbers(ctx, "tr", c) for c in channels]
        wanted = [12.5, KEYS, (start[2] or 0) * 0.5 + 3]
        clean = result.get("normalized") == [] and flame_own_lines(result)
        rec(ctx, "t_the_write_is_ok", env.get("ok") is True and clean, **told(env))
        rec(ctx, "t_an_independent_save_holds_the_numbers", near(got, wanted), got=got)
        same = await sockets(ctx, "tr") == wired and result.get("connectionsLost") == []
        rec(ctx, "t_the_connections_stay", same, wired=wired)

        env = await write(session, ctx, "tr", {"position/y": {"scale": 2, "offset": 1}})
        doubled = [[f, 2 * v + 1] for f, v in KEYS]
        got = await numbers(ctx, "tr", "position/y")
        rec(ctx, "t_every_key_is_scaled", env["ok"] is True and near(got, doubled), **told(env))
        out = await do(session, ctx, "journal.revert", {"group": env["journal"]["group"]})
        got = await numbers(ctx, "tr", "position/y")
        rec(ctx, "t_the_revert_puts_the_keys_back", out["ok"] is True and near(got, KEYS), got=got)

        count = sum(r["type"] == "checkpoint" for r in journal_records(ctx))
        steps = [
            {"op": WRITE, "args": {"target": inner(ctx, "tr"), "channels": {c: {"value": v}}}}
            for c, v in (("position/x", -7), ("position/y", 8))
        ]
        env = await do(session, ctx, "plan.run", {"steps": steps})
        got = [await numbers(ctx, "tr", c) for c in ("position/x", "position/y")]
        one = sum(r["type"] == "checkpoint" for r in journal_records(ctx)) == count + 1
        ok = env.get("ok") is True and near(got, [-7, 8]) and one
        rec(ctx, "t_a_plan_of_two_writes_is_one_checkpoint", ok, got=got, **told(env))
        await do(session, ctx, "journal.revert", {"group": env["journal"]["group"]})
        got = [await numbers(ctx, "tr", c) for c in ("position/x", "position/y")]
        rec(ctx, "t_one_revert_puts_both_back", near(got, [12.5, KEYS]), got=got)


async def stage_a(ctx: Ctx) -> None:
    wired = await sockets(ctx, "ac")
    async with server_session(ctx, "p7wc-a") as session:
        env = await write(session, ctx, "ac", {"rotation/z": {"keys": KEYS}})
        got = await numbers(ctx, "ac", "rotation/z")
        result = _result_of(env) or {}
        clean = result.get("normalized") == [] and flame_own_lines(result)
        wired_now = await sockets(ctx, "ac")
        ok = env.get("ok") is True and clean and near(got, KEYS) and wired_now == wired
        rec(ctx, "a_the_axis_of_an_action_takes_the_keys", ok, got=got, **told(env))

        # a new Batch group is the current one
        path = str(MEDIA_DIR / "p2" / "p2_len72.mov")
        other = await tx(ctx, "make", NAME=f"{PREFIX}_{ctx.ts}_C", PATH=path)
        current = await tx(ctx, "current")
        env = await write(session, ctx, "ac", {"rotation/z": {"value": 30}})
        got = await numbers(ctx, "ac", "rotation/z")
        same = current == other["uid"] == await tx(ctx, "current")
        ok = env.get("ok") is True and near(got, 30) and same
        rec(ctx, "a_a_group_that_is_not_current_is_written", ok, got=got, now=current, **told(env))


async def stage_l(ctx: Ctx) -> None:
    wired = await sockets(ctx, "tr2")
    async with server_session(ctx, "p7wc-l") as session:
        path = str(ctx.ids["files"] / "own")
        env = await do(session, ctx, "node.save_setup", {"target": node(ctx, "tr"), "path": path})
        saved = _result_of(env) or {}
        ok = env.get("ok") is True and saved.get("extension") == ".mask_node"
        rec(ctx, "l_save_setup_names_the_mask_node_file", ok, **told(env))
        args = {"target": node(ctx, "tr2"), "path": saved.get("path")}
        env = await do(session, ctx, "node.load_setup", args)
        result, now = _result_of(env) or {}, await sockets(ctx, "tr2")
        gone = [
            {"side": side, "socket": socket, "node": name}
            for side in ("input", "output")
            for socket, names in wired[side].items()
            for name in names
            if name not in (now[side].get(socket) or [])
        ]
        ok = env.get("ok") is True and bool(gone) and result.get("connectionsLost") == gone
        rec(ctx, "l_load_setup_lists_the_connections_it_cut", ok, gone=gone, **told(env))


async def stage_z(ctx: Ctx) -> None:
    used = ops_used(ctx.results)
    rec(ctx, "z_every_op_was_called", WANTED_OPS <= set(used), used=used)
    left = [p.name for p in (Path(ctx.journal_dir) / "setups").glob("*")]
    rec(ctx, "z_no_work_directory_is_left", left == [], left=left)
    check_envelope_shapes(ctx.results)
    check_logs_and_crash(ctx.results)
    prefix = f"{PREFIX}_{ctx.ts}"
    gone, still = await tx(ctx, "cleanup", P=prefix), await tx(ctx, "left", P=prefix)
    ok = still == {"reelGroups": [], "batchGroups": [], "libraries": []}
    rec(ctx, "z_everything_this_run_made_is_deleted", ok, deleted=gone, stillThere=still)


async def async_main(ctx: Ctx) -> None:
    try:
        await guarded(ctx, "prepare", prepare)
        if ctx.ids.get("ready"):
            for name, stage in (("t", stage_t), ("a", stage_a), ("l", stage_l)):
                await guarded(ctx, name, stage)
        await guarded(ctx, "z", stage_z)
    finally:
        flame_exit(ctx, "p7wc_exit")
        save_stage(ctx)
        save(ctx.results)


def dry_run() -> int:
    for name, template in TEMPLATES.items():
        code = PRELUDE + "\n" + re.sub(r"@[A-Z_0-9]+@", "'x'", template)
        compile(code, f"<{name}>", "exec")
        print(f"OK  {name}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", default=str(RUN_DIR_DEFAULT))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.dry_run:
        return dry_run()
    run_dir = Path(args.run_dir)
    refused = e2e_guard.require_probe_project(run_dir)
    if refused is not None:
        return refused
    ts = time.strftime("%y%m%d_%H%M%S")
    journal_dir = OUTPUT_DIR / f"journal_p7wc_e2e_{ts}"
    journal_dir.mkdir(parents=True, exist_ok=True)
    results: Results = {
        "ok": True,
        "steps": [],
        "servers": [],
        "observations": [],
        "journalDir": str(journal_dir),
        "_out_path": OUTPUT_DIR / f"p7_write_channels_e2e_{ts}.json",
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
