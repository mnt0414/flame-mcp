"""`action.write_shape`: set the points of a GMask, one shape or one for each key.

The run is `_saved_write`; what is written into the file and how it is judged is
`setup_shape_write`."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any, Final

from flame_mcp import mask_motion, setup_shape_write
from flame_mcp.ops._node_common import (
    CHECKPOINTED_NODE_NOTE,
    batch_of_action_node,
    rebind_action_node,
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
    to_python,
)
from flame_mcp.ops.node_writes import NODE_REQUIRES
from flame_mcp.registry import Registry
from flame_mcp.setup_shapes import has_points, read_mask
from flame_mcp.types import (
    CheckpointSpec,
    OperationParam,
    OperationSpec,
    PhaseSpec,
    Refusal,
)

SHAPE_WRITE_OP: Final[str] = "action.write_shape"

_SIZE_KEYS: Final[tuple[str, str]] = ("width", "height")
_MIN_SHAPES_TO_FIT: Final[int] = 3
"""Two shapes are a move from one to the other; from three on the keys may be a tracked motion."""
_STILL: Final[float] = 0.01
"""Pixels: shapes this close to the first are the same shape."""
_MAX_SIDE: Final[int] = 100_000
"""Pixels: far above any picture, and the aspect ratio still has digits."""
_TRACER_FILE: Final[str] = "mask"
"""The setup file of a GMask Tracer; an Action's is `.action`."""

_DESCRIPTION = (
    "Set the points of a GMask inside an Action or GMask Tracer node: one shape that does not "
    "change (points), or one for each key (shapes = [{frame, points}], straight interpolation in "
    "between). Give exactly one of the two; the shapes of "
    "action.read_shape can be passed as they are when its shapesOmitted is empty. Make the mask "
    "first with action.create_node. A "
    "point "
    "is {x, y, in, out}, the form action.read_shape returns. x and y are pixels from the centre "
    "of the frame, y up: the pixel (px, py) counted from the top left is x = px - width/2, y = "
    "height/2 - py, with the width and height of the picture given as frame_size. in and out "
    "are the tangents [angle, length]: degrees, 0 to the right and counter-clockwise, "
    "and the length of the Bezier handle in pixels; leave them out for a corner. The points "
    "are those before the parent Axis moves "
    "them, and the outline is closed from the last point to the first. The frame is the node's "
    "own at the time of the call (result.frameSize, also of action.read_shape). frame_size says "
    "which picture the points were measured on. A GMask Tracer needs it, and while none of its "
    "masks has points it gets that frame in the same write. In every other case a frame_size "
    "that is not the node's frame, or a Tracer without it, is refused and nothing is written "
    "(PRECONDITION_UNMET, result.frameSize). gradient makes the edge "
    "soft, on every frame: [{at, width}], as action.read_shape returns it. at is the number of a "
    "point, from 0, with a fraction for a place on the way to the next one (1.5: half way from "
    "point 1 to point 2); width is how many pixels the edge falls off, outwards, or inwards when "
    "negative. One gradient point gives the whole outline that width; between two the width "
    "changes smoothly. [] removes it, and without the argument the mask keeps the one it has. "
    "Every shape needs the same number of points, in the same order. Frames are the Batch "
    "group's own frame numbers. To move the whole mask, key its Axis with node.write_channels "
    "and keep one shape. When three or more keyed shapes are one shape in motion, they are "
    "written as asked, and result.fit and a note in `degraded` say that shape keys are not "
    "needed. "
    f"At least {setup_shape_write.MIN_POINTS} points a shape, at most "
    f"{setup_shape_write.MAX_WRITE_POINTS} points in all shapes of a call. "
    "A mask that already has points is refused (PRECONDITION_UNMET) unless overwrite=true, and "
    "then the number of points has to stay the same; the keyed shapes it has are replaced too, "
    "so `points` leaves it without keys. Also PRECONDITION_UNMET, with overwrite too: a mask "
    "that is locked, or whose points have offsets (a tracked shape), whose gradient is keyed, "
    "whose shape animation is turned off, whose shapes repeat outside their keys, or "
    "whose shapes are not interpolated in a straight line; a mask that already is as asked; an "
    "inner node that is not a GMask; a node that is not an Action or GMask Tracer. How it runs: "
    "the setup is saved, edited in the server, loaded, and saved again to read it back. If the "
    "node changed in Flame in between, nothing is written: CONFLICT (read again, then call "
    "again; there is nothing to revert). The group need not be current. result: node, stable, "
    "inner, file, frameSize, before and after {pointCount, shapeFrames, gradientPoints}, "
    "mismatched, "
    "normalized, otherDifferences, otherFilesChanged, connectionsLost, connectionsGained. "
    "FLAME_API_ERROR with result.mismatched {what: why}: the setup was loaded but does not read "
    "back as asked. otherDifferences and otherFilesChanged (what else the load changed) come "
    "with a `degraded` note and do not fail the call: the first load into a new node can turn "
    "its SceneLinear from yes to no while its colour space is Unknown. "
    + CHECKPOINTED_NODE_NOTE
    + "Undo: checkpoint -- journal.revert restores the group as saved before the write."
)


