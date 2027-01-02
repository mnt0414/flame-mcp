#!/usr/bin/env python3
"""Real-Flame end-to-end: the `shader` of `node.create`, the note of a new Match Grain, the names
`action.add_media` refuses, the Action resolution `node.set_attributes` does not write and the
`reels` of `batch.list` (run with the `.venv` Python; `scripts/run_e2e.sh p126_small` starts Flame;
`--dry-run` connects to nothing).

Checks: `node.create` with the shipped Accumulate.glsl as `shader` makes one Matchbox node of that
shader, named after it or as `name` says, and its saved setup holds a copy of the shader, which that
of an empty Matchbox does not; a .glsl that is not there is refused and no node is made. A new Match
Grain says in `degraded` what to write: its Red, Green and Blue curves have no key before, and
`node.write_channels` with the channels and value of the note succeeds and reads back.
`action.add_media` refuses `layer1` and adds nothing, and takes `plate1`. `node.set_attributes` of
the resolution of an Action is refused with nothing journaled and the value unchanged, while that
of a Colour Source is written and reverted; a `plan.run` whose second step writes an Action keeps
the first step, and `journal.revert` takes it back. `batch.list` with `reels=true` gives the name,
frames, size and file of the clips of a group that is not current, and leaves the current group.
Read a page at a time, it gives every group once and in the order of the desktop.

What is read back comes from Flame, not from what the op says. Everything is named `P126SM_<ts>_...`
and is deleted at the end by that prefix; then flame.exit().

Stages: o (shader), h (Match Grain, media name, resolution), l (batch.list), z.
"""

from __future__ import annotations

import argparse
import json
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
from p120_render_nodes_e2e import rows_of  # noqa: E402
from p126_common import DESKTOP, MAKE, test_clip  # noqa: E402

from flame_mcp.node_prelude import NODE_HELPER  # noqa: E402
from flame_mcp.ops import register_all  # noqa: E402
from flame_mcp.registry import Registry  # noqa: E402

PREFIX: Final[str] = "P126SM"
SHADER: Final[str] = "/opt/Autodesk/presets/{version}/matchbox/shaders/EXAMPLES/Accumulate.glsl"
SHADER_NAME: Final[str] = "Accumulate"
NAMED: Final[str] = "sm_mb"
COLOURS: Final[tuple[str, ...]] = ("Red", "Green", "Blue")
CLIP_SIZES: Final[dict[str, tuple[int, int]]] = {"small": (640, 360), "wide": (1280, 720)}
CLIP_FRAMES: Final[int] = 24
ACTION_ASKED: Final[dict[str, int]] = {"width": 1280, "height": 960}
SOURCE_ASKED: Final[dict[str, int]] = {"width": 800, "height": 1080, "bit_depth": 16}
"""What p2_1 writes to a Colour Source and reads back."""
LIST_PAGE: Final[int] = 20
"""A page of 100 groups with their reels is over the size of one response."""
MORE_GROUPS: Final[int] = 2 * LIST_PAGE + 5
"""Empty groups, so that the listing has at least three pages in an empty project."""
WANTED_OPS: Final[frozenset[str]] = frozenset(
    {
        "node.create",
        "node.write_channels",
        "node.read_channels",
        "action.add_media",
        "node.set_attributes",
        "batch.list",
        "plan.run",
        "journal.revert",
    }
)

GROUP: Final[str] = "\n".join(
    [DESKTOP, "_b = [_g for _g in _d.batch_groups if _v(_g.uid) == @UID@][0]"]
)
NODE: Final[str] = "\n".join([GROUP, "_n = [_x for _x in _b.nodes if _v(_x.name) == @NAME@][0]"])
NODES: Final[str] = "\n".join(
    [GROUP, "_result = [[_v(_x.name), str(_v(_x.type))] for _x in _b.nodes]"]
)
SAVE: Final[str] = "\n".join([NODE, "_result = _n.save_node_setup(@PATH@)"])
RESOLUTION: Final[str] = "\n".join(
    [
        NODE,
        "_r = _v(_n.resolution)",
        "_result = {_k: _v(getattr(_r, _k)) for _k in ('width', 'height', 'bit_depth')}",
    ]
)
HAS_RESOLUTION: Final[str] = "\n".join([NODE, "_result = 'resolution' in list(_n.attributes)"])
CURRENT: Final[str] = "\n".join([DESKTOP, "_result = _v(_v(_d.current_batch_group).uid)"])
MAKE_MORE: Final[str] = "\n".join(
    [
        DESKTOP,
        "for _i in range(@COUNT@):",
        "    _d.create_batch_group(@NAME@ + '_P%02d' % _i, start_frame=1, duration=24)",
        "_result = len(_d.batch_groups)",
    ]
)
ALL_UIDS: Final[str] = "\n".join([DESKTOP, "_result = [_v(_g.uid) for _g in _d.batch_groups]"])
CODES: Final[tuple[str, ...]] = (NODES, SAVE, RESOLUTION, HAS_RESOLUTION, CURRENT, ALL_UIDS)


