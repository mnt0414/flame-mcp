"""`batch.append_setup`: the nodes of a `.batch` setup file added to a Batch group and renamed to
a prefix + their names, behind an automatic checkpoint. The Flame side is
`batch_append_prelude`."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from typing import Any, Final

from flame_mcp import selectors
from flame_mcp.ops._common import build_source, raise_if_error
from flame_mcp.ops._node_common import (
    CHECKPOINTED_NODE_NOTE,
    group_node_names,
    not_current_refusal,
)
from flame_mcp.registry import Registry
from flame_mcp.types import CheckpointSpec, OperationParam, OperationSpec, Refusal

APPEND_OP: Final[str] = "batch.append_setup"

PREFIX_PATTERN: Final[str] = r"[A-Za-z][A-Za-z0-9_]{0,23}"

APPEND_TIMEOUT_S: Final[float] = 120.0

_DESCRIPTION: Final[str] = (
    "Add the nodes of a `.batch` setup file to a Batch group (PyBatch.append_setup), keeping the "
    "nodes it has, and rename every added node to `prefix` + its name. The group must be the "
    "current one, and no node of it may have a name that starts with `prefix` (either is "
    "PRECONDITION_UNMET with nothing run). The file must exist (checked before and inside Flame "
    "right before the call). Wiring inside the setup is kept; nothing is connected to the nodes "
    "that were there: use node.connect, in the same plan.run with `late: true` on that step. "
    "Added Clip nodes are renamed too, which renames the reel clips the append added for them. "
    "result.added [{name, was, type, pos}]: `was` is the name the node had right after the "
    "append, which Flame may have numbered when the group already had that name. result also has "
    "addedCount, sameName (new names more than one node has: point at those with pos), "
    "reelsBefore / reelsAfter and returned. No new node is SILENT_NOOP. A failure part way is "
    "FLAME_API_ERROR with a message starting `partial:` and result.added, renamed and "
    "notRenamed; nothing is undone by itself. After TIMEOUT or BRIDGE_LOST do not call again: "
    "run journal.check. "
    + CHECKPOINTED_NODE_NOTE
    + "Undo: checkpoint -- journal.revert(group) puts the group back as it was."
)


def _to_python(args: Mapping[str, Any]) -> str:
    return build_source(
        selectors.resolve_code(args["target"], "target"),
        "\n".join(
            [
                f"_result = _batch_append_setup(target, {args['path']!r}, {args['prefix']!r})",
                raise_if_error("FLAME_API_ERROR"),
            ]
        ),
    )


def _precheck(args: Mapping[str, Any], policy: Any) -> Refusal | None:
    prefix = str(args.get("prefix"))
    if re.fullmatch(PREFIX_PATTERN, prefix) is None:
        return Refusal(
            "INVALID_ARGS",
            f"prefix must match ^{PREFIX_PATTERN}$ (a letter, then up to 23 letters, digits or "
            f"underscores), got {prefix!r}",
        )
    path = args.get("path")
    if not isinstance(path, str) or not os.path.isabs(path):
        return Refusal("INVALID_ARGS", f"path must be an absolute path, got {path!r}")
    if not path.endswith(".batch"):
        return Refusal("INVALID_ARGS", f"path must name a `.batch` setup file, got {path!r}")
    if not os.path.isfile(path):
        return Refusal(
            "PRECONDITION_UNMET",
            f"nothing was run: there is no setup file at {path!r} on this machine",
            result={"ran": False},
        )
    return None


def _check(rt: Any, args: Mapping[str, Any]) -> Refusal | None:
    refusal = not_current_refusal(rt, args["target"], "checks a new node name")
    if refusal is not None:
        return refusal
    refusal, names = group_node_names(rt, args["target"])
    if refusal is not None:
        return refusal
    taken = [name for name in names if name.startswith(args["prefix"])]
    if not taken:
        return None
    return Refusal(
        "PRECONDITION_UNMET",
        f"nothing was run: the group already has {len(taken)} node(s) whose name starts with "
        f"{args['prefix']!r} ({', '.join(taken[:5])}); give another prefix",
        result={"ran": False, "taken": taken},
    )


def register(registry: Registry) -> None:
    registry.register(
        OperationSpec(
            name=APPEND_OP,
            brief_paths=("added",),
            category="batch",
            description=_DESCRIPTION,
            effect="create",
            undo="checkpoint",
            params=(
                OperationParam(
                    name="target",
                    type="selector",
                    description="A 'batch' selector (uid or name). The group must be the "
                    "current one.",
                    required=True,
                ),
                OperationParam(
                    name="path",
                    type="string",
                    description="Absolute path of the `.batch` setup file whose nodes are added.",
                    required=True,
                    non_empty=True,
                ),
                OperationParam(
                    name="prefix",
                    type="string",
                    description=(
                        "Put before the name of every added node: a letter, then up to 23 "
                        "letters, digits or underscores."
                    ),
                    required=True,
                    non_empty=True,
                ),
            ),
            accepts=("batch",),
            to_python=_to_python,
            precheck=_precheck,
            checkpoint=CheckpointSpec(check=_check, timeout_s=APPEND_TIMEOUT_S),
            sample_args={
                "target": {"kind": "batch", "name": "sample"},
                "path": "/sample.batch",
                "prefix": "sample_",
            },
            requires=(
                "PyBatch.append_setup",
                "PyBatch.nodes",
                "PyBatch.uid",
                "PyBatch.reels",
                "PyReel.name",
                "PyReel.clips",
                "PyClip.name",
                "PyNode.attributes",
            ),
        )
    )