def _outline(args: Args) -> tuple[setup_shape_write.Outline | None, list[str]]:
    return setup_shape_write.read_outline(
        args.get("points"), args.get("shapes"), args.get("gradient")
    )


def size_problems(size: object) -> list[str]:
    if size is None:
        return []
    if (
        isinstance(size, Mapping)
        and set(size) == set(_SIZE_KEYS)
        and all(type(size[key]) is int and 0 < size[key] <= _MAX_SIDE for key in _SIZE_KEYS)
    ):
        return []
    return [
        "frame_size must be {width, height}, both whole numbers of pixels above 0 and at most "
        f"{_MAX_SIDE}"
    ]


def framed_for_points(text: str, width: float | None, height: float | None, args: Args) -> str:
    """The points are pixels of the node's frame (`width` x `height`): a Tracer whose masks are all
    empty gets the frame of the picture they were measured on, anything else that does not fit is
    refused. Also used by `action.create_mask`."""
    asked = args.get("frame_size")
    if asked is None and args[FILE_ARG] != _TRACER_FILE:
        return text
    found = {"width": width, "height": height}
    if width is None or height is None:
        raise Refused(
            "the frame size of the node cannot be read from its setup, so frame_size cannot be "
            "checked",
            frameSize=found,
        )
    if asked is None:
        raise Refused(
            "give frame_size, the width and height of the picture these points were measured on: "
            f"the frame of this GMask Tracer is {width} x {height} now (result.frameSize) and "
            "the points are stored as pixels of that frame",
            frameSize=found,
        )
    if (asked["width"], asked["height"]) == (width, height):
        return text
    if args[FILE_ARG] == _TRACER_FILE and not has_points(text):
        return setup_shape_write.with_frame(text, asked["width"], asked["height"])
    raise Refused(
        f"frame_size is {asked['width']} x {asked['height']} but the frame of the node is "
        f"{width} x {height} (result.frameSize): the points would not land where they were "
        "measured. The frame is only changed for a GMask Tracer without points in any mask. "
        "Convert the points to pixels of the node's frame and give that size as frame_size",
        frameSize=found,
    )


def _precheck(args: Mapping[str, Any], policy: Any) -> Refusal | None:
    _found, problems = _outline(args)
    problems = [*problems, *size_problems(args.get("frame_size"))]
    if not problems:
        return None
    return Refusal(
        "INVALID_ARGS",
        "nothing was sent to Flame: " + "; ".join(problems),
        result={"ran": False, "problems": problems},
    )


def _edit(text: str, args: Args) -> Edited:
    outline, _problems = _outline(args)
    assert outline is not None  # _precheck
    name = str(args["target"]["name"])
    mask = read_mask(text, name)
    framed = framed_for_points(text, mask.frame_width, mask.frame_height, args)
    edited = setup_shape_write.edit(framed, name, outline, bool(args.get("overwrite", False)))
    return Edited(edited, setup_shape_write.summary(mask))


