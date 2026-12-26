#!/usr/bin/env python3
"""Real-Flame end-to-end: `node.write_channels` on the channels a Batch node saves itself (run with
the `.venv` Python; `scripts/run_e2e.sh p7_node_channels` starts Flame; `--dry-run` connects to
nothing).

Checks: on a Colour Correct, `node.write_channels` writes a gain and an independent save of the
setup holds it; the rendered image is darker by it; the first of two keys gives that image
again; `journal.revert` takes the keys back; the default put back gives the first image; the wires
stay. A folder of channels, a curve with fixed end points, a scale of a value Flame left out
and an Action given by a 'node' selector are refused without a journal record, and so are a name
that repeats and a number outside a known range. Then one value is
written to a node of each of the types that save such channels.

By place: on a Pixel Spread one of two channels named `Amount`, a switch and a menu entry; on a
Matchbox a value and a switch, twice, with the name and the wires of the node kept and the revert
of the second; on an OFX a value and a menu entry (left out when the plugin is not installed); on a
Colour Correct the points of a curve, which show in the image, and the straight line back; on a
Matte Blend and a Colour Blend the refusal; on a Render a setting in each of its three files,
after a call without `file` was refused; menu entries by title, and a heading that is refused.

The image is measured from the rendered files. Everything is named `P7NC_<ts>_...` and is deleted
at the end by that prefix; then flame.exit().

Stages: c (the Colour Correct), r (what is refused), t (the other types), p (by place), z.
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
from p2_4_common import (  # noqa: E402
    flame_exit,
    journal_records,
    observe,
    ops_used,
    print_observations,
)
from p3_1a_read_e2e import PRELUDE, fill, tx_val  # noqa: E402
from p3_2a_e2e_common import OUTPUT_DIR, Results  # noqa: E402
from p7_action_edit_e2e import farthest, image, step  # noqa: E402
from p7_write_shape_e2e import FIND, batch, node, told  # noqa: E402
from p7_write_shape_e2e import TEMPLATES as SHAPE_TEMPLATES  # noqa: E402

from flame_mcp import setup_places  # noqa: E402

PREFIX: Final[str] = "P7NC"
WRITE: Final[str] = "node.write_channels"
GAIN: Final[str] = "master/gain"
KEYS: Final[list[list[float]]] = [[1, 50], [2, 100]]
TYPES: Final[tuple[str, ...]] = (
    "Blur",
    "Matte Edge",
    "Comp",
    "2D Transform",
    "Pixel Spread",
    "Colour Warper",
    "Difference Matte",
    "Mux",
)
ALL_SHARED: Final[str] = "Colour Warper"
"""Each of its channel names occurs more than once."""
SHADER: Final[str] = "A2Beauty"
SHADER_SIZE: Final[str] = (
    "State/ShaderParameters/Parameter[1]/Data/Channel:{node}/A2Beauty/FilterAmount"
)
SHADER_INVERT: Final[str] = "State/ShaderParameters/Parameter[4]/value"
PLUGIN: Final[str] = "RSMB"
PLUGIN_BLUR: Final[str] = "Parameter:valMBAmount/Data/Channel:Blur_Amt"
PLUGIN_MENU: Final[str] = "Parameter:menuDisplay/value"
SPREAD_AMOUNT: Final[str] = "State/Parallax/ParallaxAmount/Channel:Amount"
SPREAD_OTHER: Final[str] = "State/Stretch/StretchAmount/Channel:Amount"
LAYERS: Final[str] = "State/ColourCorrection/CorrectionLayers/Channel:"
OFFSET: Final[str] = "master/offset"
SUPPRESS: Final[str] = "State/ColourCorrection/RedSuppress"
RED_CURVE: Final[str] = "State/ColourCorrection/CorrectionCurves/RedCurve/Channel:red"
CURVE: Final[list[list[float]]] = [[0, 0], [0.3, 0.7], [1, 1]]
STRAIGHT: Final[list[list[float]]] = [[0, 0], [1, 1]]
WANTED_OPS: Final[frozenset[str]] = frozenset({WRITE, "node.read_channels", "journal.revert"})
TEMPLATES: Final[dict[str, str]] = {
    **{name: SHAPE_TEMPLATES[name] for name in ("make", "sockets", "cleanup", "left")},
    "save": FIND + "\n_result = _n.save_node_setup(@PATH@)",
    "shader": "\n".join(
        [
            "_ver = flame.get_version()",
            "_p = '/opt/Autodesk/presets/' + _ver + '/matchbox/shaders/' + @SHADER@ + '.mx'",
            *FIND.splitlines()[:2],
            "_n = _b.create_node('Matchbox', _p)",
            "_n.name = @NODE@",
            "_result = _v(_n.name)",
        ]
    ),
    "plugin": "\n".join(
        [
            *FIND.splitlines()[:2],
            "_n = _b.create_node('OpenFX')",
            "_ok = _n.change_plugin(@PLUGIN@)",
            "_n.name = @NODE@",
            "_result = [_ok, _v(_n.name)]",
        ]
    ),
}


async def tx(ctx: Ctx, template: str, **values: Any) -> Any:
    return await tx_val(ctx, fill(TEMPLATES[template], **values), f"p7nc_{template}", 180.0)


async def write(
    session: Any, ctx: Ctx, name: str, channels: dict[str, Any], **more: str
) -> dict[str, Any]:
    args = {"target": node(ctx, name), "channels": channels, **more}
    return dict(await do(session, ctx, WRITE, args))


async def numbers(ctx: Ctx, name: str, channel: str) -> list[float]:
    """The `Value`s of a channel, from a save of its own."""
    directory = await save_of(ctx, name)
    [file] = directory.glob("s.*_node")
    found = re.findall(
        rf'<Channel Name="{re.escape(channel)}">(.*?)</Channel>', file.read_text("utf-8"), re.S
    )
    return [float(v) for v in re.findall(r"<Value>([^<]*)</Value>", "".join(found))]


async def save_of(ctx: Ctx, name: str) -> Path:
    """A directory with a save of its own of the node, `s.<extension>`."""
    ctx.ids["saves"] = ctx.ids.get("saves", 0) + 1
    directory = Path(ctx.ids["files"]) / f"{ctx.ids['saves']:03d}_{name}"
    directory.mkdir(parents=True)
    await tx(ctx, "save", UID=ctx.ids["uid"], NODE=name, PATH=str(directory / "s"))
    return directory


async def saved(ctx: Ctx, name: str) -> dict[str, str]:
    """The text of every element of the node's setup by place, from a save of its own."""
    directory = await save_of(ctx, name)
    out: dict[str, str] = {}
    for file in (*directory.glob("s.*_node"), *directory.glob("s.params.xml")):
        out.update({p: e.text for p, e in setup_places.places(file.read_bytes()).items()})
    return out


