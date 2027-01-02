#!/usr/bin/env python3
"""Real-Flame end-to-end: `action.create_mask` on GMask Tracers over a 1920x1080 and a 2400x1350
clip, and on an Action (run with the `.venv` Python; `scripts/run_e2e.sh p126_create_mask` starts
Flame; `--dry-run` connects to nothing).

Checks: the rendered matte of a mask made by `action.create_mask` covers the pixels the numbers say
on every frame, over a 1920x1080 clip and over a 2400x1350 clip whose GMask Tracer gets that frame
in the same write: one shape that stays, one moved by `motion`, one turned and resized around a
pivot, and keyed shapes turned into one shape and the keys of its Axis. The Axis is the only parent
of the GMask. Shapes that are not one shape in motion, a Tracer without `frame_size`, a name that is
taken and another frame for a Tracer with a mask are refused with nothing made. `journal.revert`
takes the mask and its Axis away, a `plan.run` of two masks is one checkpoint, a group that is not
current takes one, and so does an Action with a Surface, whose new Axis gets no parent.

The matte is measured from the rendered files, not from what the op says. Everything is named
`P126CM_<ts>_...` and is deleted at the end by that prefix; then flame.exit().

Stages: m (mattes, both sizes), r (refusals, revert, plan, the Action), z.
"""

from __future__ import annotations

import argparse
import math
import re
import subprocess
import sys
import time
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any, Final

import anyio

SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))
sys.path.insert(0, str(SCRIPTS_DIR.parent / "src"))

import e2e_guard  # noqa: E402
import p7_write_shape_e2e as p7ws  # noqa: E402
import p126_common as p126  # noqa: E402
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

from flame_mcp.ops import register_all  # noqa: E402
from flame_mcp.registry import Registry  # noqa: E402

PREFIX: Final[str] = "P126CM"
CREATE: Final[str] = "action.create_mask"
SIZES: Final[tuple[tuple[int, int], ...]] = ((1920, 1080), (2400, 1350))
LAST_FRAME: Final[int] = 11
BOX_TOLERANCE_PX: Final[int] = 2
AREA_TOLERANCE: Final[float] = 0.01
WANTED_OPS: Final[frozenset[str]] = frozenset(
    {CREATE, "action.list_nodes", "action.read_shape", "plan.run", "journal.revert"}
)
RECT: Final[list[dict[str, Any]]] = p7ws.RECT
CORNERS: Final[list[tuple[float, float]]] = p7ws.corners(RECT)
AREA: Final[int] = 200 * 300
PIVOT: Final[tuple[float, float]] = (-300, -100)
"""A corner of RECT: a turn around it lands elsewhere with the other sign."""
ANGLE: Final[float] = 30.0
SCALE: Final[float] = 1.5
MOVE: Final[tuple[int, int]] = (10, 6)
"""Pixels a frame to the right and up under `motion`."""
TRACKED_STEP: Final[int] = 20
"""Pixels a frame to the right of the keyed shapes."""

Point = tuple[float, float]


def moved(dx: float, dy: float) -> list[dict[str, Any]]:
    return [{"x": p["x"] + dx, "y": p["y"] + dy} for p in RECT]


def turned() -> list[Point]:
    cos = SCALE * math.cos(math.radians(ANGLE))
    sin = SCALE * math.sin(math.radians(ANGLE))
    px, py = PIVOT
    return [
        (px + (x - px) * cos - (y - py) * sin, py + (x - px) * sin + (y - py) * cos)
        for x, y in CORNERS
    ]


def box_of(
    size: tuple[int, int], corners: list[Point], area: float, dx: float = 0, dy: float = 0
) -> p7ws.Box:
    """Pixels from the top left, the last one included."""
    width, height = size
    xs = [width / 2 + x + dx for x, _ in corners]
    ys = [height / 2 - y - dy for _, y in corners]
    return p7ws.Box(
        round(min(xs)), round(min(ys)), round(max(xs)) - 1, round(max(ys)) - 1, round(area)
    )


