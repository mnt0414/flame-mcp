"""`action.write_shape`: set the points of a GMask, one shape or one for each key.

The run is `_saved_write`; what is written into the file and how it is judged is
`setup_shape_write`."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from flame_mcp import setup_shape_write
from flame_mcp.ops._node_common import (
    CHECKPOINTED_NODE_NOTE,
    batch_of_action_node,
    rebind_action_node,
    rebind_params,
)
from flame_mcp.ops._saved_write import (
    PHASE_SAVE,
    REQUIRES,
    Args,
    Edited,
    Judgement,
    SavedWrite,
    to_python,
)
from flame_mcp.ops.node_writes import NODE_REQUIRES
from flame_mcp.registry import Registry
from flame_mcp.setup_shapes import read_mask
from flame_mcp.types import (
    CheckpointSpec,
    OperationParam,
    OperationSpec,
    PhaseSpec,
    Refusal,
)

SHAPE_WRITE_OP: Final[str] = "action.write_shape"

_DESCRIPTION = (
    "Set the points of a GMask inside an Action or GMask Tracer node: one shape that does not "
    "change (points), or one for each key (shapes = [{frame, points}], straight interpolation in "
    "between). Give exactly one of the two; the shapes of "
    "action.read_shape can be passed as they are when its shapesOmitted is empty. Make the mask "
    "first with action.create_node. A "
    "point "
    "is {x, y, in, out}, the form action.read_shape returns. x and y are pixels from the centre "
    "of the frame, y up: the pixel (px, py) counted from the top left is x = px - width/2, y = "
    "height/2 - py (result.frameSize of action.read_shape). in and out are the tangents [angle, "
    "length]: degrees, 0 to the right and counter-clockwise, and the length of the Bezier handle "
    "in pixels; leave them out for a corner. The points are those before the parent Axis moves "
    "them, and the outline is closed from the last point to the first. gradient makes the edge "
    "soft, on every frame: [{at, width}], as action.read_shape returns it. at is the number of a "
    "point, from 0, with a fraction for a place on the way to the next one (1.5: half way from "
    "point 1 to point 2); width is how many pixels the edge falls off, outwards, or inwards when "
    "negative. One gradient point gives the whole outline that width; between two the width "
    "changes smoothly. [] removes it, and without the argument the mask keeps the one it has. "
    "Every shape needs the same number of points, in the same order. Frames are the Batch "
    "group's own frame numbers. To move the whole mask, key its Axis with node.write_channels "
    "and keep one shape. "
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
    "inner, file, before and after {pointCount, shapeFrames, gradientPoints}, mismatched, "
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


def _precheck(args: Mapping[str, Any], policy: Any) -> Refusal | None:
    _found, problems = _outline(args)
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
    edited = setup_shape_write.edit(text, name, outline, bool(args.get("overwrite", False)))
    return Edited(edited, setup_shape_write.summary(read_mask(text, name)))


def _judge(edited: Edited, after: str, args: Args) -> Judgement:
    name = str(args["target"]["name"])
    verdict = setup_shape_write.judge(edited.text, after, name)
    result = {
        "before": edited.state,
        "after": setup_shape_write.summary(read_mask(after, name)),
        "normalized": verdict.normalized,
    }
    return Judgement(result, verdict.mismatched, verdict.others)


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