def mean(raw: bytes) -> float:
    return sum(raw) / len(raw)


async def prepare(ctx: Ctx) -> None:
    ctx.ids["files"] = OUTPUT_DIR / f"files_p7nc_{ctx.ts}"
    path = str(MEDIA_DIR / "p2" / "p2_len72.mov")
    ctx.ids.update(await tx(ctx, "make", NAME=f"{PREFIX}_{ctx.ts}_A", PATH=path))
    async with server_session(ctx, "p7nc-prepare") as session:
        for name, kind in (("cc", "Colour Correct"), ("wr", "Write File"), ("ac", "Action")):
            await step(session, ctx, "node.create", target=batch(ctx), type=kind, name=name)
        for one, two in ((ctx.ids["clip"], "cc"), ("cc", "wr")):
            wire = {"source": node(ctx, one), "target": node(ctx, two)}
            await step(session, ctx, "node.connect", **wire)
        values = {"range_start": 1, "range_end": 2}
        await step(session, ctx, "node.set_attributes", target=node(ctx, "wr"), values=values)
    ctx.ids["ready"] = True
    rec(ctx, "prepare_the_nodes_are_there", True)


async def stage_c(ctx: Ctx) -> None:
    wired = await tx(ctx, "sockets", UID=ctx.ids["uid"], NODE="cc")
    async with server_session(ctx, "p7nc-c") as session:
        rest = await image(session, ctx, "rest")
        env = await write(session, ctx, "cc", {GAIN: {"value": 50}})
        got, dark = await numbers(ctx, "cc", GAIN), await image(session, ctx, "dark")
        ok = env.get("ok") is True and got == [50]
        rec(ctx, "c_an_independent_save_holds_the_gain", ok, got=got, **told(env))
        ratio = mean(dark) / mean(rest)
        rec(ctx, "c_the_image_is_darker", 0.3 < ratio < 0.8, ratio=ratio)
        now = await tx(ctx, "sockets", UID=ctx.ids["uid"], NODE="cc")
        rec(ctx, "c_the_wires_stay", now == wired, wired=wired, now=now)

        keyed = {GAIN: {"keys": KEYS}}
        env = await write(session, ctx, "cc", keyed)
        got = await numbers(ctx, "cc", GAIN)
        ok = env.get("ok") is True and got[1:] == [50, 100] and env.get("degraded") == []
        rec(ctx, "c_the_keys_are_written", ok, got=got, **told(env))
        back = await do(session, ctx, "journal.revert", {"group": env["journal"]["group"]})
        got = await numbers(ctx, "cc", GAIN)
        rec(ctx, "c_the_revert_removes_the_keys", got == [50], got=got, **told(back))
        env = await write(session, ctx, "cc", keyed)
        got = await numbers(ctx, "cc", GAIN)
        first = await image(session, ctx, "keyed")
        ok = env.get("ok") is True and got[1:] == [50, 100] and farthest(first, dark) <= 1
        rec(ctx, "c_frame_1_has_the_first_key", ok, got=got, **told(env))

        env = await write(session, ctx, "cc", {GAIN: {"value": 100}})
        whole = await image(session, ctx, "whole")
        off = farthest(whole, rest)
        ok = env.get("ok") is True and off <= 1
        rec(ctx, "c_the_default_gives_the_first_image", ok, off=off, **told(env))