Wanted = Callable[[tuple[int, int], int], p7ws.Box]
TRACKED: Final[list[dict[str, Any]]] = [
    {"frame": frame, "points": moved(TRACKED_STEP * (frame - 1), 0)} for frame in (1, 6, LAST_FRAME)
]
CASES: Final[dict[str, tuple[dict[str, Any], Wanted]]] = {
    "still": ({"points": RECT}, lambda size, _f: box_of(size, CORNERS, AREA)),
    "motion": (
        {
            "points": RECT,
            "motion": [
                {"frame": 1},
                {
                    "frame": LAST_FRAME,
                    "dx": MOVE[0] * (LAST_FRAME - 1),
                    "dy": MOVE[1] * (LAST_FRAME - 1),
                },
            ],
        },
        lambda size, f: box_of(size, CORNERS, AREA, MOVE[0] * (f - 1), MOVE[1] * (f - 1)),
    ),
    "turned": (
        {
            "points": RECT,
            "pivot": {"x": PIVOT[0], "y": PIVOT[1]},
            "motion": [{"frame": 1, "rotation": ANGLE, "scale": SCALE}],
        },
        lambda size, _f: box_of(size, turned(), AREA * SCALE**2),
    ),
    "tracked": (
        {"shapes": TRACKED},
        lambda size, f: box_of(size, CORNERS, AREA, TRACKED_STEP * (f - 1)),
    ),
}


def matte_box(path: Path, size: tuple[int, int]) -> p7ws.Box | None:
    """The bounding box (y down, the last pixel included) of what is brighter than half."""
    width, height = size
    command = ["ffmpeg", "-v", "error", "-i", str(path), "-frames:v", "1"]
    command += ["-f", "rawvideo", "-pix_fmt", "gray", "-"]
    raw = subprocess.run(command, check=True, capture_output=True, timeout=60).stdout
    if len(raw) != width * height:
        raise RuntimeError(f"{path.name}: {len(raw)} bytes, not {width}x{height}")
    lit = raw.translate(bytes(int(v > 127) for v in range(256)))
    rows = [lit[y * width : (y + 1) * width] for y in range(height)]
    on = [y for y, row in enumerate(rows) if 1 in row]
    if not on:
        return None
    left = min(rows[y].find(1) for y in on)
    right = max(rows[y].rfind(1) for y in on)
    return p7ws.Box(left, on[0], right, on[-1], lit.count(1))


def fits(got: p7ws.Box | None, wanted: p7ws.Box) -> bool:
    if got is None or abs(got.pixels - wanted.pixels) > wanted.pixels * AREA_TOLERANCE:
        return False
    return all(abs(a - b) <= BOX_TOLERANCE_PX for a, b in zip(got[:4], wanted[:4], strict=True))


def size_arg(size: tuple[int, int]) -> dict[str, int]:
    return {"width": size[0], "height": size[1]}


async def step(session: Any, ctx: Ctx, op: str, **args: Any) -> dict[str, Any]:
    env = await do(session, ctx, op, args)
    if env.get("ok") is not True:
        raise RuntimeError(f"{op}: {env.get('error')}")
    return dict(_result_of(env) or {})


async def tracer(session: Any, ctx: Ctx, name: str, clip: str) -> str:
    """A GMask Tracer on the clip and a Write File on its matte."""
    target = p7ws.batch(ctx)
    await step(session, ctx, "node.create", target=target, type="GMask Tracer", name=name)
    wire = {"source": p7ws.node(ctx, clip), "target": p7ws.node(ctx, name)}
    await step(session, ctx, "node.connect", **wire)
    writer = f"w_{name}"
    await step(session, ctx, "node.create", target=target, type="Write File", name=writer)
    outputs = (await p7ws.sockets(ctx, name))["output"]
    socket = next(s for s in outputs if "matte" in s.lower())
    wire = {"source": p7ws.node(ctx, name), "target": p7ws.node(ctx, writer)}
    await step(session, ctx, "node.connect", source_socket=socket, **wire)
    values = {"range_start": 1, "range_end": LAST_FRAME}
    target = p7ws.node(ctx, writer)
    await step(session, ctx, "node.set_attributes", target=target, values=values)
    return writer


async def matte(
    session: Any, ctx: Ctx, writer: str, size: tuple[int, int]
) -> dict[int, p7ws.Box | None]:
    directory = ctx.ids["files"] / writer
    directory.mkdir(parents=True)
    values = {"media_path": str(directory) + "/"}
    target = p7ws.node(ctx, writer)
    await step(session, ctx, "node.set_attributes", target=target, values=values)
    await step(session, ctx, "render.batch", target=p7ws.batch(ctx), nodes=[target])
    images = sorted(directory.rglob("*.exr"))
    return {int(re.findall(r"\d+", p.stem)[-1]): matte_box(p, size) for p in images}


