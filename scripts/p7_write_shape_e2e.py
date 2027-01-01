#!/usr/bin/env python3
"""Real-Flame end-to-end: `action.write_shape` on a GMask Tracer and an Action (run with the `.venv`
Python; `scripts/run_e2e.sh p7_write_shape` starts Flame; `--dry-run` connects to nothing).

Checks: `action.write_shape` draws a circle of Bezier curves into a new GMask and then a rectangle,
and the rendered matte covers the pixels the numbers say, on every frame. A gradient point makes the
edge soft, stays when the points are replaced, and goes with an empty gradient. The matte turns
round and back with `action.set_inverted`. Two keyed shapes move the matte in a straight line
between their frames. A mask that has points is refused without `overwrite`, and a change of the
number of points is refused with it. `journal.revert` puts the shape before back, and a `plan.run`
that writes a mask and the keys of its Axis is one checkpoint; the matte goes up with position/y and
on after the last key in a straight line. The connections of the node stay, and the GMask of an
Action is written the same way.

The matte is measured from the rendered files, not from what the op says. Everything is named
`P7WS_<ts>_...` and is deleted at the end by that prefix; then flame.exit().

Stages: s (one shape), k (keyed shapes), r (refusals, revert, plan, the Action), z.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Final, NamedTuple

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

PREFIX: Final[str] = "P7WS"
WRITE: Final[str] = "action.write_shape"
INVERT: Final[str] = "action.set_inverted"
WIDTH: Final[int] = 1920
HEIGHT: Final[int] = 1080
LAST_FRAME: Final[int] = 48
KEY_FRAMES: Final[tuple[int, int]] = (1, 41)
STEP: Final[int] = 10
"""Pixels a frame between the two keyed shapes."""
WANTED_OPS: Final[frozenset[str]] = frozenset(
    {WRITE, INVERT, "action.read_shape", "plan.run", "journal.revert"}
)


class Box(NamedTuple):
    left: int
    top: int
    right: int
    bottom: int
    pixels: int


def rectangle(left: float, bottom: float, right: float, top: float) -> list[dict[str, Any]]:
    corners = ((left, bottom), (left, top), (right, top), (right, bottom))
    return [{"x": x, "y": y} for x, y in corners]


def corners(points: list[dict[str, Any]]) -> list[tuple[float, float]]:
    return [(p["x"], p["y"]) for p in points]


RECT: Final[list[dict[str, Any]]] = rectangle(-300, -100, -100, 200)
"""Off centre and not square, so that a flip of an axis shows."""
MOVED: Final[list[dict[str, Any]]] = rectangle(100, -100, 300, 200)
KEYED_CORNERS: Final[list[Any]] = [
    [frame, corners(points)] for frame, points in zip(KEY_FRAMES, (RECT, MOVED), strict=True)
]
RECT_BOX: Final[Box] = Box(660, 340, 859, 639, 60000)
INVERTED_BOX: Final[Box] = Box(0, 0, WIDTH - 1, HEIGHT - 1, WIDTH * HEIGHT - 60000)
UP: Final[int] = 60
RAISED_BOX: Final[Box] = RECT_BOX._replace(top=RECT_BOX.top - UP, bottom=RECT_BOX.bottom - UP)
SOFT_WIDTH: Final[int] = 40
SOFT_BOX: Final[Box] = Box(640, 320, 879, 659, 81257)
"""The rectangle with a soft edge of 40 pixels, where the matte is brighter than half."""
HANDLE: Final[float] = 200 * 0.5522847
CIRCLE: Final[list[dict[str, Any]]] = [
    {"x": 100, "y": 250, "in": [180, HANDLE], "out": [0, HANDLE]},
    {"x": 300, "y": 50, "in": [90, HANDLE], "out": [270, HANDLE]},
    {"x": 100, "y": -150, "in": [0, HANDLE], "out": [180, HANDLE]},
    {"x": -100, "y": 50, "in": [270, HANDLE], "out": [90, HANDLE]},
]
"""Radius 200 around (100, 50)."""
CIRCLE_BOX: Final[Box] = Box(860, 290, 1259, 689, 125664)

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
    "sockets": FIND + "\n_result = _v(_n.sockets)",
    "cleanup": CLEANUP_CODE,
    "left": LEFT_CODE,
}


def batch(ctx: Ctx) -> dict[str, Any]:
    return {"kind": "batch", "uid": ctx.ids["uid"]}


def node(ctx: Ctx, name: str) -> dict[str, Any]:
    return {"kind": "node", "batch": batch(ctx), "name": name}


def inner(ctx: Ctx, name: str, kind: str = "GMask") -> dict[str, Any]:
    return {"kind": "action_node", "node": node(ctx, name), "name": ctx.ids[f"{name}{kind}"]}


async def tx(ctx: Ctx, template: str, **values: Any) -> Any:
    return await tx_val(ctx, fill(TEMPLATES[template], **values), f"p7ws_{template}", 180.0)


async def sockets(ctx: Ctx, name: str) -> Any:
    return await tx(ctx, "sockets", UID=ctx.ids["uid"], NODE=name)


def told(env: dict[str, Any]) -> dict[str, Any]:
    keys = ("ok", "error", "errorCode", "degraded", "result")
    return {f"env_{key}": env.get(key) for key in keys}


async def frame_of(session: Any, ctx: Ctx, name: str) -> dict[str, Any]:
    """The `frame_size` argument with the node's own frame; none when it could not be read."""
    args = {"target": inner(ctx, name)}
    read = _result_of(await do(session, ctx, "action.read_shape", args)) or {}
    size = read.get("frameSize")
    return {} if size is None else {"frame_size": size}


