"""`render` category: what a Batch group's Write File / Render nodes would write
(`render.plan`) and the render itself (`render.batch`); the render of a clip's Timeline FX
(`render.clip`) is in `render_clip.py`. Observed on Flame 2025.2.4: a render works
on a group that is not current, writes as many frames as a Write File's range says (default 1-100)
and occupies Flame while it runs (Foreground; the bridge may not answer meanwhile). By design
render.batch provides no undo. The server-side halves are in `render_plan.py` and
`render_run.py`, the Flame side in `render_prelude.py`."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from flame_mcp import selectors
from flame_mcp.effective_effect import deny_destructive_call
from flame_mcp.ops._common import batch_target_param, build_source, raise_on_error_src
from flame_mcp.registry import Registry
from flame_mcp.render_nodes import check_nodes_arg, wanted_names
from flame_mcp.render_plan import DEFAULT_MAX_FRAMES, run_plan
from flame_mcp.render_run import (
    DEFAULT_TIMEOUT_S,
    MAX_FRAMES_LIMIT,
    MAX_TIMEOUT_S,
    run_render,
)
from flame_mcp.types import Category, OperationParam, OperationSpec, PlanKind, PlanUse, Refusal

CATEGORY = Category(
    name="render",
    description=(
        "Rendering a Batch group, and writing a clip or sequence to files. Use render.plan to "
        "see what a Batch render would write, render.batch to render a Batch group (it need "
        "not be current), render.clip to render the Timeline FX of a clip or sequence, and "
        "render.export to write a clip or sequence to files with an export preset, and "
        "render.still to get one frame of a clip as a small PNG."
    ),
    default_thread="main",
    default_pacing="none",
    allowed_thread=frozenset({"main", "main-async"}),
    allowed_pacing=frozenset({"none"}),
)


def _plan_to_python(args: Mapping[str, Any]) -> str:
    return build_source(
        selectors.resolve_code(args["target"], "target"),
        f"_result = _render_plan(target, {wanted_names(args)!r})",
    )


def _batch_to_python(args: Mapping[str, Any]) -> str:
    only = args.get("_only")
    return build_source(
        selectors.resolve_code(args["target"], "target"),
        f"_result = _render_batch(target, {only!r})",
        "" if only is None else raise_on_error_src(),
    )


def _batch_precheck(args: Mapping[str, Any], policy: Any) -> Refusal | None:
    if args.get("allow_overwrite") is True:
        denial = deny_destructive_call("render.batch", "allow_overwrite=true", policy)
        if denial is not None:
            return denial
    timeout_s = args.get("timeout_s")
    if isinstance(timeout_s, (int, float)) and timeout_s > MAX_TIMEOUT_S:
        return Refusal(
            "INVALID_ARGS", f"timeout_s must be at most {MAX_TIMEOUT_S}, got {timeout_s}"
        )
    max_frames = args.get("max_frames")
    if isinstance(max_frames, (int, float)) and max_frames > MAX_FRAMES_LIMIT:
        return Refusal(
            "INVALID_ARGS", f"max_frames must be at most {MAX_FRAMES_LIMIT}, got {max_frames}"
        )
    return check_nodes_arg(args)


def _nodes_param(what: str) -> OperationParam:
    return OperationParam(
        name="nodes",
        type="array",
        item_type="selector",
        description=(
            f"Optional. 'node' selectors of the Write File / Render nodes {what}; `batch` is the "
            "target group, `pos` tells nodes of one name apart. Omit for every one that is not "
            "bypassed."
        ),
        required=False,
    )


PLAN_REQUIRES = (
    "PyBatch.nodes",
    "PyBatch.uid",
    "PyBatch.name",
    "PyBatch.reels",
    "PyBatch.shelf_reels",
    "PyReel.clips",
    "PyReel.name",
    "flame.projects",
    "PyProject.current_workspace",
    "PyWorkspace.desktop",
    "PyDesktop.reel_groups",
    "PyReelGroup.reels",
    "PyReelGroup.name",
    "PyNode.sockets",
    "PyNode.attributes",
    "PyWriteFileNode.get_resolved_media_path",
)


_PLAN_USE_RENDER_BATCH = PlanUse(
    PlanKind.KEEPS_OUTPUT,
    refusal=(
        "render.batch cannot be a plan step: a Foreground render occupies Flame for as long as "
        "it runs (no MCP call gets through meanwhile) and its output -- files on disk, a clip in "
        "the shelf reel -- cannot be undone, so it has no place in a group that journal.revert "
        "is meant to put back; call it on its own"
    ),
)


def register(registry: Registry) -> None:
    registry.register_category(CATEGORY)

    registry.register(
        OperationSpec(
            name="render.plan",
            category="render",
            description=(
                "Show what render.batch would write for a Batch group, changing nothing. "
                "result.nodes lists every Write File / Render node: bypass, wiredInputs, "
                "effective (not bypassed AND an input connected; skipReason otherwise), "
                "rangeStart / rangeEnd and plannedFrames -- the frame count is the Write File's "
                "range (default 1-100), not the group's duration. A Write File adds mediaPath, "
                "mediaPathPattern, fileType, resolvedMediaPath (get_resolved_media_path), "
                "outputDir, dirExists, defaultPath (/var/tmp and /tmp), plannedFiles, "
                "firstFile / lastFile and existingPlannedFiles (files a render would overwrite; "
                "render.batch refuses unless allow_overwrite=true). "
                "A Render node has no path attribute: its clip goes into the reel "
                "`destinationReel` names ({kind: shelf | desktop, group, reel, exists, "
                "clipCount}: a shelf reel of the Batch group, or a reel of the Desktop reel "
                "group its destination points at -- the reel named by a third element of the "
                "destination, else `Batch Renders`; groupMissing when that reel group does not "
                "exist) and cannot be checked on disk. Flame chooses the name of a Desktop reel, "
                "so destinationReel is a prediction: render.batch's result.newClips says where "
                "the clips really went. A destination of any other kind is not followed "
                "(result.destinationUnsupported; unread: true when the destination could not be "
                "read). result.reels = the clip "
                "count of each schematic / shelf reel and of each Desktop reel an effective "
                "Render node writes to, result.summary.wouldRefuse = what "
                "render.batch would refuse with its defaults, result.summary.busyNote = that a "
                "render.batch of these frames occupies Flame while it runs. "
                "With `nodes`, only the nodes it names are effective: result.selection.render "
                "lists them and result.selection.bypass the ones render.batch would bypass while "
                "it runs."
            ),
            effect="read",
            params=(batch_target_param(), _nodes_param("to plan a render of")),
            accepts=("batch",),
            to_python=_plan_to_python,
            precheck=lambda args, _policy: check_nodes_arg(args),
            wrap=run_plan,
            requires=PLAN_REQUIRES,
        )
    )

    registry.register(
        OperationSpec(
            name="render.batch",
            plan_use=_PLAN_USE_RENDER_BATCH,
            category="render",
            description=(
                "Render a Batch group in the Foreground (PyBatch.render, works on a group that "
                "is not current). While it runs Flame is occupied: MCP calls -- reads "
                "included -- may not be answered (BRIDGE_UNAVAILABLE or TIMEOUT). Make timeout_s "
                "long enough for the whole render: this server has no op to stop a render. The "
                "frames written "
                "are set by each Write File node's range_start / range_end (default 1-100), not "
                "by the group's duration -- render.plan shows them. render.batch provides no "
                "undo: the files on disk and the clips put into the reels stay "
                "(undo=unsupported; journal.revert cannot take them back). "
                "Refused before anything is written (PRECONDITION_UNMET, nothing journaled; "
                "result.problems + result.plan): no Write File / Render node that is not "
                "bypassed and has an input connected; a Render node that is not bypassed and has "
                "no input connected (the render would raise while the other nodes still write "
                "their clips); a Write File whose media_path is the "
                "default /var/tmp or /tmp (unless allow_default_path=true); more than "
                "max_frames frames in total; an output directory that does not exist; planned "
                "files that already exist (render.plan's existingPlannedFiles above 0), unless "
                "allow_overwrite=true. "
                "With `nodes`, only those nodes render. Flame can only render every node that is "
                "not bypassed, so the other Write File / Render nodes that would render are "
                "bypassed while it runs and put back at its end, also when it fails "
                "(result.temporaryBypass). A node left bypassed is in result.bypassNotRestored "
                "with the call that puts it back. Also refused then, with nothing changed: a named "
                "node that is bypassed (it is not switched on) or has no input connected, and any "
                "Write File / Render node of the group whose bypass cannot be read, or that would "
                "be bypassed but could not be named to put it back (a name that is not ASCII, or "
                "the same name and position as another). CONFLICT: "
                "these nodes changed between the read and the render, and nothing was rendered. "
                "The limits and refusals above then look at the named nodes only. "
                "A second render.batch while one runs is refused, not queued. "
                "Then an intent (planned files, what was already in the directories) is "
                "journaled, the render runs for at most timeout_s, and the outcome records the "
                "files really written: result.nodes counts frames per Write File against the "
                "plan (some but not all frames = FLAME_API_ERROR with a message starting "
                "`partial:`, the frames stay; none = SILENT_NOOP, or FLAME_API_ERROR when render "
                "returned False), "
                "otherNewFiles lists what else appeared (the `.clip`), newClips the clips the "
                "reels gained (the Batch group's reels, and the Desktop reel a Render node's "
                "destination points at, named `<reel group>/<reel>`; newClipsUnknown lists the "
                "reels whose clips could not be read before the render, which are not "
                "counted). Flame chooses the name of a Desktop reel, so render.plan's "
                "destinationReel is a prediction and result.newClips is what shows where the "
                "clips really went. Render nodes write clips, "
                "not files, so their output is not checked on disk (result.verified null when "
                "only Render nodes ran): then the clips the reels gained are the evidence, and "
                "none gained is SILENT_NOOP (ok with a note in `degraded` when a reel could not "
                "be read, a destination is not followed or the Desktop reel group is not "
                "there). When a reel gained fewer clips than it has effective Render nodes "
                "writing into it, the call stays ok, result.missingOutputs lists "
                "{reel, expected, gained, nodes} per such reel and `degraded` says so: a node "
                "may have written nothing, so look at that reel. Nodes whose destination "
                "cannot be followed or whose reel could not be read are not counted. This is "
                "checked when the call returns its result, not through journal.check. "
                "A TIMEOUT / BRIDGE_LOST is not an answer: the render may still be running "
                "(a TIMEOUT does not stop it), this server refuses every write until "
                "journal.check has decided. When the wait ended with the bridge's pending "
                "handle it is journaled and journal.check asks the bridge for its result "
                "(that says the render has ended; complete frames on disk do not), then "
                "counts the output files: landed / partial / failed. It also says whether a bypass "
                "set for `nodes` is off again (temporaryBypass); journal.revert of the group takes "
                "off one that is not (with force=true when Flame's answer was lost: someone may "
                "have set it since). With allow_overwrite=true "
                "the render may overwrite existing files and cannot be undone: such a call "
                "counts as destructive for FLAME_MCP_ALLOW_EFFECTS (the op stays effect=create). "
                "Not allowed in plan.run."
            ),
            effect="create",
            undo="unsupported",
            thread="main-async",
            refuse_overlap=True,
            params=(
                batch_target_param(),
                _nodes_param("to render"),
                OperationParam(
                    name="timeout_s",
                    type="number",
                    description=(
                        f"How long to wait for the render, 1 to {MAX_TIMEOUT_S} seconds "
                        f"(default {DEFAULT_TIMEOUT_S}). Make it long enough for the whole "
                        "render: while it runs the bridge may not answer MCP calls (reads "
                        "included) and this server has no op to stop it. The bridge caps a wait at "
                        "600 s."
                    ),
                    required=False,
                    default=DEFAULT_TIMEOUT_S,
                    integer=True,
                    minimum=1,
                ),
                OperationParam(
                    name="max_frames",
                    type="number",
                    description=(
                        f"Refuse when the effective nodes would write more frames than this in "
                        f"total (default {DEFAULT_MAX_FRAMES}, at most {MAX_FRAMES_LIMIT})."
                    ),
                    required=False,
                    default=DEFAULT_MAX_FRAMES,
                    integer=True,
                    minimum=1,
                ),
                OperationParam(
                    name="allow_default_path",
                    type="boolean",
                    description="Allow a Write File whose media_path is /var/tmp or /tmp.",
                    required=False,
                    default=False,
                ),
                OperationParam(
                    name="allow_overwrite",
                    type="boolean",
                    description=(
                        "Allow the render although some of the files it would write already "
                        "exist (render.plan: existingPlannedFiles above 0). They are replaced "
                        "and cannot be brought back. The call then counts as destructive for "
                        "FLAME_MCP_ALLOW_EFFECTS."
                    ),
                    required=False,
                    default=False,
                ),
            ),
            accepts=("batch",),
            to_python=_batch_to_python,
            precheck=_batch_precheck,
            wrap=run_render,
            requires=(*PLAN_REQUIRES, "PyBatch.render"),
        )
    )