async def prepare(ctx: Ctx) -> None:
    files = OUTPUT_DIR / f"files_p126cm_{ctx.ts}"
    (files / "media").mkdir(parents=True)
    ctx.ids["files"] = files
    paths = {
        str(width): p126.test_clip(files / "media", f"cm_{width}", (width, height))
        for width, height in SIZES
    }
    code = fill(p126.MAKE, NAME=f"{PREFIX}_{ctx.ts}_B", PATHS=paths)
    made = await tx_val(ctx, code, "p126cm_make", 180.0)
    ctx.ids.update(uid=made["uid"], clips=made["clips"], ready=True)


async def judge_case(session: Any, ctx: Ctx, case: str, size: tuple[int, int]) -> None:
    args, wanted = CASES[case]
    name = f"tr_{case}_{size[0]}"
    writer = await tracer(session, ctx, name, ctx.ids["clips"][str(size[0])])
    sent = {"target": p7ws.node(ctx, name), "frame_size": size_arg(size), "name": "m1", **args}
    env = await do(session, ctx, CREATE, sent)
    result = _result_of(env) or {}
    links = result.get("links") or []
    alone = [x["parent"] for x in links if x["child"] == "m1"] == [
        (result.get("created") or {}).get("axis")
    ]
    ok = env.get("ok") is True and alone and result.get("frameSize") == size_arg(size)
    rec(ctx, f"m_{case}_{size[0]}_is_made", ok, **p7ws.told(env))
    boxes = await matte(session, ctx, writer, size)
    wrong = {
        frame: (boxes.get(frame), wanted(size, frame))
        for frame in range(1, LAST_FRAME + 1)
        if not fits(boxes.get(frame), wanted(size, frame))
    }
    rec(ctx, f"m_{case}_{size[0]}_the_matte_is_where_the_numbers_say", not wrong, wrong=wrong)


async def stage_m(ctx: Ctx) -> None:
    async with server_session(ctx, "p126cm-m") as session:
        for size in SIZES:
            for case in CASES:
                await judge_case(session, ctx, case, size)


async def refusals(session: Any, ctx: Ctx) -> None:
    empty = f"tr_refused_{SIZES[1][0]}"
    await tracer(session, ctx, empty, ctx.ids["clips"][str(SIZES[1][0])])
    size = size_arg(SIZES[0])
    drawn = f"tr_still_{SIZES[0][0]}"
    bent = [{"frame": 1, "points": RECT}, {"frame": 5, "points": [{"x": 0, "y": 0}, *RECT[1:]]}]
    before = len(journal_records(ctx))
    for label, name, args, said in (
        ("bent_shapes", empty, {"shapes": bent, "frame_size": size}, "one shape in motion"),
        ("no_frame_size", empty, {"points": RECT}, "give frame_size"),
        ("name_taken", drawn, {"points": RECT, "frame_size": size, "name": "m1"}, "named"),
        ("other_frame", drawn, {"points": RECT, "frame_size": size_arg(SIZES[1])}, "frame of"),
    ):
        env = await do(session, ctx, CREATE, {"target": p7ws.node(ctx, name), **args})
        ok = env.get("errorCode") == "PRECONDITION_UNMET" and said in str(env.get("error"))
        same = len(journal_records(ctx)) == before
        rec(ctx, f"r_refused_{label}", ok and same, **p7ws.told(env))


async def inner_names(session: Any, ctx: Ctx, name: str) -> list[str]:
    listed = await step(session, ctx, "action.list_nodes", target=p7ws.node(ctx, name))
    return [row["name"] for row in listed["nodes"]]


async def revert_and_plan(session: Any, ctx: Ctx) -> None:
    name = f"tr_refused_{SIZES[1][0]}"
    target = p7ws.node(ctx, name)
    args = {"target": target, "points": RECT, "frame_size": size_arg(SIZES[1])}
    before = await inner_names(session, ctx, name)
    env = await do(session, ctx, CREATE, args)
    group = (env.get("journal") or {}).get("group")
    out = await do(session, ctx, "journal.revert", {"group": group})
    after = await inner_names(session, ctx, name)
    ok = env.get("ok") is True and out.get("ok") is True and after == before
    rec(ctx, "r_the_revert_takes_the_mask_and_its_axis_away", ok, after=after, **p7ws.told(out))
    count = sum(r["type"] == "checkpoint" for r in journal_records(ctx))
    steps = [{"op": CREATE, "args": {**args, "name": label}} for label in ("m1", "m2")]
    env = await do(session, ctx, "plan.run", {"steps": steps})
    one = sum(r["type"] == "checkpoint" for r in journal_records(ctx)) == count + 1
    both = {"m1", "m2"} <= set(await inner_names(session, ctx, name))
    ok = env.get("ok") is True and one and both
    rec(ctx, "r_a_plan_of_two_masks_is_one_checkpoint", ok, **p7ws.told(env))