async def stage_r(ctx: Ctx) -> None:
    async with server_session(ctx, "p7nc-r") as session:
        before = len(journal_records(ctx))
        for label, name, channels in (
            ("folder", "cc", {"master": {"value": 1}}),
            ("curve", "cc", {"luminance": {"value": 1}}),
            ("left_out", "cc", {"master/hue_shift": {"scale": 2}}),
            ("action", "ac", {"position/x": {"value": 1}}),
            ("out_of_range", "cc", {"master/gamma": {"value": 11}}),
            ("value_of_a_curve", "cc", {"red": {"keys": [[1, 1]]}}),
        ):
            env = await write(session, ctx, name, channels)
            same = len(journal_records(ctx)) == before
            ok = env.get("errorCode") == "PRECONDITION_UNMET" and same
            rec(ctx, f"r_{label}_is_refused", ok, **told(env))


async def try_type(session: Any, ctx: Ctx, kind: str) -> None:
    name = "n_" + kind.lower().replace(" ", "_")
    await step(session, ctx, "node.create", target=batch(ctx), type=kind, name=name)
    read = await step(session, ctx, "node.read_channels", target=node(ctx, name), limit=500)
    rows = read["channels"]
    names = [row["name"] for row in rows]
    plain = [
        row
        for row in rows
        if row["keyCount"] == 0 and names.count(row["name"]) == 1 and row["name"] != name
    ]
    if not plain:
        ok = kind == ALL_SHARED and len(names) > 1
        rec(ctx, f"t_{name}_has_no_channel_of_its_own", ok, names=names)
        return
    row = max(plain, key=lambda r: abs(r["value"] or 0))
    asked = row["value"] / 2 if row["value"] else 2
    env = await write(session, ctx, name, {row["name"]: {"value": asked}})
    result = _result_of(env) or {}
    ok = env.get("ok") is True and "leftOut" not in result and result["otherDifferences"] == []
    rec(ctx, f"t_{name}_takes_a_value", ok, channel=row, asked=asked, **told(env))