async def write(session: Any, ctx: Ctx, name: str, **args: Any) -> dict[str, Any]:
    sent = {"target": inner(ctx, name), **await frame_of(session, ctx, name), **args}
    started = time.monotonic()
    env = await do(session, ctx, WRITE, sent)
    print(f"{WRITE} {sorted(args)}: ok={env.get('ok')} {time.monotonic() - started:.2f} s")
    return dict(env)


def matte_box(path: Path) -> Box | None:
    """The bounding box (y down, the last pixel included) of what is brighter than half."""
    command = ["ffmpeg", "-v", "error", "-i", str(path), "-frames:v", "1"]
    command += ["-f", "rawvideo", "-pix_fmt", "gray", "-"]
    raw = subprocess.run(command, check=True, capture_output=True, timeout=60).stdout
    if len(raw) != WIDTH * HEIGHT:
        raise RuntimeError(f"{path.name}: {len(raw)} bytes, not {WIDTH}x{HEIGHT}")
    lit = raw.translate(bytes(int(v > 127) for v in range(256)))
    rows = [lit[y * WIDTH : (y + 1) * WIDTH] for y in range(HEIGHT)]
    on = [y for y, row in enumerate(rows) if 1 in row]
    if not on:
        return None
    left = min(rows[y].find(1) for y in on)
    right = max(rows[y].rfind(1) for y in on)
    return Box(left, on[0], right, on[-1], lit.count(1))


async def matte(session: Any, ctx: Ctx, step: str) -> dict[int, Box | None]:
    """Render the Tracer's matte into a directory of its own: {frame: box}."""
    directory = ctx.ids["files"] / step
    directory.mkdir(parents=True)
    values = {"media_path": str(directory) + "/"}
    for op, args in (
        ("node.set_attributes", {"target": node(ctx, "wr"), "values": values}),
        ("render.batch", {"target": batch(ctx)}),
    ):
        env = await do(session, ctx, op, args)
        if env.get("ok") is not True:
            raise RuntimeError(f"{step}: {op}: {env.get('error')}")
    images = sorted(directory.rglob("*.exr"))
    return {int(re.findall(r"\d+", p.stem)[-1]): matte_box(p) for p in images}


def shifted(box: Box, by: float) -> Box:
    return box._replace(left=round(box.left + by), right=round(box.right + by))


def fits(got: Box | None, wanted: Box) -> bool:
    if got is None or abs(got.pixels - wanted.pixels) > wanted.pixels * 0.01:
        return False
    return all(abs(a - b) <= 1 for a, b in zip(got[:4], wanted[:4], strict=True))


def every_frame(boxes: dict[int, Box | None], wanted: Any) -> dict[int, Any]:
    """The frames that are missing or not where they should be."""
    return {
        frame: boxes.get(frame)
        for frame in range(1, LAST_FRAME + 1)
        if not fits(boxes.get(frame), wanted(frame))
    }


