#!/usr/bin/env python3
"""Real-Flame end-to-end: what is inside an Action, taken apart and filled (run with the `.venv`
Python; `scripts/run_e2e.sh p7_action_edit` starts Flame; `--dry-run` connects to nothing).

Checks: `action.add_media` makes a media layer that a clip can be wired to and that moves with its
Axis in the rendered image. `action.disconnect` cuts the link of a GMask, which cuts the layer with
a link or without. `action.delete_node` removes an inner node and leaves its children; with the
mask gone the image is whole again; the camera Default is refused. `action.import_fbx` brings in
the camera and the keyed Axis of an FBX that Flame wrote, each key one frame later.
`action.set_hidden` takes the mask out of the image and puts it back, and the wires of the Action
stay. `action.list_nodes` returns the links. `journal.revert` undoes the layer and the import. In a
group that is not current, `action.add_media` and `action.import_fbx` are refused, and
`action.disconnect` and `action.delete_node` work.

The image is measured from the rendered files. Everything is named `P7AE_<ts>_...` and is deleted
at the end by that prefix; then flame.exit().

Stages: m (a media layer), g (a GMask), d (delete), f (FBX), n (not current), z.
"""

from __future__ import annotations

import argparse
import re
import subprocess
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
from p7_write_shape_e2e import FIND, HEIGHT, WIDTH, batch, node, rectangle, told  # noqa: E402
from p7_write_shape_e2e import TEMPLATES as SHAPE_TEMPLATES  # noqa: E402

PREFIX: Final[str] = "P7AE"
MOVE_X: Final[int] = 300
LEFT: Final[list[dict[str, Any]]] = rectangle(-1000, -600, 0, 600)
"""The left half of the image and more."""
KEYS: Final[list[list[float]]] = [[1, 0], [10, 90], [20, -40]]
WANTED_OPS: Final[frozenset[str]] = frozenset(
    {
        "action.add_media",
        "action.disconnect",
        "action.delete_node",
        "action.import_fbx",
        "action.set_hidden",
        "action.list_nodes",
        "journal.revert",
    }
)
TEMPLATES: Final[dict[str, str]] = {
    **{name: SHAPE_TEMPLATES[name] for name in ("make", "sockets", "cleanup", "left")},
    "export": FIND + "\n_result = repr(_n.export_fbx(@PATH@, bake_animation=False))",
}


def inner(ctx: Ctx, action: str, name: str) -> dict[str, Any]:
    return {"kind": "action_node", "node": node(ctx, action), "name": name}


async def tx(ctx: Ctx, template: str, **values: Any) -> Any:
    return await tx_val(ctx, fill(TEMPLATES[template], **values), f"p7ae_{template}", 180.0)


async def step(session: Any, ctx: Ctx, op: str, **args: Any) -> dict[str, Any]:
    """The result of a call that has to work for the rest to mean anything."""
    env = await do(session, ctx, op, args)
    if env.get("ok") is not True:
        raise RuntimeError(f"{op}: {env.get('error')}")
    return dict(_result_of(env) or {})


async def look(session: Any, ctx: Ctx, action: str) -> dict[str, Any]:
    """`types` {name: type}, `links` [(parent, child, type)] and `media` of an Action."""
    got = await step(session, ctx, "action.list_nodes", target=node(ctx, action))
    return {
        "types": {row["name"]: row["type"] for row in got["nodes"]},
        "links": [(x["parent"], x["child"], x["linkType"]) for x in got["links"] or []],
        "media": got["mediaNodes"],
    }


def added(env: dict[str, Any], kind: str) -> str:
    """The name of the one new inner node of the type."""
    rows = (_result_of(env) or {}).get("added") or []
    return next((str(row["name"]) for row in rows if row["type"] == kind), "?")


async def image(session: Any, ctx: Ctx, name: str) -> bytes:
    """Frame 1 of the Action's comp, 8-bit grey."""
    directory = ctx.ids["files"] / name
    directory.mkdir(parents=True)
    values = {"media_path": str(directory) + "/"}
    await step(session, ctx, "node.set_attributes", target=node(ctx, "wr"), values=values)
    await step(session, ctx, "render.batch", target=batch(ctx))
    command = ["ffmpeg", "-v", "error", "-i", str(next(iter(sorted(directory.rglob("*.exr")))))]
    command += ["-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"]
    raw = subprocess.run(command, check=True, capture_output=True, timeout=60).stdout
    if len(raw) != WIDTH * HEIGHT:
        raise RuntimeError(f"{name}: {len(raw)} bytes, not {WIDTH}x{HEIGHT}")
    return raw


def rows_of(raw: bytes) -> list[bytes]:
    return [raw[y * WIDTH : (y + 1) * WIDTH] for y in range(0, HEIGHT, 20)]


