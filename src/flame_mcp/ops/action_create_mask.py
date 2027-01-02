"""`action.create_mask`: a new GMask in an Action or GMask Tracer node, one shape around a pivot,
with its motion keyed on the Axis that comes with it.

Three calls to Flame after the check: `action_mask_prelude` makes the mask and saves the setup, the
server writes the shape and the Axis into it and loads it (`_saved_write`), and the links are read
back. The split of keyed shapes into a shape and its motion is `mask_motion`."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from flame_mcp import mask_motion, selectors, setup_shape_write, setup_write
from flame_mcp.journaled_write import UNKNOWN_END_CODES
from flame_mcp.ops._common import build_source, raise_on_error_src
from flame_mcp.ops._node_common import (
    CHECKPOINTED_NODE_NOTE,
    batch_of_node,
    read_action,
    rebind_node,
    rebind_params,
)
from flame_mcp.ops._saved_write import (
    FILE_ARG,
    PHASE_SAVE,
    REQUIRES,
    Args,
    Edited,
    Judgement,
    Refused,
    SavedWrite,
    check_refusal,
    to_python,
    writable_file,
)
from flame_mcp.ops.action import INNER_REQUIRES
from flame_mcp.ops.action_write_shape import framed_for_points, size_problems
from flame_mcp.ops.node_writes import NODE_REQUIRES
from flame_mcp.registry import RegisteredOperation, Registry
from flame_mcp.saved_read import BASE_ARG, DIR_ARG, SAVED_BASE, failure, run_saved_read
from flame_mcp.setup_channels import SetupFormatError, number
from flame_mcp.setup_shapes import Point, read_mask
from flame_mcp.types import (
    PHASE_ARG,
    CheckpointSpec,
    OperationParam,
    OperationSpec,
    PhaseSpec,
    Refusal,
)

if TYPE_CHECKING:
    from flame_mcp.runtime import ServerContext
    from flame_mcp.types import ErrorCode

CREATE_MASK_OP: Final[str] = "action.create_mask"
AXIS_ROTATION_SIGN: Final[int] = 1
"""`rotation/z` of an Axis for one degree counter-clockwise on screen."""
MAX_MOTION_FRAMES: Final[int] = setup_write.MAX_WRITE_KEYS // 5
"""Each frame is a key on up to five channels of the Axis."""

PHASE_FRAME: Final[str] = "frame"
"""The save the check reads the frame of the node from."""
_AXIS_ARG: Final[str] = "_axis"
"""Reserved args key: the name of the new Axis, for the edit."""
_WORK_PREFIX: Final[str] = "cm"
_AXIS_NAME: Final[re.Pattern[str]] = re.compile(r"axis\d*")
"""The names Flame gives an Axis: the Axis that comes with the mask could have taken it first."""
_MOTION_FIELDS: Final[tuple[str, ...]] = ("frame", "dx", "dy", "rotation", "scale")
_NOTHING_WRITTEN: Final[frozenset[str]] = frozenset(
    {"POLICY_DENIED", "INVALID_ARGS", "SELECTOR_EMPTY", "SELECTOR_AMBIGUOUS", "SELECTOR_TYPE"}
)
"""Codes a first call ends with before anything is made."""
_HINT: Final[str] = (
    "journal.revert removes what was made. Or keep it and finish it: action.write_shape for the "
    "GMask (result.created.mask) and node.write_channels for its Axis (result.created.axis). Do "
    "not call action.create_mask again: it would add another mask."
)

_DESCRIPTION = (
    "Make a new GMask in an Action or GMask Tracer node with its shape and its movement: one "
    "shape around a pivot, and the position, turn and size on the Axis that comes with the mask, "
    "so that the shape can be corrected in one place. Give exactly one of points (one shape, "
    "moved by `motion` when given) and shapes ([{frame, points}], the shape of each tracked "
    "frame, with the same number of points; the first is kept and the motion that comes closest "
    "to each of the others is keyed). A point is {x, y, in, out}, as for action.write_shape. x "
    "and y are pixels from the centre of the frame, y up: the pixel (px, py) counted from the "
    "top left is x = px - width/2, y = height/2 - py, with the width and height of the picture "
    "given as frame_size. in and out are the tangents [angle, length]: degrees, 0 to the right "
    "and counter-clockwise, and the length of the Bezier handle in pixels; leave them out for a "
    "corner. motion is [{frame, dx, dy, rotation, scale}], how far the shape of points has "
    "moved at a frame: dx pixels to the right, dy pixels up (a move measured from the top left "
    "is dx = the change of px, dy = minus the change of py), rotation in degrees "
    "counter-clockwise on screen (minus an angle measured clockwise), scale as a factor above "
    "0; what is left out is 0, 0, 0 and 1. pivot {x, y} is the centre of the turn and the size, "
    "by default the mean of the points of the shape. A channel with one value on every frame is "
    "written as a constant; the others get keys with straight lines between them, held before "
    "the first and after the last. Frames are the Batch group's own frame numbers, at most "
    f"{MAX_MOTION_FRAMES} of them. With shapes, a shape that is further than max_error pixels "
    "(default 1.5) from the one shape in motion at its frame is refused "
    "(PRECONDITION_UNMET, result.fit.worst: [{frame, error}]); mirrored or bending shapes are "
    "such. result.fit.betweenKeys {maxDifference, frame} compares the frames between two keys "
    "with a straight line between the two shapes, and only adds a note in `degraded`. A shape "
    "that shrinks to one place is INVALID_ARGS. gradient and frame_size are as in "
    "action.write_shape: a GMask Tracer needs frame_size and gets that frame while none of its "
    "masks has points; in every other case a frame_size that is not the node's frame is "
    "PRECONDITION_UNMET (result.frameSize). name is the name of the GMask, one no inner node of "
    "the node has and not `axis` with or without a number; without "
    "it Flame names it. A link that Flame gives the new Axis under a node "
    "that was there is cut (result.unlinked). The group need not be current. How it runs: the "
    "mask is made and the setup saved, edited in the server, loaded, saved again to read it "
    "back, and the links are read: the Axis is the only parent of the GMask and has none. "
    "result: node, stable, file, frameSize, created {mask, axis}, unlinked, pivot, shape "
    "{pointCount, gradientPoints}, motion {keyCount, firstFrame, lastFrame}, fit (with "
    "shapes), links, mismatched, normalized, otherDifferences, otherFilesChanged. No new node "
    "is SILENT_NOOP. A failure after the mask was made is FLAME_API_ERROR with a message "
    "starting `partial:` and result.created; nothing is deleted on its own, and the call is not "
    "repeated: use journal.revert, or finish with action.write_shape and node.write_channels. "
    + CHECKPOINTED_NODE_NOTE
    + "Undo: checkpoint -- journal.revert restores the group as saved before the call."
)


@dataclass(frozen=True)
class _Plan:
    """What to write, worked out from the arguments without Flame."""

    outline: setup_shape_write.Outline
    """The one shape, with the pivot as its origin."""
    pivot: tuple[float, float]
    motion: tuple[mask_motion.Motion, ...]
    fit: mask_motion.Fit | None


def _is_place(raw: object) -> bool:
    return (
        isinstance(raw, Mapping)
        and set(raw) == {"x", "y"}
        and all(setup_write.is_number(value) for value in raw.values())
    )


def _repeated(frames: Sequence[float], what: str) -> list[str]:
    return [
        f"{what} has frame {two:g} twice"
        for one, two in pairwise(sorted(frames))
        if two - one < setup_write.MIN_FRAME_STEP
    ]


def _motion(raw: Any) -> tuple[tuple[mask_motion.Motion, ...], list[str]]:
    if raw is None:
        return (mask_motion.Motion(0),), []
    if not isinstance(raw, list | tuple) or not 1 <= len(raw) <= MAX_MOTION_FRAMES:
        return (), [f"motion must be a list of 1 to {MAX_MOTION_FRAMES} {{frame, ...}}"]
    found = []
    for index, item in enumerate(raw):
        if (
            not isinstance(item, Mapping)
            or "frame" not in item
            or set(item) - set(_MOTION_FIELDS)
            or not all(setup_write.is_number(value) for value in item.values())
        ):
            return (), [f"motion[{index}] must be {{frame, dx, dy, rotation, scale}}, numbers"]
        if item.get("scale", 1) <= 0:
            return (), [f"motion[{index}]: scale must be greater than 0"]
        found.append(mask_motion.Motion(**{key: float(value) for key, value in item.items()}))
    found.sort(key=lambda motion: motion.frame)
    return tuple(found), _repeated([m.frame for m in found], "motion")


def _shapes(raw: Any) -> tuple[list[tuple[float, tuple[Point, ...]]], list[str]]:
    """Only one of the shapes is written, so the points of all of them together have no limit."""
    if isinstance(raw, list | tuple) and len(raw) > MAX_MOTION_FRAMES:
        return [], [f"shapes must be a list of at most {MAX_MOTION_FRAMES} {{frame, points}}"]
    outline, problems = setup_shape_write.read_keyed(raw)
    if outline is None or problems:
        return [], problems
    return [(frame, points) for frame, points in outline.shapes if frame is not None], []


def _fitted(args: Args) -> tuple[_Plan | None, list[str]]:
    shapes, problems = _shapes(args["shapes"])
    if args.get("motion") is not None:
        problems.append("motion goes with points only: the shapes already hold the movement")
    if problems:
        return None, problems
    pivot = args.get("pivot")
    try:
        fit = mask_motion.fit(shapes, None if pivot is None else (pivot["x"], pivot["y"]))
    except mask_motion.DegenerateShape as exc:
        return None, [str(exc)]
    collapsed = [
        f"{frame:g}"
        for frame, points in shapes
        if mask_motion.is_one_place(mask_motion.sample(points))
    ]
    if collapsed:
        return None, [
            f"the shape at frame {', '.join(collapsed[: mask_motion.MAX_FRAMES_LISTED])} is all "
            "in one place, which no size above 0 gives"
        ]
    outline = setup_shape_write.Outline(((None, fit.base),))
    return _Plan(outline, fit.pivot, fit.motion, fit), []


def _moved(args: Args) -> tuple[_Plan | None, list[str]]:
    outline, problems = setup_shape_write.read_outline(args["points"], None)
    motion, wrong = _motion(args.get("motion"))
    problems = [*problems, *wrong]
    if outline is None or problems:
        return None, problems
    points = outline.points
    asked = args.get("pivot")
    if asked is None:
        x = sum(p[2] for p in points) / len(points)
        y = sum(p[3] for p in points) / len(points)
    else:
        x, y = asked["x"], asked["y"]
    base = tuple((p[0], p[1], p[2] - x, p[3] - y, p[4], p[5]) for p in points)
    return _Plan(setup_shape_write.Outline(((None, base),)), (x, y), motion, None), []


def _plan(args: Args) -> tuple[_Plan | None, list[str]]:
    """What to write, and what is wrong with the arguments."""
    problems = size_problems(args.get("frame_size"))
    if (args.get("points") is None) == (args.get("shapes") is None):
        problems.append("give exactly one of points and shapes")
    if args.get("pivot") is not None and not _is_place(args["pivot"]):
        problems.append("pivot must be {x, y}, two finite numbers")
    limit = args.get("max_error", mask_motion.DEFAULT_MAX_ERROR)
    if not setup_write.is_number(limit) or limit < 0:
        problems.append("max_error must be a number of pixels, 0 or more")
    if not str(args.get("name") or "").isascii():
        problems.append("name must be ASCII")
    if _AXIS_NAME.fullmatch(str(args.get("name") or "")):
        problems.append("name must not be 'axis' with or without a number: Flame names Axes so")
    if problems:
        return None, problems
    plan, problems = (_fitted if args.get("points") is None else _moved)(args)
    if plan is None or args.get("gradient") is None:
        return plan, problems
    # the gradient is read against the number of points of the shape
    checked, problems = setup_shape_write.read_outline(
        args.get("points") or args["shapes"][0]["points"], None, args["gradient"]
    )
    if checked is None:
        return None, problems
    outline = setup_shape_write.Outline(plan.outline.shapes, checked.gradient)
    return _Plan(outline, plan.pivot, plan.motion, plan.fit), []


def _max_error(args: Args) -> float:
    return float(args.get("max_error", mask_motion.DEFAULT_MAX_ERROR))


def _precheck(args: Mapping[str, Any], policy: Any) -> Refusal | None:
    plan, problems = _plan(args)
    if plan is None:
        return Refusal(
            "INVALID_ARGS",
            "nothing was sent to Flame: " + "; ".join(problems),
            result={"ran": False, "problems": problems},
        )
    fit, limit = plan.fit, _max_error(args)
    if fit is None:
        return None
    # a mirrored shape can come out with no size at all, which is never written
    no_size = [f"{m.frame:g}" for m in fit.motion if m.scale <= 0]
    if fit.max_error <= limit and not no_size:
        return None
    why = f" and no size above 0 gives the shape at frame {no_size[0]}" if no_size else ""
    return Refusal(
        "PRECONDITION_UNMET",
        f"nothing was run: the shapes are not one shape in motion to within {limit:g} px "
        f"(result.fit: up to {fit.max_error:.3f} px{why}). Raise max_error, or write the shapes "
        "as keys with action.write_shape",
        result={"ran": False, "fit": fit.report(limit)},
    )


def _channels(plan: _Plan) -> dict[str, setup_write.Change]:
    out: dict[str, setup_write.Change] = {}
    for name, pairs in mask_motion.axis_values(plan.motion, plan.pivot).items():
        if name == "rotation/z":
            pairs = tuple((frame, AXIS_ROTATION_SIGN * value) for frame, value in pairs)
        first = pairs[0][1]
        if all(setup_write.close(first, value) for _, value in pairs):
            out[name] = setup_write.Constant(first)
        else:
            out[name] = setup_write.Keys(pairs, extrapolation="constant")
    return out


def _edit(text: str, args: Args) -> Edited:
    plan, _problems = _plan(args)
    assert plan is not None  # _precheck
    name = str(args["target"]["name"])
    mask = read_mask(text, name)
    framed = framed_for_points(text, mask.frame_width, mask.frame_height, args)
    shaped = setup_shape_write.edit(framed, name, plan.outline)
    edited = setup_write.edit(shaped, args[_AXIS_ARG], _channels(plan))
    return Edited(edited, plan)


def _judge(edited: Edited, after: str, args: Args) -> Judgement:
    plan: _Plan = edited.state
    name, axis = str(args["target"]["name"]), str(args[_AXIS_ARG])
    verdict = setup_shape_write.judge(edited.text, after, name)
    channels = _channels(plan)
    moved = setup_write.judge(
        setup_write.by_place(edited.text), setup_write.by_place(after), axis, channels
    )
    mismatched = {**verdict.mismatched}
    mismatched.update({f"{axis}: {key}": why for key, why in moved.mismatched.items()})
    mask = read_mask(after, name)
    why = setup_shape_write.frame_differs(read_mask(edited.text, name), mask)
    if why is not None:
        mismatched["frame"] = why
    asked = {f"{axis}: {key}" for key in channels}
    keyed = any(isinstance(change, setup_write.Keys) for change in channels.values())
    motion: dict[str, Any] = {"keyCount": len(plan.motion) if keyed else 0}
    if keyed:
        motion.update(firstFrame=plan.motion[0].frame, lastFrame=plan.motion[-1].frame)
    result: dict[str, Any] = {
        "frameSize": {"width": mask.frame_width, "height": mask.frame_height},
        "pivot": {"x": plan.pivot[0], "y": plan.pivot[1]},
        "shape": {"pointCount": len(mask.current), "gradientPoints": len(mask.gradient)},
        "motion": motion,
        "normalized": [*verdict.normalized, *(f"{axis}: {key}" for key in moved.normalized)],
    }
    notes: tuple[str, ...] = ()
    if plan.fit is not None:
        result["fit"] = plan.fit.report(0)
        between, limit = plan.fit.between, _max_error(args)
        if between is not None and between.max_difference > limit:
            notes = (
                f"between two keys the mask and a straight line between the two shapes differ "
                f"by up to {between.max_difference:.3f} px (result.fit.betweenKeys), more than "
                f"{limit:g} px: give more shapes if the mask is off there",
            )
    others = [channel for channel in verdict.others if channel not in asked]
    return Judgement(result, mismatched, others, notes)


_WRITE: Final[SavedWrite] = SavedWrite(
    op_name=CREATE_MASK_OP,
    edit=_edit,
    judge=_judge,
    outside=lambda text, args: setup_shape_write.outside_shape(text, str(args["target"]["name"])),
)


def _to_python(args: Mapping[str, Any]) -> str:
    """The first call (`PHASE_SAVE`), the check's save (`PHASE_FRAME`), or the load."""
    phase = args.get(PHASE_ARG)
    if phase == PHASE_FRAME:
        return to_python({**args, PHASE_ARG: PHASE_SAVE})
    if phase != PHASE_SAVE:
        return to_python(args)
    where = f"{args.get(DIR_ARG)!r}, {args.get(BASE_ARG)!r}"
    return build_source(
        selectors.resolve_code(args["target"], "target"),
        f"_result = _cm_create(target__batch, target, {args.get('name')!r}, {where})",
        raise_on_error_src(),
        "_affected = 1",
    )