async def on_an_action(session: Any, ctx: Ctx) -> None:
    clip = ctx.ids["clips"][str(SIZES[0][0])]
    await step(session, ctx, "node.create", target=p7ws.batch(ctx), type="Action", name="ac")
    wire = {"source": p7ws.node(ctx, clip), "target": p7ws.node(ctx, "ac")}
    await step(session, ctx, "node.connect", **wire)
    await step(session, ctx, "action.add_media", target=p7ws.node(ctx, "ac"), name="plate_ac")
    listed = await step(session, ctx, "action.list_nodes", target=p7ws.node(ctx, "ac"))
    surfaces = [row["name"] for row in listed["nodes"] if row["type"] == "Surface"]
    args = {"target": p7ws.node(ctx, "ac"), "points": RECT, "name": "m1"}
    env = await do(session, ctx, CREATE, args)
    result = _result_of(env) or {}
    mask = {"kind": "action_node", "node": p7ws.node(ctx, "ac"), "name": "m1"}
    read = _result_of(await do(session, ctx, "action.read_shape", {"target": mask})) or {}
    got = [(p["x"], p["y"]) for p in read.get("points") or []]
    around = [(x + 200, y - 50) for x, y in CORNERS]
    axis = (result.get("created") or {}).get("axis")
    links = result.get("links") or []
    free = bool(axis) and bool(links) and not [x for x in links if x["child"] == axis]
    cut = result.get("unlinked") or []
    free = free and all(x["child"] == axis for x in cut)
    ok = env.get("ok") is True and result.get("file") == "action" and got == around
    ok = ok and bool(surfaces) and free
    rec(ctx, "r_an_action_with_a_surface_takes_a_mask", ok, got=got, **p7ws.told(env))


async def not_current(session: Any, ctx: Ctx) -> None:
    code = fill(p126.MAKE, NAME=f"{PREFIX}_{ctx.ts}_C", PATHS={})
    await tx_val(ctx, code, "p126cm_other", 180.0)
    name = f"tr_motion_{SIZES[0][0]}"
    args = {"target": p7ws.node(ctx, name), "points": RECT, "frame_size": size_arg(SIZES[0])}
    env = await do(session, ctx, CREATE, args)
    rec(ctx, "r_a_group_that_is_not_current_takes_a_mask", env.get("ok") is True, **p7ws.told(env))


async def stage_r(ctx: Ctx) -> None:
    async with server_session(ctx, "p126cm-r") as session:
        await refusals(session, ctx)
        await revert_and_plan(session, ctx)
        await on_an_action(session, ctx)
        await not_current(session, ctx)


async def stage_z(ctx: Ctx) -> None:
    used = ops_used(ctx.results)
    rec(ctx, "z_every_op_was_called", WANTED_OPS <= set(used), used=used)
    left = [p.name for p in (Path(ctx.journal_dir) / "setups").glob("*")]
    rec(ctx, "z_no_work_directory_is_left", left == [], left=left)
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
            for name, stage in (("m", stage_m), ("r", stage_r)):
                await guarded(ctx, name, stage)
        await guarded(ctx, "z", stage_z)
    finally:
        flame_exit(ctx, "p126cm_exit")
        save_stage(ctx)
        save(ctx.results)


def dry_run() -> int:
    code = PRELUDE + "\n" + fill(p126.MAKE, NAME="x", PATHS={})
    compile(code, "<make>", "exec")
    registry = Registry()
    register_all(registry)
    op = registry.get(CREATE)
    assert op is not None and op.precheck is not None
    for case, (args, wanted) in CASES.items():
        refusal = op.precheck({"target": {}, "frame_size": size_arg(SIZES[0]), **args}, None)
        if refusal is not None:
            print(f"NG  {case}: {refusal.message}")
            return 1
        print(f"OK  {case}: {[wanted(size, LAST_FRAME) for size in SIZES]}")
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
    journal_dir = OUTPUT_DIR / f"journal_p126cm_e2e_{ts}"
    journal_dir.mkdir(parents=True, exist_ok=True)
    results: Results = {
        "ok": True,
        "steps": [],
        "servers": [],
        "observations": [],
        "journalDir": str(journal_dir),
        "_out_path": OUTPUT_DIR / f"p126_create_mask_e2e_{ts}.json",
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