def farthest(one: bytes, two: bytes) -> int:
    return max((abs(a - b) for a, b in zip(one, two, strict=True)), default=0)


async def prepare(ctx: Ctx) -> None:
    ctx.ids["files"] = OUTPUT_DIR / f"files_p7ae_{ctx.ts}"
    path = str(MEDIA_DIR / "p2" / "p2_len72.mov")
    ctx.ids.update(await tx(ctx, "make", NAME=f"{PREFIX}_{ctx.ts}_A", PATH=path))
    async with server_session(ctx, "p7ae-prepare") as session:
        for name in ("ac", "src", "dst"):
            await step(session, ctx, "node.create", target=batch(ctx), type="Action", name=name)
        await step(session, ctx, "node.create", target=batch(ctx), type="Write File", name="wr")
        wire = {"source": node(ctx, "ac"), "target": node(ctx, "wr")}
        await step(session, ctx, "node.connect", **wire)
        values = {"range_start": 1, "range_end": 2}
        await step(session, ctx, "node.set_attributes", target=node(ctx, "wr"), values=values)
    ctx.ids["ready"] = True
    rec(ctx, "prepare_the_nodes_are_there", True)


async def stage_m(ctx: Ctx) -> None:
    async with server_session(ctx, "p7ae-m") as session:
        env = await do(
            session, ctx, "action.add_media", {"target": node(ctx, "ac"), "name": "plate"}
        )
        axis, surface = added(env, "Axis"), added(env, "Surface")
        ctx.ids.update(axis=axis, surface=surface)
        seen = await look(session, ctx, "ac")
        linked = (axis, surface, "default") in seen["links"]
        ok = env.get("ok") is True and seen["media"] == ["plate"] and linked
        rec(ctx, "m_a_layer_with_its_surface_is_made", ok, seen=seen, **told(env))
        for socket in ("Front", "Matte"):
            wire = {"source": node(ctx, ctx.ids["clip"]), "target": node(ctx, "plate")}
            await step(session, ctx, "node.connect", **wire, target_socket=socket)
        rest = await image(session, ctx, "rest")
        ctx.ids["rest"] = rest
        rec(ctx, "m_the_clip_is_in_the_image", len(set(rest)) > 2, values=len(set(rest)))
        move = {"position/x": {"value": MOVE_X}}
        await step(
            session, ctx, "node.write_channels", target=inner(ctx, "ac", axis), channels=move
        )
        moved = await image(session, ctx, "moved")
        off = max(
            farthest(a[: WIDTH - MOVE_X - 1], b[MOVE_X : WIDTH - 1])
            for a, b in zip(rows_of(rest), rows_of(moved), strict=True)
        )
        same = max(farthest(a, b) for a, b in zip(rows_of(rest), rows_of(moved), strict=True))
        rec(ctx, "m_the_layer_moves_with_its_axis", off <= 1 < same, off=off, unmoved=same)
        back = {"position/x": {"value": 0}}
        await step(
            session, ctx, "node.write_channels", target=inner(ctx, "ac", axis), channels=back
        )

        env = await do(session, ctx, "action.add_media", {"target": node(ctx, "ac")})
        out = await do(session, ctx, "journal.revert", {"group": env["journal"]["group"]})
        seen = await look(session, ctx, "ac")
        ok = env.get("ok") is True and out.get("ok") is True and seen["media"] == ["plate"]
        rec(ctx, "m_the_revert_removes_a_layer", ok, seen=seen, **told(out))
        taken = {"target": node(ctx, "dst"), "name": "plate"}
        env = await do(session, ctx, "action.add_media", taken)
        rec(ctx, "m_a_taken_name_is_refused", env.get("errorCode") == "INVALID_ARGS", **told(env))


def halves(raw: bytes) -> tuple[int, int]:
    """The brightest pixel of the left half and of the right half."""
    middle = WIDTH // 2
    rows = rows_of(raw)
    return max(max(r[: middle - 2]) for r in rows), max(max(r[middle + 2 :]) for r in rows)