def _inner_target(node: Mapping[str, Any], name: str) -> dict[str, Any]:
    return {"kind": "action_node", "node": dict(node), "name": name}


def _header_number(text: str, key: str) -> float | None:
    found = re.search(rf"(?m)^{key} (\S+)$", text.partition("\nNode ")[0])
    return None if found is None else number(found[1])


def _check_frame(workdir: Path, args: Args) -> None:
    """Raises `Refused` or `SetupFormatError`: whether the saved node takes the mask."""
    file = writable_file(workdir, _inner_target(args["target"], ""), None)
    text = (workdir / f"{SAVED_BASE}.{file}").read_bytes().decode("utf-8")
    width, height = (_header_number(text, key) for key in ("FrameWidth", "FrameHeight"))
    framed_for_points(text, width, height, {**args, FILE_ARG: file})


def _check(rt: Any, args: Mapping[str, Any]) -> Refusal | None:
    refusal, listing = read_action(rt, args["target"], "the Action node")
    if refusal is not None:
        return refusal
    name = args.get("name")
    if name is not None and name in [row.get("name") for row in listing.get("nodes") or []]:
        return Refusal(
            "PRECONDITION_UNMET",
            f"nothing was run: an inner node already is named {name!r}",
            result={"ran": False},
        )
    op = rt.registry.get(CREATE_MASK_OP)
    assert op is not None

    def finish(env: dict[str, Any], workdir: Path, started: float) -> dict[str, Any]:
        try:
            _check_frame(workdir, args)
        except Refused as exc:
            files = "savedFiles" in exc.result
            code: ErrorCode = "SELECTOR_TYPE" if files else "PRECONDITION_UNMET"
            return failure(op, started, exc.result, str(exc), code)
        except (OSError, UnicodeDecodeError, SetupFormatError) as exc:
            message = f"the saved setup could not be read ({exc})"
            return failure(op, started, None, message, "PRECONDITION_UNMET")
        return env

    flame_args = {"target": args["target"], PHASE_ARG: PHASE_FRAME}
    return check_refusal(run_saved_read(rt, op, flame_args, _WORK_PREFIX, finish))