async def prepare(ctx: Ctx) -> None:
    ctx.ids["files"] = OUTPUT_DIR / f"files_p7ws_{ctx.ts}"
    path = str(MEDIA_DIR / "p2" / "p2_len72.mov")
    ctx.ids.update(await tx(ctx, "make", NAME=f"{PREFIX}_{ctx.ts}_B", PATH=path))
    answers = []
    async with server_session(ctx, "p7ws-prepare") as session:

        async def step(op: str, args: dict[str, Any]) -> dict[str, Any]:
            env = await do(session, ctx, op, args)
            answers.append([op, env.get("ok"), env.get("error")])
            return dict(_result_of(env) or {})

        for name, kind in (("tr", "GMask Tracer"), ("ac", "Action")):
            await step("node.create", {"target": batch(ctx), "type": kind, "name": name})
            wire = {"source": node(ctx, ctx.ids["clip"]), "target": node(ctx, name)}
            await step("node.connect", wire)
            await step("action.create_node", {"target": node(ctx, name), "type": "GMask"})
            listed = await step("action.list_nodes", {"target": node(ctx, name)})
            for wanted in ("Axis", "GMask"):
                named = [n["name"] for n in listed.get("nodes") or [] if n["type"] == wanted]
                ctx.ids[f"{name}{wanted}"] = named[-1]
        await step("node.create", {"target": batch(ctx), "type": "Write File", "name": "wr"})
        # by its name: on Flame 2026 the first output of a GMask Tracer is the Comp
        outputs = (await sockets(ctx, "tr"))["output"]
        socket = next(name for name in outputs if "matte" in name.lower())
        wire = {"source": node(ctx, "tr"), "source_socket": socket, "target": node(ctx, "wr")}
        await step("node.connect", wire)
        values = {"range_start": 1, "range_end": LAST_FRAME}
        await step("node.set_attributes", {"target": node(ctx, "wr"), "values": values})
    ctx.ids["ready"] = all(ok for _op, ok, _error in answers)
    rec(ctx, "prepare_the_nodes_are_there_and_wired", ctx.ids["ready"], answers=answers)


async def invert(session: Any, ctx: Ctx) -> None:
    """The matte of the rectangle turned round, and back."""
    target = inner(ctx, "tr")
    for inverted, box in ((True, INVERTED_BOX), (False, RECT_BOX)):
        env = await do(session, ctx, INVERT, {"target": target, "inverted": inverted})
        read = _result_of(await do(session, ctx, "action.read_shape", {"target": target})) or {}
        wrong = every_frame(
            await matte(session, ctx, f"inverted_{inverted}"), lambda _f, box=box: box
        )
        ok = env.get("ok") is True and read.get("inverted") is inverted and not wrong
        rec(ctx, f"s_inverted_is_{inverted}", ok, wrong=wrong, **told(env))


async def stage_s(ctx: Ctx) -> None:
    wired = await sockets(ctx, "tr")
    async with server_session(ctx, "p7ws-s") as session:
        args = {"target": inner(ctx, "tr")}
        new = _result_of(await do(session, ctx, "action.read_shape", args)) or {}
        said = [new.get(k) for k in ("points", "inverted", "hasOffsets", "otherSettings")]
        rec(ctx, "s_a_new_mask_has_no_other_settings", said == [[], False, False, {}], read=new)
        # the curves first: the DegreeAngles of a new mask is `no`, so this shows the unit is right
        env = await write(session, ctx, "tr", points=CIRCLE)
        rec(ctx, "s_a_new_mask_takes_the_curves", env.get("ok") is True, **told(env))
        wrong = every_frame(await matte(session, ctx, "circle"), lambda _f: CIRCLE_BOX)
        rec(ctx, "s_the_matte_is_the_circle_on_every_frame", not wrong, wrong=wrong)
        same = await sockets(ctx, "tr") == wired
        rec(ctx, "s_the_connections_stay", same, wired=wired)
        env = await write(session, ctx, "tr", points=RECT, overwrite=True)
        rec(ctx, "s_the_corners_replace_them", env.get("ok") is True, **told(env))
        wrong = every_frame(await matte(session, ctx, "rect"), lambda _f: RECT_BOX)
        rec(ctx, "s_the_matte_is_the_rectangle_on_every_frame", not wrong, wrong=wrong)
        await invert(session, ctx)
        soft = [{"at": 0.5, "width": SOFT_WIDTH}]
        env = await write(session, ctx, "tr", points=RECT, gradient=soft, overwrite=True)
        got = (_result_of(await do(session, ctx, "action.read_shape", args)) or {}).get("gradient")
        rec(ctx, "s_the_gradient_is_written", env.get("ok") is True and got == soft, **told(env))
        wrong = every_frame(await matte(session, ctx, "soft"), lambda _f: SOFT_BOX)
        rec(ctx, "s_the_edge_falls_off_outwards", not wrong, wrong=wrong)


async def keyed_corners(session: Any, ctx: Ctx) -> list[Any]:
    """[frame, corners] of every keyed shape of the Tracer's mask."""
    args = {"target": inner(ctx, "tr"), "keyed_shapes": True}
    read = _result_of(await do(session, ctx, "action.read_shape", args)) or {}
    return [[s["frame"], corners(s["points"])] for s in read.get("shapes") or []]