async def stage_g(ctx: Ctx) -> None:
    async with server_session(ctx, "p7ae-g") as session:
        await step(session, ctx, "action.create_node", target=node(ctx, "ac"), type="GMask")
        seen = await look(session, ctx, "ac")
        mask = next(name for name, kind in seen["types"].items() if kind == "GMask")
        ctx.ids["mask"] = mask
        ctx.ids["holder"] = next(p for p, child, _kind in seen["links"] if child == mask)
        await step(session, ctx, "action.write_shape", target=inner(ctx, "ac", mask), points=LEFT)
        ends = {
            "parent": inner(ctx, "ac", mask),
            "child": inner(ctx, "ac", ctx.ids["surface"]),
            "link_type": "GMask",
        }
        await step(session, ctx, "action.connect", **ends)
        got, rest = halves(await image(session, ctx, "masked")), halves(ctx.ids["rest"])
        cut_out = got[0] == 0 < rest[0] and got[1] == rest[1] > 0
        kept_only = got[1] == 0 < rest[1] and got[0] == rest[0] > 0
        rec(ctx, "g_the_mask_cuts_the_layer", cut_out or kept_only, halves=got, rest=rest)
        wrong = {**ends, "link_type": "Default"}
        env = await do(session, ctx, "action.disconnect", wrong)
        ok = env.get("errorCode") == "PRECONDITION_UNMET"
        rec(ctx, "g_a_link_of_another_type_is_refused", ok, **told(env))
        env = await do(session, ctx, "action.disconnect", ends)
        links = (await look(session, ctx, "ac"))["links"]
        kept = (ctx.ids["axis"], ctx.ids["surface"], "default") in links
        cut = (mask, ctx.ids["surface"], "gmask") not in links
        rec(ctx, "g_the_link_is_cut", env.get("ok") is True and cut and kept, **told(env))
        back = await do(session, ctx, "journal.revert", {"group": env["journal"]["group"]})
        links = (await look(session, ctx, "ac"))["links"]
        ok = back.get("ok") is True and (mask, ctx.ids["surface"], "gmask") in links
        rec(ctx, "g_the_revert_brings_the_link_back", ok, links=links, **told(back))
        await step(session, ctx, "action.disconnect", **ends)
        for parent, child, _kind in [x for x in links if x[1] == ctx.ids["holder"]]:
            both = {"parent": inner(ctx, "ac", parent), "child": inner(ctx, "ac", child)}
            await step(session, ctx, "action.disconnect", **both)
        still = halves(await image(session, ctx, "free"))
        rec(ctx, "g_a_mask_without_a_link_cuts_too", still == got, halves=still)
        await hide_and_show(session, ctx, mask, got)


async def hide_and_show(session: Any, ctx: Ctx, mask: str, cut: tuple[int, int]) -> None:
    """The write loads the setup of an Action that has a media layer: its wires have to stay."""
    target = inner(ctx, "ac", mask)
    wired = [await tx(ctx, "sockets", UID=ctx.ids["uid"], NODE=n) for n in ("ac", "plate", "wr")]
    for hidden in (True, False):
        env = await do(session, ctx, "action.set_hidden", {"target": target, "hidden": hidden})
        now = [await tx(ctx, "sockets", UID=ctx.ids["uid"], NODE=n) for n in ("ac", "plate", "wr")]
        got = await step(session, ctx, "node.read_channels", target=node(ctx, "ac"), limit=1)
        said = next(row["hidden"] for row in got["innerNodes"] if row["name"] == mask)
        ok = env.get("ok") is True and said is hidden and now == wired
        word = "hidden" if hidden else "shown"
        rec(ctx, f"g_the_mask_is_{word}_and_the_wires_stay", ok, wired=wired, now=now, **told(env))
        seen = halves(await image(session, ctx, word))
        wanted = halves(ctx.ids["rest"]) if hidden else cut
        rec(ctx, f"g_the_image_with_the_mask_{word}", seen == wanted, halves=seen, wanted=wanted)


async def stage_d(ctx: Ctx) -> None:
    mask, holder = ctx.ids["mask"], ctx.ids["holder"]
    async with server_session(ctx, "p7ae-d") as session:
        env = await do(session, ctx, "action.delete_node", {"target": inner(ctx, "ac", holder)})
        seen = await look(session, ctx, "ac")
        orphaned = (_result_of(env) or {}).get("orphaned") == [mask]
        gone = holder not in seen["types"] and mask in seen["types"]
        ok = env.get("ok") is True and orphaned and gone
        rec(ctx, "d_the_axis_goes_and_its_mask_stays", ok, seen=seen, **told(env))
        back = await do(session, ctx, "journal.revert", {"group": env["journal"]["group"]})
        links = (await look(session, ctx, "ac"))["links"]
        ok = back.get("ok") is True and (holder, mask, "default") in links
        rec(ctx, "d_the_revert_brings_it_back_with_its_link", ok, links=links, **told(back))
        env = await do(session, ctx, "action.delete_node", {"target": inner(ctx, "ac", "Default")})
        ok = env.get("errorCode") == "PRECONDITION_UNMET"
        rec(ctx, "d_the_camera_default_is_refused", ok, **told(env))
        await step(session, ctx, "action.delete_node", target=inner(ctx, "ac", mask))
        whole, rest = await image(session, ctx, "whole"), ctx.ids["rest"]
        off = max(farthest(a, b) for a, b in zip(rows_of(whole), rows_of(rest), strict=True))
        rec(ctx, "d_without_the_mask_the_image_is_whole", off <= 1, off=off)
        made = await step(session, ctx, "action.create_node", target=node(ctx, "ac"), type="GMask")
        ctx.ids["mask"] = made["created"]["name"]
        ctx.ids["holder"] = next(x["name"] for x in made["added"] if x["type"] == "Axis")