def _partial(
    op: RegisteredOperation, env: dict[str, Any], made: Mapping[str, Any], why: str
) -> dict[str, Any]:
    """The envelope of a failure after the mask was made. Never `ran: false`: the checkpoint has
    something to take back. A code after which the outcome is not known stays."""
    raw = env.get("result")
    result = {
        **(raw if isinstance(raw, dict) else {}),
        **made,
    }
    for key in ("ran", "error", "errorCode"):
        result.pop(key, None)
    if env.get("errorCode") in UNKNOWN_END_CODES:
        return {**env, "result": result}
    message = why if why.startswith("partial:") else f"partial: the mask was made, but {why}"
    out = failure(op, 0.0, result, message)
    out.update(durationMs=env.get("durationMs"), degraded=env.get("degraded", []), hint=_HINT)
    return out


def _links_problem(links: list[dict[str, str]], mask: str, axis: str) -> str | None:
    parents = [link["parent"] for link in links if link["child"] == mask]
    if parents != [axis]:
        return f"the parent of the GMask {mask!r} is not the Axis {axis!r} alone: {parents}"
    above = [link["parent"] for link in links if link["child"] == axis]
    return f"the new Axis {axis!r} has a parent: {above}" if above else None


def _judge_links(
    ctx: ServerContext, op: RegisteredOperation, args: Args, env: dict[str, Any]
) -> dict[str, Any]:
    made = env["result"]["created"]
    mask, axis = made["mask"], made["axis"]
    listed = ctx.do("action.list_nodes", {"target": dict(args["target"])})
    links = (listed.get("result") or {}).get("links") if listed.get("ok") is True else None
    if links is None:
        reason = f"{listed.get('errorCode')}: {listed.get('error')}"
        if listed.get("ok") is True:
            reason = str((listed.get("result") or {}).get("unreadable"))
        why = f"the links could not be read to check the parent of the mask ({reason})"
        return _partial(op, env, {}, why)
    env["result"]["links"] = [
        link for link in links if {link["parent"], link["child"]} & {mask, axis}
    ]
    why_not = _links_problem(links, mask, axis)
    return env if why_not is None else _partial(op, env, {}, why_not)