async def step(session: Any, ctx: Ctx, op: str, **args: Any) -> dict[str, Any]:
    env = await do(session, ctx, op, args)
    if env.get("ok") is not True:
        raise RuntimeError(f"{op}: {env.get('error')}")
    return dict(_result_of(env) or {})


async def read(ctx: Ctx, code: str, **values: Any) -> Any:
    got = await tx_val(ctx, fill(code, UID=ctx.ids["uid"], **values), "p126sm_read", 180.0)
    if isinstance(got, str) and got.startswith("<transport error"):
        raise RuntimeError(got)
    return got


async def nodes(ctx: Ctx) -> list[list[str]]:
    return list(await read(ctx, NODES))


async def add(session: Any, ctx: Ctx, kind: str, name: str) -> None:
    await step(session, ctx, "node.create", target=p7ws.batch(ctx), type=kind, name=name)


def observe(ctx: Ctx, name: str, **seen: Any) -> None:
    ctx.results["observations"].append({"name": name, "stage": ctx.stage, **seen})


async def prepare(ctx: Ctx) -> None:
    files = OUTPUT_DIR / f"files_p126sm_{ctx.ts}"
    (files / "media").mkdir(parents=True)
    paths = {key: test_clip(files / "media", f"sm_{key}", size) for key, size in CLIP_SIZES.items()}
    more = fill(MAKE_MORE, NAME=f"{PREFIX}_{ctx.ts}", COUNT=MORE_GROUPS)
    await tx_val(ctx, more, "p126sm_more", 180.0)
    listed = await tx_val(
        ctx, fill(MAKE, NAME=f"{PREFIX}_{ctx.ts}_A", PATHS=paths), "p126sm_a", 180.0
    )
    # made last, so it is the current group: the one the other stages work in
    work = await tx_val(ctx, fill(MAKE, NAME=f"{PREFIX}_{ctx.ts}_B", PATHS={}), "p126sm_b", 180.0)
    version = await tx_val(ctx, "_result = flame.get_version()", "p126sm_version")
    ctx.ids.update(
        files=files,
        paths=paths,
        closed=listed,
        uid=work["uid"],
        shader=SHADER.format(version=version),
        ready=True,
    )


async def saved_shader(ctx: Ctx, name: str) -> list[str]:
    """The shader files Flame writes beside the node's setup, from a save of its own."""
    directory = ctx.ids["files"] / f"setup_{name}"
    directory.mkdir()
    await read(ctx, SAVE, NAME=name, PATH=str(directory / "s"))
    return [file.read_text("utf-8", "replace") for file in directory.glob("s.*.glsl")]


async def loaded(session: Any, ctx: Ctx, label: str, wanted: str, **args: Any) -> None:
    before = await nodes(ctx)
    sent = {"target": p7ws.batch(ctx), "type": "Matchbox", "shader": ctx.ids["shader"], **args}
    env = await do(session, ctx, "node.create", sent)
    new = [row for row in await nodes(ctx) if row not in before]
    told = (_result_of(env) or {}).get("shader")
    ok = env.get("ok") is True and new == [[wanted, "Matchbox"]] and told == ctx.ids["shader"]
    rec(ctx, f"o_{label}_is_one_matchbox", ok, new=new, **p7ws.told(env))
    shipped = Path(ctx.ids["shader"]).read_text("utf-8", "replace")
    ok = bool(new) and await saved_shader(ctx, new[0][0]) == [shipped]
    rec(ctx, f"o_{label}_saves_the_shader", ok)


