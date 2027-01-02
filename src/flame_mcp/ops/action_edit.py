"""The ops that take apart or fill the inside of an Action / Image / GMask Tracer node:
`action.disconnect`, `action.delete_node`, `action.add_media`, `action.import_fbx`. The Flame side
is `action_edit_prelude`; the other `action` ops are in `ops/action.py`."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from typing import Any, Final

from flame_mcp import selectors
from flame_mcp.ops._common import build_source, raise_if_error
from flame_mcp.ops._node_common import (
    CHECKPOINTED_NODE_NOTE,
    batch_of_action_node,
    batch_of_node,
    group_node_names,
    not_current_refusal,
    read_action,
    rebind_action_node,
    rebind_node,
    rebind_params,
)
from flame_mcp.ops.action import (
    ACTION_NODE_KINDS,
    DEFAULT_LINK_TYPE,
    INNER_REQUIRES,
    connect_check,
    link_type_precheck,
)
from flame_mcp.registry import Registry
from flame_mcp.types import CheckpointSpec, OperationParam, OperationSpec, Refusal

FIXED_CAMERAS: Final[frozenset[str]] = frozenset({"Default", "Perspective"})
IMPORT_TIMEOUT_S: Final[float] = 300.0
IMPORT_SWITCHES: Final[tuple[tuple[str, str], ...]] = (
    ("cameras", "Import the cameras"),
    ("lights", "Import the lights"),
    ("models", "Import the models"),
    ("create_media", "Make media layers for the textures"),
)
UNIT_TO_PIXELS: Final[float] = 10.0
CURRENT_NOTE: Final[str] = (
    "Flame does this only in the current Batch group: in another one it is PRECONDITION_UNMET, "
    "before anything is checkpointed. "
)


def _inner_param(name: str, what: str) -> OperationParam:
    return OperationParam(
        name=name,
        type="selector",
        description=f"An 'action_node' selector: {what}.",
        required=True,
    )


ACTION_PARAM: Final[OperationParam] = OperationParam(
    name="target",
    type="selector",
    description=f"A 'node' selector for the {ACTION_NODE_KINDS} node.",
    required=True,
)


# -- action.disconnect ----------------------------------------------------------------------------


def _disconnect_to_python(args: Mapping[str, Any]) -> str:
    link = args.get("link_type", DEFAULT_LINK_TYPE)
    return build_source(
        selectors.resolve_code(args["parent"], "parent"),
        selectors.resolve_code(args["child"], "child"),
        "_result = _ae_disconnect(parent__node__batch, parent__node, parent, "
        f"child__node__batch, child__node, child, {link!r})",
        raise_if_error("SILENT_NOOP"),
    )


def _disconnect_check(rt: Any, args: Mapping[str, Any]) -> Refusal | None:
    refusal = connect_check(rt, args)
    if refusal is not None:
        return refusal
    refusal, listing = read_action(rt, args["parent"]["node"], "the Action node")
    if refusal is not None:
        return refusal
    links = listing.get("links")
    if links is None:
        return None  # the Flame side reads the link itself
    parent, child = args["parent"]["name"], args["child"]["name"]
    kind = str(args.get("link_type", DEFAULT_LINK_TYPE)).lower()
    if {"parent": parent, "child": child, "linkType": kind} in links:
        return None
    return Refusal(
        "PRECONDITION_UNMET",
        f"nothing was run: {parent!r} has no {kind!r} link to {child!r}",
        result={"ran": False, "links": [x for x in links if x["child"] == child]},
    )


# -- action.delete_node ---------------------------------------------------------------------------


def _delete_to_python(args: Mapping[str, Any]) -> str:
    return build_source(
        selectors.resolve_code(args["target"], "target"),
        "_result = _ae_delete(target__node, target)",
        raise_if_error("SILENT_NOOP"),
    )


def _delete_check(rt: Any, args: Mapping[str, Any]) -> Refusal | None:
    name = args["target"]["name"]
    refusal, listing = read_action(rt, args["target"]["node"], "the Action node")
    if refusal is not None:
        return refusal
    nodes = listing.get("nodes")
    if nodes is None:
        return Refusal(
            "FLAME_API_ERROR",
            f"nothing was run: the inner nodes could not be read ({listing.get('unreadable')})",
            result={"ran": False},
        )
    types = [row.get("type") for row in nodes if row.get("name") == name]
    if not types:
        return Refusal(
            "SELECTOR_EMPTY",
            f"nothing was run: the Action has no inner node named {name!r}",
            result={"ran": False},
        )
    if name in FIXED_CAMERAS and types == ["Camera"]:
        return Refusal(
            "PRECONDITION_UNMET",
            f"nothing was run: every Action keeps its camera {name!r}; Flame does not delete it",
            result={"ran": False},
        )
    return None


# -- action.add_media, action.import_fbx ----------------------------------------------------------


def _in_the_current_group(rt: Any, args: Mapping[str, Any], does: str) -> Refusal | None:
    refusal, _listing = read_action(rt, args["target"], "the Action node")
    return refusal or not_current_refusal(rt, batch_of_node(args["target"]), does)


def _add_media_to_python(args: Mapping[str, Any]) -> str:
    return build_source(
        selectors.resolve_code(args["target"], "target"),
        f"_result = _ae_add_media(target__batch, target, {args.get('name')!r})",
        raise_if_error("SILENT_NOOP"),
    )


_FLAME_RENAMES: Final[re.Pattern[str]] = re.compile(r"(layer_?)?[0-9]+", re.ASCII)
"""The media names Flame changes: `layer2` came out as `media1`, `layer_1` as `media_1`, `1` as
`_1`; `plate1` and `shot_010` stay (Flame 2025.2.4 and 2026.2.3)."""


def _add_media_precheck(args: Mapping[str, Any], policy: Any) -> Refusal | None:
    name = args.get("name")
    if name is None or _FLAME_RENAMES.fullmatch(name) is None:
        return None
    return Refusal(
        "INVALID_ARGS",
        f"nothing was run: Flame gives a media named {name!r} another name; give a name that is "
        "not a number, alone or after `layer`",
        result={"ran": False},
    )


def _add_media_check(rt: Any, args: Mapping[str, Any]) -> Refusal | None:
    refusal = _in_the_current_group(rt, args, "adds a media layer")
    if refusal is not None or args.get("name") is None:
        return refusal
    refusal, names = group_node_names(rt, batch_of_node(args["target"]))
    if refusal is None and args["name"] in names:
        return Refusal(
            "INVALID_ARGS",
            f"nothing was run: a node named {args['name']!r} already is in the Batch group",
            result={"ran": False},
        )
    return refusal


def _import_options(args: Mapping[str, Any]) -> dict[str, Any]:
    switches = {name: bool(args.get(name, True)) for name, _what in IMPORT_SWITCHES}
    return {**switches, "unit_to_pixels": float(args.get("unit_to_pixels", UNIT_TO_PIXELS))}


def _import_to_python(args: Mapping[str, Any]) -> str:
    return build_source(
        selectors.resolve_code(args["target"], "target"),
        f"_result = _ae_import_fbx(target, {args['path']!r}, {_import_options(args)!r})",
        raise_if_error("SILENT_NOOP"),
    )


def _import_precheck(args: Mapping[str, Any], policy: Any) -> Refusal | None:
    path = args.get("path")
    if not isinstance(path, str) or not os.path.isabs(path) or not path.lower().endswith(".fbx"):
        return Refusal("INVALID_ARGS", f"path must be the absolute path of an .fbx, got {path!r}")
    if args.get("unit_to_pixels", UNIT_TO_PIXELS) <= 0:
        return Refusal("INVALID_ARGS", "unit_to_pixels must be greater than 0")
    if not os.path.isfile(path):
        return Refusal(
            "PRECONDITION_UNMET",
            f"nothing was run: there is no file at {path!r} on this machine",
            result={"ran": False},
        )
    return None


def _import_check(rt: Any, args: Mapping[str, Any]) -> Refusal | None:
    return _in_the_current_group(rt, args, "imports an FBX")


def _node_checkpoint(**kwargs: Any) -> CheckpointSpec:
    return CheckpointSpec(
        group_selector=lambda a: batch_of_node(a["target"]),
        rebind=rebind_params(rebind_node, "target"),
        **kwargs,
    )


def _register_disconnect(registry: Registry) -> None:
    registry.register(
        OperationSpec(
            name="action.disconnect",
            brief_paths=("action", "child", "parent", "disconnected"),
            category="action",
            description=(
                "Cut one link between two inner nodes of the same Action node "
                "(PyActionNode.disconnect_nodes); the nodes stay. link_type is the type of the "
                "link, as action.connect takes it and as action.list_nodes returns it in `links`; "
                "other links between the two stay. No such link is PRECONDITION_UNMET, before "
                "anything is checkpointed. The links are read back: result.linksOfChild is what "
                "the child still has. A link that is still there is SILENT_NOOP, and other links "
                "gone too (result.alsoCut) is FLAME_API_ERROR with a message starting `partial:`. "
                + CHECKPOINTED_NODE_NOTE
                + "Undo: checkpoint -- journal.revert "
                "restores the group as it was, links included. `changed` reads false: the "
                "fingerprint does not see links between inner nodes."
            ),
            effect="reversible",
            undo="checkpoint",
            params=(
                _inner_param("parent", "the parent inner node"),
                _inner_param("child", "the child inner node"),
                OperationParam(
                    name="link_type",
                    type="string",
                    description="As in action.connect. Default: 'Default'.",
                    default=DEFAULT_LINK_TYPE,
                    non_empty=True,
                ),
            ),
            accepts=("action_node",),
            to_python=_disconnect_to_python,
            precheck=link_type_precheck,
            checkpoint=CheckpointSpec(
                batch_arg="parent",
                group_selector=lambda a: batch_of_action_node(a["parent"]),
                rebind=rebind_params(rebind_action_node, "parent", "child"),
                check=_disconnect_check,
            ),
            requires=("PyActionNode.disconnect_nodes", "PyCoNode.parents", *INNER_REQUIRES),
        )
    )


def _register_delete(registry: Registry) -> None:
    registry.register(
        OperationSpec(
            name="action.delete_node",
            brief_paths=("deleted", "orphaned", "alsoRemoved"),
            category="action",
            description=(
                "Delete an inner node of an Action, Image or GMask Tracer node. Its links go with "
                "it (result.links: the ones it had). Its children stay, without the movement they "
                "had from it: result.orphaned names those left without a parent. To keep that "
                "movement, link them to another parent with action.connect. "
                "A media node of the Batch group stays when its Surface is deleted. The cameras "
                "Default and Perspective are PRECONDITION_UNMET: Flame keeps them. The node still "
                "there afterwards is SILENT_NOOP; other inner nodes gone too (result.alsoRemoved) "
                "is FLAME_API_ERROR with a message starting `partial:`. "
                + CHECKPOINTED_NODE_NOTE
                + "Undo: checkpoint -- journal.revert brings the node and its links back."
            ),
            effect="destructive",
            undo="checkpoint",
            params=(_inner_param("target", "the inner node to delete"),),
            accepts=("action_node",),
            to_python=_delete_to_python,
            checkpoint=CheckpointSpec(
                group_selector=lambda a: batch_of_action_node(a["target"]),
                rebind=rebind_params(rebind_action_node, "target"),
                check=_delete_check,
            ),
            requires=("flame.delete", "PyCoNode.parents", *INNER_REQUIRES),
        )
    )


def _register_add_media(registry: Registry) -> None:
    registry.register(
        OperationSpec(
            name="action.add_media",
            brief_paths=("media", "inputSockets", "added"),
            category="action",
            description=(
                "Add a media layer to an Action node (PyActionNode.add_media). Flame makes a "
                "media node in the Batch group, wired into the Action, and inside the Action a "
                "Surface that shows it, with a parent Axis (result.added). Wire a clip to the "
                "media node with node.connect (result.media, result.inputSockets: Front and "
                "Matte), and place the layer with node.write_channels on the Axis. Give `name`: "
                "Flame numbers media nodes in each Action, so a second Action of the group has a "
                "`media1` too, and a node selector does not tell the two apart (a note in "
                "`degraded` says so). "
                + CURRENT_NOTE
                + "No new layer is SILENT_NOOP. "
                + CHECKPOINTED_NODE_NOTE
                + "Undo: checkpoint -- journal.revert removes the layer."
            ),
            effect="create",
            undo="checkpoint",
            params=(
                ACTION_PARAM,
                OperationParam(
                    name="name",
                    type="string",
                    description="A name for the media node that no node of the group has and "
                    "that is not a number, alone or after `layer` (Flame changes `7`, `layer1` and "
                    "`layer_1`), without a control character such as a newline.",
                    non_empty=True,
                    no_control=True,
                ),
            ),
            accepts=("node",),
            to_python=_add_media_to_python,
            precheck=_add_media_precheck,
            checkpoint=_node_checkpoint(check=_add_media_check),
            requires=("PyActionNode.add_media", "PyActionNode.media_nodes", *INNER_REQUIRES),
        )
    )


def _register_import(registry: Registry) -> None:
    registry.register(
        OperationSpec(
            name="action.import_fbx",
            brief_paths=("added", "mediaAdded"),
            category="action",
            description=(
                "Import the cameras, lights and models of an FBX file into an Action node as "
                "inner nodes (PyActionNode.import_fbx). result.added lists the new inner nodes, "
                "result.links their links and result.mediaAdded the media layers made for "
                "textures. A camera comes in as a 'Camera 3D' node. Check the frames of its keys "
                "with node.read_channels: in an FBX that Flame itself wrote, every key came back "
                "one frame later. "
                + CURRENT_NOTE
                + "A path that is not an existing .fbx is refused up front, and an "
                "FBX that Flame cannot read is FLAME_API_ERROR. No new inner node is SILENT_NOOP. "
                + CHECKPOINTED_NODE_NOTE
                + "Undo: checkpoint -- journal.revert removes what was imported."
            ),
            effect="create",
            undo="checkpoint",
            params=(
                ACTION_PARAM,
                OperationParam(
                    name="path",
                    type="string",
                    description="Absolute path of the .fbx on the Flame machine.",
                    required=True,
                    non_empty=True,
                ),
                *(
                    OperationParam(
                        name=name,
                        type="boolean",
                        description=f"{what} (default true).",
                        default=True,
                    )
                    for name, what in IMPORT_SWITCHES
                ),
                OperationParam(
                    name="unit_to_pixels",
                    type="number",
                    description="Pixels for one unit of the file. Default: 10, as in Flame.",
                    default=UNIT_TO_PIXELS,
                ),
            ),
            accepts=("node",),
            to_python=_import_to_python,
            precheck=_import_precheck,
            checkpoint=_node_checkpoint(check=_import_check, timeout_s=IMPORT_TIMEOUT_S),
            requires=(
                "PyActionNode.import_fbx",
                "PyActionNode.media_nodes",
                "PyCoNode.parents",
                *INNER_REQUIRES,
            ),
        )
    )


def register(registry: Registry) -> None:
    _register_disconnect(registry)
    _register_delete(registry)
    _register_add_media(registry)
    _register_import(registry)