def _write_made(
    ctx: ServerContext,
    op: RegisteredOperation,
    args: Args,
    first: dict[str, Any],
    workdir: Path,
    started: float,
) -> dict[str, Any]:
    """The edit, load and read-back of the setup saved by the first call."""
    made = {key: first["result"][key] for key in ("node", "stable", "created", "unlinked")}
    inner = _inner_target(args["target"], made["created"]["mask"])
    load = {**args, "target": inner, _AXIS_ARG: made["created"]["axis"]}
    env = _WRITE.load_edited(ctx, op, load, workdir, started)
    if env.get("ok") is not True:
        return _partial(op, env, made, str(env.get("error")))
    env["result"] = {**made, **env["result"]}
    env["result"].pop("inner", None)
    return _judge_links(ctx, op, args, env)


def _run(ctx: ServerContext, op: RegisteredOperation, args: Args) -> dict[str, Any]:
    saved = False

    def finish(env: dict[str, Any], workdir: Path, started: float) -> dict[str, Any]:
        nonlocal saved
        saved = True
        return _write_made(ctx, op, args, env, workdir, started)

    flame_args = {"target": args["target"], "name": args.get("name"), PHASE_ARG: PHASE_SAVE}
    env = run_saved_read(ctx, op, flame_args, _WORK_PREFIX, finish)
    if saved:
        return env
    raw = env.get("result")
    if str(env.get("error")).startswith("partial:"):
        env["hint"] = _HINT
    elif env.get("errorCode") in _NOTHING_WRITTEN:
        env["result"] = {**(raw if isinstance(raw, dict) else {}), "ran": False}
    return env