async def stage_k(ctx: Ctx) -> None:
    first, last = KEY_FRAMES
    shapes = [{"frame": first, "points": RECT}, {"frame": last, "points": MOVED}]
    async with server_session(ctx, "p7ws-k") as session:
        env = await write(session, ctx, "tr", shapes=shapes, overwrite=True)
        after = (_result_of(env) or {}).get("after") or {}
        ok = env.get("ok") is True and after.get("shapeFrames") == list(KEY_FRAMES)
        rec(ctx, "k_two_keyed_shapes_are_written", ok, **told(env))
        boxes = await matte(session, ctx, "keyed")
        wrong = every_frame(boxes, lambda f: shifted(SOFT_BOX, STEP * (min(f, last) - first)))
        rec(ctx, "k_the_soft_matte_moves_in_a_straight_line", not wrong, wrong=wrong)
        got = await keyed_corners(session, ctx)
        rec(ctx, "k_read_shape_returns_what_was_written", got == KEYED_CORNERS, got=got)


async def judge_refusals(session: Any, ctx: Ctx) -> None:
    before = len(journal_records(ctx))
    for label, args, code, said in (
        ("has_points", {"points": CIRCLE}, "PRECONDITION_UNMET", "overwrite=true"),
        ("count", {"points": RECT[:3], "overwrite": True}, "PRECONDITION_UNMET", "3 were given"),
        ("one_point", {"points": RECT[:1]}, "INVALID_ARGS", "at least 2"),
    ):
        env = await write(session, ctx, "tr", **args)
        same = len(journal_records(ctx)) == before
        ok = env.get("errorCode") == code and said in str(env.get("error")) and same
        rec(ctx, f"r_refused_{label}", ok, **told(env))


async def stage_r(ctx: Ctx) -> None:
    async with server_session(ctx, "p7ws-r") as session:
        await judge_refusals(session, ctx)
        env = await write(session, ctx, "tr", points=CIRCLE, overwrite=True)
        out = await do(session, ctx, "journal.revert", {"group": env["journal"]["group"]})
        got = await keyed_corners(session, ctx)
        ok = env.get("ok") is True and out.get("ok") is True and got == KEYED_CORNERS
        rec(ctx, "r_the_revert_puts_the_keyed_shapes_back", ok, got=got, **told(out))

        count = sum(r["type"] == "checkpoint" for r in journal_records(ctx))
        half = LAST_FRAME // 2
        keys = [[1, 0], [half, STEP * (half - 1)]]  # and on in the same line after the last one
        channels = {
            "position/x": {"keys": keys, "extrapolation": "linear"},
            "position/y": {"value": UP},
        }
        move = {"target": inner(ctx, "tr", "Axis"), "channels": channels}
        steps = [
            {
                "op": WRITE,
                "args": {
                    "target": inner(ctx, "tr"),
                    "points": RECT,
                    "gradient": [],
                    "overwrite": True,
                    **await frame_of(session, ctx, "tr"),
                },
            },
            {"op": "node.write_channels", "args": move},
        ]
        env = await do(session, ctx, "plan.run", {"steps": steps})
        one = sum(r["type"] == "checkpoint" for r in journal_records(ctx)) == count + 1
        rec(ctx, "r_a_plan_of_both_is_one_checkpoint", env.get("ok") is True and one, **told(env))
        boxes = await matte(session, ctx, "axis")
        wrong = every_frame(boxes, lambda f: shifted(RAISED_BOX, STEP * (f - 1)))
        rec(ctx, "r_the_mask_moves_with_its_axis", not wrong, wrong=wrong)

        wired = await sockets(ctx, "ac")
        env = await write(session, ctx, "ac", points=CIRCLE)
        read = _result_of(await do(session, ctx, "action.read_shape", {"target": inner(ctx, "ac")}))
        got = (read or {}).get("points") or []
        same = await sockets(ctx, "ac") == wired and corners(got) == corners(CIRCLE)
        ok = env.get("ok") is True and (_result_of(env) or {}).get("file") == "action" and same
        rec(ctx, "r_the_mask_of_an_action_takes_the_points", ok, got=got, **told(env))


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
            for name, stage in (("s", stage_s), ("k", stage_k), ("r", stage_r)):
                await guarded(ctx, name, stage)
        await guarded(ctx, "z", stage_z)
    finally:
        flame_exit(ctx, "p7ws_exit")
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
    journal_dir = OUTPUT_DIR / f"journal_p7ws_e2e_{ts}"
    journal_dir.mkdir(parents=True, exist_ok=True)
    results: Results = {
        "ok": True,
        "steps": [],
        "servers": [],
        "observations": [],
        "journalDir": str(journal_dir),
        "_out_path": OUTPUT_DIR / f"p7_write_shape_e2e_{ts}.json",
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
