#!/usr/bin/env python3
"""Real-Flame end-to-end: `nodes` of `render.batch` and `render.plan` (run with the `.venv` Python;
`scripts/run_e2e.sh p120_render_nodes` starts Flame; `--dry-run` connects to nothing).

Checks: `render.batch` with `nodes` writes only the files of the named Write File, in a Batch group
that is not the current one and in the current one, also when another output node has no input. Of
two nodes of one name `pos` picks one. Every bypass is afterwards what it was, read from Flame by
itself, and the journal has the old values. `render.plan` lists the same nodes and changes nothing.
A named node that is bypassed or has no input is refused with nothing changed. A render that fails
puts the bypass back. The second of two calls sent together is refused. After a wait that ended too
early `journal.check` says that the bypass came back. A bypass that a lost render left on is found
by `journal.check` and taken off by `journal.revert`, only with `force=true`: it may be someone's.

The lost render is not made by stopping Flame: the record of a finished render is written again
into this run's own journal without its end, and the bypass is set by hand. Everything is named
`P12N_<ts>_...` and is deleted at the end by that prefix; the rendered files stay in
`p3/files_p12n_<ts>/`. Then flame.exit().

Stages: n (named nodes), s (one name twice), r (refusals), f (a failing render), c (two calls),
t (a short wait), l (a lost render), z.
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
from p3_2a_e2e_common import OUTPUT_DIR, Results  # noqa: E402
from p7_action_edit_e2e import step  # noqa: E402
from p7_write_shape_e2e import FIND, batch, node  # noqa: E402
from p7_write_shape_e2e import TEMPLATES as SHAPE_TEMPLATES  # noqa: E402

from flame_mcp.journal import Journal, now_iso  # noqa: E402

PREFIX: Final[str] = "P12N"
WRITERS: Final[tuple[str, ...]] = ("w1", "w2", "w3", "twin", "twin_b", "long")
OFF: Final[str] = "w3"
OPEN: Final[str] = "r_open"
TWIN_X: Final[int] = 777
LONG_FRAMES: Final[int] = 72
CHECK_EVERY_S: Final[float] = 3.0
CHECK_TRIES: Final[int] = 40
WANTED_OPS: Final[frozenset[str]] = frozenset(
    {"render.plan", "render.batch", "journal.check", "journal.revert"}
)
TEMPLATES: Final[dict[str, str]] = {
    **{name: SHAPE_TEMPLATES[name] for name in ("make", "cleanup", "left")},
    "decoy": "\n".join(
        [
            "_d = flame.projects.current_project.current_workspace.desktop",
            "_x = _d.create_batch_group(@NAME@, start_frame=1, duration=5, reels=['sch'])",
            "_result = _v(_v(_d.current_batch_group).uid)",
        ]
    ),
    "current": "\n".join(
        [
            "_d = flame.projects.current_project.current_workspace.desktop",
            "_result = _v(_v(_d.current_batch_group).uid)",
        ]
    ),
    "outputs": "\n".join(
        [
            FIND.rsplit("\n", 1)[0],
            "_r = [_x for _x in list(_b.nodes)"
            " if type(_x).__name__ in ('PyWriteFileNode', 'PyRenderNode')]",
            "_result = [[_v(_x.name), [int(_v(_x.pos_x)), int(_v(_x.pos_y))], _v(_x.bypass)]"
            " for _x in _r]",
        ]
    ),
    "twin": "\n".join(
        [
            FIND,
            "_n.pos_x.set_value(type(_v(_n.pos_x))(@X@))",
            "_n.name.set_value(@NEW@)",
            "_result = _v(_n.name)",
        ]
    ),
    "untwin": "\n".join(
        [
            FIND.rsplit("\n", 1)[0],
            "_n = [_x for _x in list(_b.nodes) if _v(_x.name) == @NODE@"
            " and int(_v(_x.pos_x)) == @X@][0]",
            "_n.name.set_value(@NEW@)",
            "_n.pos_x.set_value(type(_v(_n.pos_x))(@OLDX@))",
            "_result = _v(_n.name)",
        ]
    ),
    "bypass": FIND + "\n_n.bypass.set_value(@VALUE@)\n_result = _v(_n.bypass)",
}


async def tx(ctx: Ctx, template: str, **values: Any) -> Any:
    return await tx_val(ctx, fill(TEMPLATES[template], **values), f"p12n_{template}", 90.0)


async def outputs(ctx: Ctx) -> list[list[Any]]:
    """[name, pos, bypass] of every output node, read without the op."""
    return list(await tx(ctx, "outputs", UID=ctx.ids["uid"]))


def files(ctx: Ctx) -> dict[str, int]:
    """Frames on disk per Write File directory."""
    root: Path = ctx.ids["files"]
    return {d.name: len(list(d.glob("*.exr"))) for d in sorted(root.iterdir()) if d.is_dir()}


def gained(before: dict[str, int], after: dict[str, int]) -> dict[str, int]:
    return {k: n - before.get(k, 0) for k, n in after.items() if n != before.get(k, 0)}


async def render(session: Any, ctx: Ctx, *named: dict[str, Any], **extra: Any) -> dict[str, Any]:
    args = {"target": batch(ctx), "nodes": list(named), **extra}
    return dict(await do(session, ctx, "render.batch", args))


def result_of(env: dict[str, Any]) -> dict[str, Any]:
    return dict(_result_of(env) or {})


def rows_of(value: Any) -> list[dict[str, Any]]:
    """A list of objects, also in the {columns, rows} form the server sends for three or more."""
    if isinstance(value, dict) and "columns" in value:
        return [dict(zip(value["columns"], row, strict=True)) for row in value["rows"]]
    return list(value or [])


def all_back(env_or_entry: dict[str, Any]) -> bool:
    rows = rows_of(env_or_entry.get("temporaryBypass"))
    return bool(rows) and all(row.get("restored") is True for row in rows)


async def add_writer(session: Any, ctx: Ctx, name: str, frames: int) -> None:
    out = ctx.ids["files"] / name
    out.mkdir(parents=True)
    await step(session, ctx, "node.create", target=batch(ctx), type="Write File", name=name)
    wire = {"source": node(ctx, ctx.ids["clip"]), "target": node(ctx, name)}
    await step(session, ctx, "node.connect", **wire)
    values = {"media_path": f"{out}/", "range_start": 1, "range_end": frames}
    await step(session, ctx, "node.set_attributes", target=node(ctx, name), values=values)


async def prepare(ctx: Ctx) -> None:
    ctx.ids["files"] = OUTPUT_DIR / f"files_p12n_{ctx.ts}"
    path = str(MEDIA_DIR / "p2" / "p2_len72.mov")
    ctx.ids.update(await tx(ctx, "make", NAME=f"{PREFIX}_{ctx.ts}_A", PATH=path))
    async with server_session(ctx, "p12n-prepare") as session:
        for name in WRITERS:
            await add_writer(session, ctx, name, LONG_FRAMES if name == "long" else 2)
        await step(session, ctx, "node.create", target=batch(ctx), type="Render", name=OPEN)
        await step(
            session, ctx, "node.set_attributes", target=node(ctx, OFF), values={"bypass": True}
        )
    ctx.ids["ready"] = True
    rec(ctx, "prepare_the_nodes_are_there", True)


async def one_named(session: Any, ctx: Ctx, label: str, name: str) -> None:
    before, on_disk = await outputs(ctx), files(ctx)
    env = await render(session, ctx, node(ctx, name))
    result, new = result_of(env), gained(on_disk, files(ctx))
    rec(
        ctx,
        f"{label}_only_the_named_node_wrote",
        env.get("ok") is True and new == {name: 2},
        new=new,
        error=env.get("error"),
        result=result,
    )
    rec(
        ctx,
        f"{label}_every_bypass_is_as_before",
        await outputs(ctx) == before
        and all_back(result)
        and result.get("bypassNotRestored") is None,
        before=before,
    )


async def stage_n(ctx: Ctx) -> None:
    before = await outputs(ctx)
    async with server_session(ctx, "p12n-n") as session:
        now = await tx(ctx, "current")
        rec(ctx, "n_a_new_group_is_the_current_one", now == ctx.ids["uid"], current=now)
        await one_named(session, ctx, "n_current", "w2")
        on_disk = files(ctx)
        plan = await step(session, ctx, "render.plan", target=batch(ctx), nodes=[node(ctx, "w1")])
        picked = plan["selection"]
        off = sorted(row["name"] for row in rows_of(picked["bypass"]))
        wanted = sorted(row[0] for row in before if row[0] != "w1" and row[2] is False)
        rec(
            ctx,
            "n_the_plan_lists_both_and_changes_nothing",
            [row["name"] for row in rows_of(picked["render"])] == ["w1"]
            and off == wanted
            and await outputs(ctx) == before
            and files(ctx) == on_disk,
            selection=picked,
        )
        now = await tx(ctx, "decoy", NAME=f"{PREFIX}_{ctx.ts}_DECOY")
        rec(ctx, "n_another_group_is_the_current_one", now not in (None, ctx.ids["uid"]))
        await one_named(session, ctx, "n_not_current", "w1")
    intents = [
        r for r in journal_records(ctx) if r.get("type") == "intent" and r.get("kind") == "render"
    ]
    ctx.ids["intent"] = intents[-1] if intents else None
    kept = sorted(row["name"] for row in intents[-1]["temporaryBypass"]) if intents else None
    rec(ctx, "n_the_intent_has_the_old_values", kept == wanted, kept=kept)


async def stage_s(ctx: Ctx) -> None:
    [old_x] = [row[1][0] for row in await outputs(ctx) if row[0] == "twin_b"]
    name = await tx(ctx, "twin", UID=ctx.ids["uid"], NODE="twin_b", NEW="twin", X=TWIN_X)
    try:
        await twins(ctx, name)
    finally:
        await tx(ctx, "untwin", UID=ctx.ids["uid"], NODE=name, NEW="twin_b", X=TWIN_X, OLDX=old_x)


async def twins(ctx: Ctx, name: str) -> None:
    places = [row[1] for row in await outputs(ctx) if row[0] == "twin"]
    places.sort(key=lambda pos: int(pos[0]) == TWIN_X)
    ctx.results["observations"].append({"name": "s_twin", "renamed": name, "pos": places})
    if len(places) != 2:
        rec(ctx, "s_flame_gave_the_second_node_another_name", True, kind="observation", now=name)
        return
    before, on_disk = await outputs(ctx), files(ctx)
    async with server_session(ctx, "p12n-s") as session:
        env = await render(session, ctx, node(ctx, "twin"))
        rec(
            ctx,
            "s_the_name_alone_is_refused",
            env.get("errorCode") == "SELECTOR_AMBIGUOUS",
            error=env.get("error"),
        )
        env = await render(session, ctx, {**node(ctx, "twin"), "pos": places[1]})
    new = gained(on_disk, files(ctx))
    rec(
        ctx,
        "s_pos_picks_the_second",
        env.get("ok") is True and new == {"twin_b": 2},
        new=new,
        error=env.get("error"),
    )
    rec(ctx, "s_every_bypass_is_as_before", await outputs(ctx) == before)


async def stage_r(ctx: Ctx) -> None:
    before, on_disk, records = await outputs(ctx), files(ctx), len(journal_records(ctx))
    async with server_session(ctx, "p12n-r") as session:
        for name, code in ((OFF, "node_bypassed"), (OPEN, "node_unwired")):
            env = await render(session, ctx, node(ctx, name))
            codes = [p["code"] for p in rows_of(result_of(env).get("problems"))]
            rec(
                ctx,
                f"r_{code}_is_refused",
                env.get("errorCode") == "PRECONDITION_UNMET" and codes == [code],
                codes=codes,
            )
        for name, code in ((ctx.ids["clip"], "SELECTOR_TYPE"), ("nope", "SELECTOR_EMPTY")):
            env = await render(session, ctx, node(ctx, name))
            rec(ctx, f"r_{code}", env.get("errorCode") == code, error=env.get("error"))
        env = await render(session, ctx)
        rec(ctx, "r_an_empty_list_is_refused", env.get("errorCode") == "INVALID_ARGS")
    rec(
        ctx,
        "r_nothing_changed",
        await outputs(ctx) == before
        and files(ctx) == on_disk
        and len(journal_records(ctx)) == records,
    )


async def stage_f(ctx: Ctx) -> None:
    """The directory of the node takes no file, so Flame cannot write."""
    out = ctx.ids["files"] / "locked"
    async with server_session(ctx, "p12n-f") as session:
        await add_writer(session, ctx, "locked", 2)
        before = await outputs(ctx)
        out.chmod(0o555)
        try:
            env = await render(session, ctx, node(ctx, "locked"))
        finally:
            out.chmod(0o755)
    result = result_of(env)
    rec(
        ctx,
        "f_the_render_is_not_ok",
        env.get("ok") is False,
        error=env.get("error"),
        errorCode=env.get("errorCode"),
        ran=result.get("ran"),
    )
    rec(ctx, "f_every_bypass_is_as_before", await outputs(ctx) == before and all_back(result))


async def stage_c(ctx: Ctx) -> None:
    got: list[dict[str, Any]] = []
    async with server_session(ctx, "p12n-c") as session:
        for name in ("c1", "c2"):
            await add_writer(session, ctx, name, 24)
        before, on_disk = await outputs(ctx), files(ctx)

        async def one(name: str) -> None:
            got.append(await render(session, ctx, node(ctx, name)))

        async with anyio.create_task_group() as group:
            group.start_soon(one, "c1")
            group.start_soon(one, "c2")
    new = gained(on_disk, files(ctx))
    codes = sorted(str(env.get("errorCode")) for env in got)
    rec(
        ctx,
        "c_one_renders_and_the_other_is_refused",
        codes == ["None", "PRECONDITION_UNMET"] and list(new.values()) == [24],
        new=new,
        errors=[env.get("error") for env in got],
    )
    rec(ctx, "c_every_bypass_is_as_before", await outputs(ctx) == before)


async def check_until_known(session: Any, ctx: Ctx, group: str) -> dict[str, Any]:
    entry: dict[str, Any] = {}
    for _ in range(CHECK_TRIES):
        env = await do(session, ctx, "journal.check", {"group": group})
        checked = rows_of(result_of(env).get("checked"))
        entry = checked[0] if checked else {}
        if entry.get("verdict") not in (None, "unknown"):
            break
        await anyio.sleep(CHECK_EVERY_S)
    return entry


async def stage_t(ctx: Ctx) -> None:
    before = await outputs(ctx)
    async with server_session(ctx, "p12n-t") as session:
        env = await render(session, ctx, node(ctx, "long"), timeout_s=1)
        if env.get("ok") is True and not env.get("pending"):
            rec(ctx, "t_the_render_ended_in_time", True, kind="observation")
            return
        entry = await check_until_known(session, ctx, str((env.get("journal") or {}).get("group")))
    rec(
        ctx,
        "t_check_says_the_bypass_came_back",
        entry.get("verdict") == "landed" and all_back(entry),
        ended=env.get("errorCode"),
        entry=entry,
    )
    rec(ctx, "t_every_bypass_is_as_before", await outputs(ctx) == before)


async def stage_l(ctx: Ctx) -> None:
    lost = {**ctx.ids["intent"], "id": f"i_p12n_{ctx.ts}", "group": f"g_p12n_{ctx.ts}"}
    lost.pop("handle", None)
    lost["ts"] = now_iso()
    before = await outputs(ctx)
    Journal(ctx.journal_dir).append(lost)
    await tx(ctx, "bypass", UID=ctx.ids["uid"], NODE="w2", VALUE=True)
    async with server_session(ctx, "p12n-l") as session:
        entry = await check_until_known(session, ctx, lost["group"])
        left = [r["name"] for r in rows_of(entry.get("temporaryBypass")) if not r["restored"]]
        rec(ctx, "l_check_names_the_node_left_bypassed", left == ["w2"], entry=entry)
        refused = await do(session, ctx, "journal.revert", {"group": lost["group"]})
        still = {row[0]: row[2] for row in await outputs(ctx)}
        rec(
            ctx,
            "l_revert_without_force_leaves_it",
            refused.get("errorCode") == "PRECONDITION_UNMET" and still.get("w2") is True,
            error=refused.get("error"),
        )
        env = await do(session, ctx, "journal.revert", {"group": lost["group"], "force": True})
        rec(
            ctx,
            "l_revert_with_force_takes_it_off",
            env.get("ok") is True and await outputs(ctx) == before,
            error=env.get("error"),
            result=result_of(env),
        )
        again = await do(session, ctx, "journal.revert", {"group": lost["group"]})
        rec(ctx, "l_a_second_revert_is_refused", again.get("ok") is False)


async def stage_z(ctx: Ctx) -> None:
    used = ops_used(ctx.results)
    rec(ctx, "z_every_op_was_called", WANTED_OPS <= set(used), used=used)
    check_envelope_shapes(ctx.results)
    check_logs_and_crash(ctx.results)
    prefix = f"{PREFIX}_{ctx.ts}"
    gone, still = await tx(ctx, "cleanup", P=prefix), await tx(ctx, "left", P=prefix)
    ok = still == {"reelGroups": [], "batchGroups": [], "libraries": []}
    rec(ctx, "z_everything_this_run_made_is_deleted", ok, deleted=gone, stillThere=still)


STAGES: Final[dict[str, Any]] = {
    "n": stage_n,
    "s": stage_s,
    "r": stage_r,
    "f": stage_f,
    "c": stage_c,
    "t": stage_t,
    "l": stage_l,
}


async def async_main(ctx: Ctx) -> None:
    try:
        await guarded(ctx, "prepare", prepare)
        if ctx.ids.get("ready"):
            for name, stage in STAGES.items():
                await guarded(ctx, name, stage)
        await guarded(ctx, "z", stage_z)
    finally:
        flame_exit(ctx, "p12n_exit")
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
    journal_dir = OUTPUT_DIR / f"journal_p12n_e2e_{ts}"
    journal_dir.mkdir(parents=True, exist_ok=True)
    results: Results = {
        "ok": True,
        "steps": [],
        "servers": [],
        "observations": [],
        "journalDir": str(journal_dir),
        "_out_path": OUTPUT_DIR / f"p120_render_nodes_e2e_{ts}.json",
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