async def stage_f(ctx: Ctx) -> None:
    """`src` has no media layer: with an empty one, exporting an FBX ended Flame 2026."""
    path = str(ctx.ids["files"] / "scene.fbx")
    async with server_session(ctx, "p7ae-f") as session:
        for kind in ("Axis", "Camera"):
            await step(session, ctx, "action.create_node", target=node(ctx, "src"), type=kind)
        types = (await look(session, ctx, "src"))["types"]
        axis = next(name for name, kind in types.items() if kind == "Axis")
        keyed = {"position/x": {"keys": KEYS}}
        target = inner(ctx, "src", axis)
        await step(session, ctx, "node.write_channels", target=target, channels=keyed)
        answer = await tx(ctx, "export", UID=ctx.ids["uid"], NODE="src", PATH=path)
        rec(ctx, "f_flame_wrote_an_fbx", Path(path).is_file(), answer=answer)
        args = {"target": node(ctx, "dst"), "path": path}
        env = await do(session, ctx, "action.import_fbx", args)
        types = (await look(session, ctx, "dst"))["types"]
        ok = env.get("ok") is True and added(env, "Camera 3D") in types
        rec(ctx, "f_the_camera_comes_in", ok, types=types, **told(env))
        frames = await keyed_frames(session, ctx, types)
        ok = [round(f, 3) for f in frames] == [frame + 1 for frame, _value in KEYS]
        rec(ctx, "f_the_keys_come_in_one_frame_later", ok, frames=frames)
        back = await do(session, ctx, "journal.revert", {"group": env["journal"]["group"]})
        types = (await look(session, ctx, "dst"))["types"]
        ok = back.get("ok") is True and "Camera 3D" not in types.values()
        rec(ctx, "f_the_revert_removes_the_import", ok, types=types, **told(back))


async def keyed_frames(session: Any, ctx: Ctx, types: dict[str, str]) -> list[float]:
    """The key frames of position/x of the imported Axis that has keys there."""
    for name in (n for n, kind in types.items() if kind == "Axis"):
        args = {"target": inner(ctx, "dst", name), "names": ["position/x"], "keys": "values"}
        for row in (await step(session, ctx, "node.read_channels", **args))["channels"]:
            if row.get("keys"):
                return [frame for frame, _value in row["keys"]]
    return []


async def stage_n(ctx: Ctx) -> None:
    path = str(MEDIA_DIR / "p2" / "p2_len72.mov")
    await tx(ctx, "make", NAME=f"{PREFIX}_{ctx.ts}_B", PATH=path)
    scene = str(ctx.ids["files"] / "scene.fbx")
    mask, holder = ctx.ids["mask"], ctx.ids["holder"]
    async with server_session(ctx, "p7ae-n") as session:
        for op, extra in (("action.add_media", {}), ("action.import_fbx", {"path": scene})):
            before = len(journal_records(ctx))
            env = await do(session, ctx, op, {"target": node(ctx, "dst"), **extra})
            ok = env.get("errorCode") == "PRECONDITION_UNMET" and "current" in str(env["error"])
            same = len(journal_records(ctx)) == before
            rec(ctx, f"n_{op.split('.')[1]}_is_refused", ok and same, **told(env))
        ends = {"parent": inner(ctx, "ac", holder), "child": inner(ctx, "ac", mask)}
        env = await do(session, ctx, "action.disconnect", ends)
        rec(ctx, "n_a_link_is_cut", env.get("ok") is True, **told(env))
        env = await do(session, ctx, "action.delete_node", {"target": inner(ctx, "ac", holder)})
        seen = await look(session, ctx, "ac")
        ok = env.get("ok") is True and holder not in seen["types"]
        rec(ctx, "n_a_node_is_deleted", ok, seen=seen, **told(env))


async def stage_z(ctx: Ctx) -> None:
    used = ops_used(ctx.results)
    rec(ctx, "z_every_op_was_called", WANTED_OPS <= set(used), used=used)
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
            stages = {"m": stage_m, "g": stage_g, "d": stage_d, "f": stage_f, "n": stage_n}
            for name, stage in stages.items():
                await guarded(ctx, name, stage)
        await guarded(ctx, "z", stage_z)
    finally:
        flame_exit(ctx, "p7ae_exit")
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
    journal_dir = OUTPUT_DIR / f"journal_p7ae_e2e_{ts}"
    journal_dir.mkdir(parents=True, exist_ok=True)
    results: Results = {
        "ok": True,
        "steps": [],
        "servers": [],
        "observations": [],
        "journalDir": str(journal_dir),
        "_out_path": OUTPUT_DIR / f"p7_action_edit_e2e_{ts}.json",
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