async def stage_o(ctx: Ctx) -> None:
    async with server_session(ctx, "p126sm-o") as session:
        rec(ctx, "o_the_shipped_shader_is_there", Path(ctx.ids["shader"]).is_file())
        await loaded(session, ctx, "the_shader", SHADER_NAME)
        await loaded(session, ctx, "the_named_shader", NAMED, name=NAMED)
        await add(session, ctx, "Matchbox", "sm_empty")
        rec(ctx, "o_an_empty_matchbox_has_no_shader", await saved_shader(ctx, "sm_empty") == [])
        before, count = await nodes(ctx), len(journal_records(ctx))
        missing = str(ctx.ids["files"] / "missing.glsl")
        sent = {"target": p7ws.batch(ctx), "type": "Matchbox", "shader": missing}
        env = await do(session, ctx, "node.create", sent)
        ok = env.get("errorCode") == "PRECONDITION_UNMET"
        ok = ok and "no shader file" in str(env.get("error"))
        ok = ok and await nodes(ctx) == before and len(journal_records(ctx)) == count
        rec(ctx, "o_a_missing_shader_is_refused", ok, **p7ws.told(env))
        # a load gives an empty Matchbox other inputs, so a later revert would not match
        await step(session, ctx, "node.delete", target=p7ws.node(ctx, "sm_empty"))


def parse_note(note: str) -> tuple[list[str], dict[str, Any]]:
    """The channels and the value a Match Grain note says to write."""
    value = re.search(r'\{"keys": \[\[.*?\]\]\}', note)
    first = re.search(r"(\S+:)Red, :Green and :Blue", note)
    if value is None or first is None:
        raise ValueError(f"the note does not say what to write: {note!r}")
    return [first.group(1) + colour for colour in COLOURS], json.loads(value.group(0))


async def curves(session: Any, ctx: Ctx, name: str, channels: list[str]) -> list[dict[str, Any]]:
    args = {"target": p7ws.node(ctx, name), "names": channels, "keys": "values"}
    read_back = await step(session, ctx, "node.read_channels", **args)
    return [row for row in read_back["channels"] if row["place"] in channels]


async def match_grain(session: Any, ctx: Ctx) -> None:
    sent = {"target": p7ws.batch(ctx), "type": "Match Grain", "name": "sm_mg"}
    env = await do(session, ctx, "node.create", sent)
    notes = [n for n in env.get("degraded") or [] if "node.write_channels" in n]
    ok = env.get("ok") is True and len(notes) == 1
    rec(ctx, "h_a_new_match_grain_says_what_to_write", ok, **p7ws.told(env))
    channels, value = parse_note(notes[0])
    before = await curves(session, ctx, "sm_mg", channels)
    ok = sorted(r["place"] for r in before) == sorted(channels)
    ok = ok and all(r["keyCount"] == 0 for r in before)
    rec(ctx, "h_the_curves_of_the_note_are_there_without_keys", ok, rows=before)
    args = {"target": p7ws.node(ctx, "sm_mg"), "channels": {name: value for name in channels}}
    env = await do(session, ctx, "node.write_channels", args)
    ok = env.get("ok") is True and not (_result_of(env) or {}).get("mismatched")
    rec(ctx, "h_the_write_of_the_note_succeeds", ok, **p7ws.told(env))
    after = await curves(session, ctx, "sm_mg", channels)
    ok = len(after) == len(channels) and all(r.get("keys") == value["keys"] for r in after)
    rec(ctx, "h_the_keys_read_back", ok, rows=after)


async def media_state(session: Any, ctx: Ctx) -> tuple[list[str], list[list[str]]]:
    listed = await step(session, ctx, "action.list_nodes", target=p7ws.node(ctx, "sm_ac"))
    return list(listed.get("mediaNodes") or []), await nodes(ctx)


async def media_name(session: Any, ctx: Ctx) -> None:
    before, count = await media_state(session, ctx), len(journal_records(ctx))
    args = {"target": p7ws.node(ctx, "sm_ac"), "name": "layer1"}
    env = await do(session, ctx, "action.add_media", args)
    ok = env.get("errorCode") == "INVALID_ARGS"
    ok = ok and "another name" in str(env.get("error"))
    ok = ok and await media_state(session, ctx) == before and len(journal_records(ctx)) == count
    rec(ctx, "h_add_media_refuses_layer1_and_adds_nothing", ok, **p7ws.told(env))
    env = await do(session, ctx, "action.add_media", {**args, "name": "plate1"})
    media, _ = await media_state(session, ctx)
    ok = env.get("ok") is True and sorted(media) == sorted([*before[0], "plate1"])
    rec(ctx, "h_add_media_takes_plate1", ok, media=media, **p7ws.told(env))


async def write_resolution(
    session: Any, ctx: Ctx, name: str, asked: dict[str, int]
) -> dict[str, Any]:
    args = {"target": p7ws.node(ctx, name), "values": {"resolution": asked}}
    return dict(await do(session, ctx, "node.set_attributes", args))