async def stage_t(ctx: Ctx) -> None:
    async with server_session(ctx, "p7nc-t") as session:
        for kind in TYPES:
            try:
                await try_type(session, ctx, kind)
            except RuntimeError as exc:
                rec(ctx, f"t_{kind}", False, error=str(exc))


async def by_place(
    session: Any, ctx: Ctx, name: str, asked: dict[str, Any], expected: dict[str, float | str]
) -> None:
    """Write, and look at the places in an independent save."""
    label = f"p_{name}_{ctx.ids.get('saves', 0)}"
    env = await write(session, ctx, name, asked)
    now = await saved(ctx, name)
    got = {place: now.get(place) for place in expected}
    same = all(
        got[place] == want
        if isinstance(want, str)
        else got[place] is not None and abs(float(got[place] or 0) - want) < 1e-5
        for place, want in expected.items()
    )
    result = _result_of(env) or {}
    clean = (result.get("mismatched"), result.get("otherFilesChanged")) == ({}, [])
    clean = clean and result.get("otherDifferenceCount") == 0 and "renamed" not in result
    clean = clean and env.get("degraded") == []
    rec(ctx, f"{label}_is_written", env.get("ok") is True and same and clean, got=got, **told(env))


async def place_spread(session: Any, ctx: Ctx) -> None:
    await step(session, ctx, "node.create", target=batch(ctx), type="Pixel Spread", name="ps")
    env = await write(session, ctx, "ps", {"Amount": {"value": 3}})
    places = (_result_of(env) or {}).get("places", [])
    ok = env.get("errorCode") == "PRECONDITION_UNMET" and {SPREAD_AMOUNT, SPREAD_OTHER} <= set(
        places
    )
    rec(ctx, "p_a_name_that_repeats_is_refused", ok, **told(env))
    rest = await saved(ctx, "ps")
    rec(ctx, "p_the_other_one_is_there", SPREAD_OTHER in rest)
    other = rest.get(f"{SPREAD_OTHER}/Value")
    asked = {
        SPREAD_AMOUNT: {"value": 7},
        "State/InvMatte": {"value": True},
        "State/Mode": {"value": 2},
    }
    expected = {f"{SPREAD_AMOUNT}/Value": 7, "State/InvMatte": "True", "State/Mode": 2}
    await by_place(session, ctx, "ps", asked, expected)
    now = (await saved(ctx, "ps")).get(f"{SPREAD_OTHER}/Value")
    rec(
        ctx,
        "p_the_other_one_of_the_name_stays",
        now == other,
        before=other,
        now=now,
    )


async def place_shader(session: Any, ctx: Ctx) -> None:
    made = await tx(ctx, "shader", UID=ctx.ids["uid"], NODE="mx", SHADER=SHADER)
    rec(ctx, "p_the_matchbox_is_made", made == "mx", made=made)
    wire = {"source": node(ctx, ctx.ids["clip"]), "target": node(ctx, "mx")}
    await step(session, ctx, "node.connect", **wire)
    wired = await tx(ctx, "sockets", UID=ctx.ids["uid"], NODE="mx")
    asked = {SHADER_SIZE: {"value": 0.5}, SHADER_INVERT: {"value": True}}
    await by_place(session, ctx, "mx", asked, {f"{SHADER_SIZE}/Value": 0.5, SHADER_INVERT: 1})
    env = await write(session, ctx, "mx", {SHADER_SIZE: {"value": 0.25}})
    now = (await saved(ctx, "mx")).get(f"{SHADER_SIZE}/Value")
    rec(ctx, "p_a_second_write_finds_the_node", now == "0.25", got=now, **told(env))
    links = await tx(ctx, "sockets", UID=ctx.ids["uid"], NODE="mx")
    rec(ctx, "p_the_wires_of_the_matchbox_stay", links == wired, wired=wired, now=links)
    back = await do(session, ctx, "journal.revert", {"group": env["journal"]["group"]})
    now = (await saved(ctx, "mx")).get(f"{SHADER_SIZE}/Value")
    rec(ctx, "p_the_revert_gives_the_first_write", now == "0.5", got=now, **told(back))