def _params() -> tuple[OperationParam, ...]:
    return (
        OperationParam(
            name="target",
            type="selector",
            description="A 'node' selector for the Action or GMask Tracer node.",
            required=True,
        ),
        OperationParam(
            name="points",
            type="array",
            item_type="object",
            description="The shape: [{x, y, in: [angle, length], out: [angle, length]}].",
        ),
        OperationParam(
            name="shapes",
            type="array",
            item_type="object",
            description="The shape of each tracked frame: [{frame, points}], points as `points`.",
        ),
        OperationParam(
            name="motion",
            type="array",
            item_type="object",
            description="With points: [{frame, dx, dy, rotation, scale}]. Default: it stays.",
        ),
        OperationParam(
            name="max_error",
            type="number",
            default=mask_motion.DEFAULT_MAX_ERROR,
            description="With shapes: how far in pixels a shape may be from the one in motion.",
        ),
        OperationParam(
            name="pivot",
            type="object",
            description="{x, y}: the centre of the turn and the size. Default: the mean point.",
        ),
        OperationParam(
            name="gradient",
            type="array",
            item_type="object",
            description="The soft edge: [{at, width}], as in action.write_shape.",
        ),
        OperationParam(
            name="frame_size",
            type="object",
            description=(
                "{width, height}: the size in pixels of the picture the points were measured on. "
                "Required for a GMask Tracer; checked for an Action when given."
            ),
        ),
        OperationParam(
            name="name",
            type="string",
            description="The name of the GMask, one no inner node of the node has; not `axis<N>`.",
            non_empty=True,
            no_control=True,
        ),
    )


def register(registry: Registry) -> None:
    registry.register(
        OperationSpec(
            name=CREATE_MASK_OP,
            brief_paths=("created",),
            category="action",
            description=_DESCRIPTION,
            effect="create",
            undo="checkpoint",
            params=_params(),
            accepts=("node",),
            to_python=_to_python,
            phases=(PhaseSpec(PHASE_SAVE), PhaseSpec(PHASE_FRAME)),
            precheck=_precheck,
            checkpoint=CheckpointSpec(
                group_selector=lambda a: batch_of_node(a["target"]),
                rebind=rebind_params(rebind_node, "target"),
                check=_check,
                run=_run,
            ),
            requires=(
                "PyActionNode.create_node",
                "PyActionNode.disconnect_nodes",
                "PyCoNode.parents",
                *REQUIRES,
                *INNER_REQUIRES,
                *NODE_REQUIRES,
            ),
        )
    )