def refused_resolution(error: Any) -> bool:
    return "does not write the resolution of an Action" in str(error)


async def action_resolution(session: Any, ctx: Ctx) -> None:
    start = await read(ctx, RESOLUTION, NAME="sm_ac")
    count = len(journal_records(ctx))
    env = await write_resolution(session, ctx, "sm_ac", ACTION_ASKED)
    now = await read(ctx, RESOLUTION, NAME="sm_ac")
    differs = any(start[k] != v for k, v in ACTION_ASKED.items())
    ok = env.get("errorCode") == "PRECONDITION_UNMET" and refused_resolution(env.get("error"))
    ok = ok and (_result_of(env) or {}).get("ran") is False
    ok = ok and differs and now == start and len(journal_records(ctx)) == count
    rec(ctx, "h_the_resolution_of_an_action_is_refused", ok, before=start, after=now)
    steps = [
        {"op": "node.create", "args": {"target": p7ws.batch(ctx), "type": "Blur", "name": "sm_bl"}},
        {
            "op": "node.set_attributes",
            "args": {"target": p7ws.node(ctx, "sm_ac"), "values": {"resolution": ACTION_ASKED}},
        },
    ]
    before = await nodes(ctx)
    env = await do(session, ctx, "plan.run", {"steps": steps})
    results = (_result_of(env) or {}).get("steps") or []
    ok = env.get("ok") is not True and len(results) == 2 and results[0].get("ok") is True
    ok = ok and results[1].get("errorCode") == "PRECONDITION_UNMET"
    ok = ok and refused_resolution(results[1].get("error"))
    kept = ["sm_bl", "Blur"] in await nodes(ctx)
    ok = ok and kept and await read(ctx, RESOLUTION, NAME="sm_ac") == start
    rec(ctx, "h_a_plan_keeps_its_first_step_when_the_second_is_refused", ok, **p7ws.told(env))
    group = (env.get("journal") or {}).get("group")
    out = await do(session, ctx, "journal.revert", {"group": group})
    back = await nodes(ctx)
    ok = kept and out.get("ok") is True and sorted(back) == sorted(before)
    rec(ctx, "h_the_revert_takes_the_first_step_back", ok, nodes=back, **p7ws.told(out))


async def other_resolutions(session: Any, ctx: Ctx) -> None:
    await add(session, ctx, "Colour Source", "sm_cs")
    start = await read(ctx, RESOLUTION, NAME="sm_cs")
    env = await write_resolution(session, ctx, "sm_cs", SOURCE_ASKED)
    now = await read(ctx, RESOLUTION, NAME="sm_cs")
    ok = env.get("ok") is True and start != SOURCE_ASKED and now == SOURCE_ASKED
    rec(ctx, "h_the_resolution_of_a_colour_source_is_written", ok, got=now, **p7ws.told(env))
    group = (env.get("journal") or {}).get("group")
    out = await do(session, ctx, "journal.revert", {"group": group})
    back = await read(ctx, RESOLUTION, NAME="sm_cs")
    ok = now != start and out.get("ok") is True and back == start
    rec(ctx, "h_the_revert_restores_the_colour_source", ok, got=back, **p7ws.told(out))
    # what a Resize does with the write is not known: recorded, not judged
    await add(session, ctx, "Resize & Crop", "sm_rz")
    if not await read(ctx, HAS_RESOLUTION, NAME="sm_rz"):
        observe(ctx, "resize_resolution", hasAttribute=False)
        return
    start = await read(ctx, RESOLUTION, NAME="sm_rz")
    env = await write_resolution(session, ctx, "sm_rz", ACTION_ASKED)
    now = await read(ctx, RESOLUTION, NAME="sm_rz")
    observe(ctx, "resize_resolution", before=start, after=now, **p7ws.told(env))


async def stage_h(ctx: Ctx) -> None:
    async with server_session(ctx, "p126sm-h") as session:
        await add(session, ctx, "Action", "sm_ac")
        for name, part in (
            ("grain", match_grain),
            ("media", media_name),
            ("resolution", action_resolution),
            ("others", other_resolutions),
        ):
            try:
                await part(session, ctx)
            except Exception:
                rec(ctx, f"h_{name}_crashed", False, traceback=traceback.format_exc())