def _fit_note(outline: setup_shape_write.Outline) -> tuple[dict[str, Any], tuple[str, ...]]:
    """What to say of keyed shapes that one shape and a motion would have given."""
    keyed = [(frame, points) for frame, points in outline.shapes if frame is not None]
    if len(keyed) < _MIN_SHAPES_TO_FIT:
        return {}, ()
    try:
        fit = mask_motion.fit(keyed)
    except mask_motion.DegenerateShape:
        return {}, ()
    no_size = any(motion.scale <= 0 for motion in fit.motion)
    if fit.max_error > mask_motion.DEFAULT_MAX_ERROR or no_size:
        return {}, ()
    first = mask_motion.sample(keyed[0][1])
    if all(
        math.dist(a, b) <= _STILL
        for _frame, points in keyed[1:]
        for a, b in zip(first, mask_motion.sample(points), strict=True)
    ):
        note = (
            f"the {len(keyed)} keyed shapes are the same: no shape keys are needed, one shape "
            "written with points does the same"
        )
    else:
        note = (
            f"the {len(keyed)} keyed shapes are one shape that moves, turns or changes size, to "
            f"within {mask_motion.DEFAULT_MAX_ERROR} px at their frames (result.fit): shape keys "
            "are not needed. action.create_mask writes one shape and keys its Axis, so the shape "
            "can be corrected in one place"
        )
    return {"fit": fit.report()}, (note,)


def _judge(edited: Edited, after: str, args: Args) -> Judgement:
    name = str(args["target"]["name"])
    verdict = setup_shape_write.judge(edited.text, after, name)
    mask = read_mask(after, name)
    mismatched = dict(verdict.mismatched)
    why = setup_shape_write.frame_differs(read_mask(edited.text, name), mask)
    if why is not None:
        mismatched["frame"] = why
    result = {
        "frameSize": {"width": mask.frame_width, "height": mask.frame_height},
        "before": edited.state,
        "after": setup_shape_write.summary(mask),
        "normalized": verdict.normalized,
    }
    notes: tuple[str, ...] = ()
    if not mismatched:
        outline, _problems = _outline(args)
        assert outline is not None  # _precheck
        fit, notes = _fit_note(outline)
        result.update(fit)
    return Judgement(result, mismatched, verdict.others, notes)


_WRITE: Final[SavedWrite] = SavedWrite(
    op_name=SHAPE_WRITE_OP,
    edit=_edit,
    judge=_judge,
    outside=lambda text, args: setup_shape_write.outside_shape(text, str(args["target"]["name"])),
)


def _params() -> tuple[OperationParam, ...]:
    return (
        OperationParam(
            name="target",
            type="selector",
            description="An 'action_node' selector that names the GMask.",
            required=True,
        ),
        OperationParam(
            name="points",
            type="array",
            item_type="object",
            description=(
                "One shape for every frame: [{x, y, in: [angle, length], out: [angle, length]}]."
            ),
        ),
        OperationParam(
            name="shapes",
            type="array",
            item_type="object",
            description="A keyed shape: [{frame, points}], points as in `points`.",
        ),
        OperationParam(
            name="gradient",
            type="array",
            item_type="object",
            description="The soft edge: [{at, width}]. Default: the one the mask has.",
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
            name="overwrite",
            type="boolean",
            default=False,
            description="Replace the points of a mask that already has as many.",
        ),
    )


def register(registry: Registry) -> None:
    registry.register(
        OperationSpec(
            name=SHAPE_WRITE_OP,
            brief_paths=("node", "inner"),
            category="action",
            description=_DESCRIPTION,
            effect="reversible",
            undo="checkpoint",
            params=_params(),
            accepts=("action_node",),
            to_python=to_python,
            phases=(PhaseSpec(PHASE_SAVE),),
            precheck=_precheck,
            checkpoint=CheckpointSpec(
                group_selector=lambda a: batch_of_action_node(a["target"]),
                rebind=rebind_params(rebind_action_node, "target"),
                check=_WRITE.check,
                run=_WRITE.run,
            ),
            requires=(*REQUIRES, *NODE_REQUIRES),
        )
    )