async def place_plugin(session: Any, ctx: Ctx) -> None:
    taken, name = await tx(ctx, "plugin", UID=ctx.ids["uid"], NODE="ofx", PLUGIN=PLUGIN)
    if taken is not True:
        observe(ctx, "p_the_ofx_is_not_installed", plugin=PLUGIN, answered=taken)
        return
    rec(ctx, "p_the_ofx_is_made", name == "ofx", made=name)
    asked = {PLUGIN_BLUR: {"value": 0.25}, PLUGIN_MENU: {"value": 1}}
    await by_place(session, ctx, "ofx", asked, {f"{PLUGIN_BLUR}/Value": 0.25, PLUGIN_MENU: 1})


async def place_grade(session: Any, ctx: Ctx) -> None:
    """A setting, which the second file of the node repeats, and a number Flame rounds."""
    asked: dict[str, Any] = {SUPPRESS: {"value": True}}
    await by_place(session, ctx, "cc", asked, {SUPPRESS: 1})
    await by_place(session, ctx, "cc", {SUPPRESS: {"value": False}}, {SUPPRESS: 0})
    env = await write(session, ctx, "cc", {OFFSET: {"value": 0.05}})
    got = (await saved(ctx, "cc")).get(f"{LAYERS}{OFFSET}/Value") or "nan"
    result = _result_of(env) or {}
    kept, rounded = abs(float(got) - 0.05) < 1e-6, abs(float(got) - 13 / 255) < 1e-6
    told_so = result.get("rounded", []) == ([OFFSET] if rounded else [])
    ok = env.get("ok") is True and (kept or rounded) and told_so
    rec(ctx, "p_an_offset_is_kept_or_said_to_be_rounded", ok, got=got, **told(env))
    await write(session, ctx, "cc", {OFFSET: {"value": 0}})


async def place_curve(session: Any, ctx: Ctx) -> None:
    rest = await image(session, ctx, "straight")
    env = await write(session, ctx, "cc", {"red": {"points": CURVE}})
    keys = {k: v for k, v in (await saved(ctx, "cc")).items() if k.startswith(f"{RED_CURVE}/KF")}
    got = [
        [float(keys[f"{RED_CURVE}/KFrames/Key[{i}]/{field}"]) for field in ("Frame", "Value")]
        for i in range(1, 1 + sum(k.endswith("/Frame") for k in keys))
    ]
    near = len(got) == len(CURVE) and all(
        abs(a - b) <= 1 / 255
        for one, two in zip(got, CURVE, strict=True)
        for a, b in zip(one, two, strict=True)
    )
    rec(
        ctx,
        "p_the_points_of_the_curve_are_saved",
        env.get("ok") is True and near,
        got=got,
        **told(env),
    )
    off = farthest(await image(session, ctx, "curved"), rest)
    rec(ctx, "p_the_curve_shows_in_the_image", off > 8, off=off)
    env = await write(session, ctx, "cc", {"red": {"points": STRAIGHT}})
    off = farthest(await image(session, ctx, "straight_again"), rest)
    rec(ctx, "p_the_straight_line_gives_the_image_back", off <= 1, off=off, **told(env))


async def place_blend(session: Any, ctx: Ctx) -> None:
    """Flame does not take the setup of these: a load gave the node one more layer."""
    for kind, name in (("Matte Blend", "mb"), ("Colour Blend", "cb")):
        await step(session, ctx, "node.create", target=batch(ctx), type=kind, name=name)
        before = (await save_of(ctx, name) / "s.blend_node").read_text("utf-8")
        env = await write(session, ctx, name, {"FrontCurve_L1": {"points": CURVE}})
        now = (await save_of(ctx, name) / "s.blend_node").read_text("utf-8")
        ok = env.get("errorCode") == "PRECONDITION_UNMET" and now == before
        rec(ctx, f"p_{name}_is_refused", ok, **told(env))