async def listed_pages(session: Any, ctx: Ctx) -> list[list[dict[str, Any]]]:
    pages: list[list[dict[str, Any]]] = []
    offset: int | None = 0
    while offset is not None:
        args = {"reels": True, "limit": LIST_PAGE, "offset": offset}
        page = await step(session, ctx, "batch.list", **args)
        if "omitted" in page["items"]:
            raise RuntimeError(f"batch.list left the items of a page out: {page}")
        pages.append(rows_of(page["items"]))
        offset = page.get("nextOffset")
    return pages


def clip_rows(item: dict[str, Any]) -> dict[str, list[Any]]:
    """name -> [frames, width, height, resolved file] of the clips of the reel 'sch'."""
    [reel] = [r for r in rows_of(item["reels"]) if r["name"] == "sch"]
    return {
        clip["name"]: [
            clip["frames"],
            clip["width"],
            clip["height"],
            str(Path(clip["filePath"]).resolve()) if clip.get("filePath") else None,
        ]
        for clip in rows_of(reel["clips"])
    }


async def stage_l(ctx: Ctx) -> None:
    made = ctx.ids["closed"]
    wanted = {
        made["clips"][key]: [CLIP_FRAMES, *CLIP_SIZES[key], str(Path(path).resolve())]
        for key, path in ctx.ids["paths"].items()
    }
    async with server_session(ctx, "p126sm-l") as session:
        before = await read(ctx, CURRENT)
        pages = await listed_pages(session, ctx)
        groups = [item for page in pages for item in page]
        uids, there = [item["uid"] for item in groups], await read(ctx, ALL_UIDS)
        sizes = [len(page) for page in pages]
        ok = len(sizes) >= 3 and set(sizes[:-1]) == {LIST_PAGE} and uids == there
        rec(ctx, "l_the_pages_have_every_group_once_in_order", ok, sizes=sizes, groups=len(there))
        [item] = [item for item in groups if item["uid"] == made["uid"]]
        after = await read(ctx, CURRENT)
        got = clip_rows(item)
        ok = item["isCurrent"] is False and got == wanted and item["clipsTruncated"] is False
        rec(ctx, "l_the_clips_of_a_group_that_is_not_current", ok, got=got, wanted=wanted)
        ok = before == after == ctx.ids["uid"] and before != made["uid"]
        rec(ctx, "l_the_current_group_is_the_same", ok, before=before, after=after)
        observe(ctx, "listed_item", item=item)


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
            for name, stage in (("o", stage_o), ("h", stage_h), ("l", stage_l)):
                await guarded(ctx, name, stage)
        await guarded(ctx, "z", stage_z)
    finally:
        flame_exit(ctx, "p126sm_exit")
        save_stage(ctx)
        save(ctx.results)


def dry_run() -> int:
    values = {"UID": "x", "NAME": "x", "PATH": "x", "COUNT": 1}
    for code in (*CODES, fill(MAKE, NAME="x", PATHS={}), MAKE_MORE):
        compile(PRELUDE + "\n" + fill(code, **values), "<tx>", "exec")
    print("OK  the code sent to Flame compiles")
    helper: dict[str, Any] = {}
    exec(NODE_HELPER, helper)
    channels, value = parse_note(helper["_NODE_NOTES"]["Match Grain"])
    print(f"OK  the note says to write {value} to {channels}")
    registry = Registry()
    register_all(registry)
    media = registry.get("action.add_media")
    create = registry.get("node.create")
    assert media is not None and media.precheck is not None
    assert create is not None and create.precheck is not None
    missing = str(Path(__file__).resolve().with_name("missing.glsl"))
    checks = (
        ("layer1 is refused", media.precheck({"name": "layer1"}, None), "INVALID_ARGS"),
        ("plate passes", media.precheck({"name": "plate1"}, None), None),
        (
            "a missing shader is refused",
            create.precheck({"type": "Matchbox", "shader": missing}, None),
            "PRECONDITION_UNMET",
        ),
    )
    for label, refusal, code_wanted in checks:
        if (None if refusal is None else refusal.code) != code_wanted:
            print(f"NG  {label}: {refusal}")
            return 1
        print(f"OK  {label}")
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
    journal_dir = OUTPUT_DIR / f"journal_p126sm_e2e_{ts}"
    journal_dir.mkdir(parents=True, exist_ok=True)
    results: Results = {
        "ok": True,
        "steps": [],
        "servers": [],
        "observations": [],
        "journalDir": str(journal_dir),
        "_out_path": OUTPUT_DIR / f"p126_small_e2e_{ts}.json",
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