async def place_render(session: Any, ctx: Ctx) -> None:
    """The three files of a Render, each written through the first."""
    await step(session, ctx, "node.create", target=batch(ctx), type="Render", name="rd")
    env = await write(session, ctx, "rd", {"State/StepFrame": {"value": 2}})
    asks = env.get("errorCode") == "PRECONDITION_UNMET" and "`file`" in str(env.get("error"))
    rec(ctx, "p_a_render_asks_which_file", asks, **told(env))
    for file, asked in (
        ("output_node", {"State/StepFrame": 2}),
        ("lut_node", {"State/LogLinTargetPixelFormat": 137}),
        ("resize_node", {"State/ResizeType": 2}),
    ):
        channels = {place: {"value": value} for place, value in asked.items()}
        env = await write(session, ctx, "rd", channels, file=file)
        path = await save_of(ctx, "rd") / f"s.{file}"
        now = {p: e.text for p, e in setup_places.places(path.read_bytes()).items()}
        got = {p: now.get(p) for p in asked}
        kept = all(float(got[p] or "nan") == value for p, value in asked.items())
        if file == "resize_node" and not kept:  # Flame drops it on a Render without an input
            missed = (_result_of(env) or {}).get("mismatched") or {}
            honest = env.get("errorCode") == "FLAME_API_ERROR" and set(missed) == set(asked)
            rec(ctx, "p_a_resize_that_is_not_taken_is_told", honest, got=got, **told(env))
            continue
        rec(ctx, f"p_the_{file}_is_written", env.get("ok") is True and kept, got=got, **told(env))


async def place_menu(session: Any, ctx: Ctx) -> None:
    """Menu entries by title, on nodes whose panel can then be looked at."""
    for kind, name, asked, numbers in (
        ("Comp", "cm", {"State/BlendingMode": "Screen"}, {"State/BlendingMode": "42"}),
        ("STMap", "sm", {"State/Filter": "EWA"}, {"State/Filter": "4"}),
        ("Blur", "bl", {"State/BlurType": "Defocus"}, {"State/BlurType": "8"}),
    ):
        await step(session, ctx, "node.create", target=batch(ctx), type=kind, name=name)
        env = await write(session, ctx, name, {p: {"option": t} for p, t in asked.items()})
        now = await saved(ctx, name)
        got = {place: now.get(place) for place in asked}
        rec(ctx, f"p_{name}_takes_a_title", env.get("ok") is True and got == numbers, got=got)
        args = {"target": node(ctx, name), "settings": True, "names": list(asked)}
        rows = (_result_of(await do(session, ctx, "node.read_channels", args)) or {})["settings"]
        titles = {row["place"]: row.get("option") for row in rows}
        rec(ctx, f"p_{name}_reads_the_title", titles == asked, titles=titles)
    heading = "State/BlurBoxTop/Channel:BoxGaussian"
    env = await write(session, ctx, "bl", {heading: {"value": 2}})
    refused = env.get("errorCode") == "PRECONDITION_UNMET" and "heading" in str(env.get("error"))
    rec(ctx, "p_a_heading_is_refused", refused, **told(env))


async def stage_p(ctx: Ctx) -> None:
    async with server_session(ctx, "p7nc-p") as session:
        for part in (
            place_spread,
            place_shader,
            place_plugin,
            place_grade,
            place_curve,
            place_blend,
            place_render,
            place_menu,
        ):
            try:
                await part(session, ctx)
            except (RuntimeError, KeyError, TypeError) as exc:
                rec(ctx, f"p_{part.__name__}", False, error=repr(exc))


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
            stages = {"c": stage_c, "r": stage_r, "t": stage_t, "p": stage_p}
            for name, stage in stages.items():
                await guarded(ctx, name, stage)
        await guarded(ctx, "z", stage_z)
    finally:
        flame_exit(ctx, "p7nc_exit")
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
    journal_dir = OUTPUT_DIR / f"journal_p7nc_e2e_{ts}"
    journal_dir.mkdir(parents=True, exist_ok=True)
    results: Results = {
        "ok": True,
        "steps": [],
        "servers": [],
        "observations": [],
        "journalDir": str(journal_dir),
        "_out_path": OUTPUT_DIR / f"p7_node_channels_e2e_{ts}.json",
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
