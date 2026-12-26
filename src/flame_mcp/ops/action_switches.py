"""`action.set_hidden` and `action.set_inverted`: two settings of an inner node of an Action or
GMask Tracer. The Python API has no attribute for them, so they go through the saved setup
(`_saved_write`, `setup_flags`)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from flame_mcp import setup_flags, setup_write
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
from flame_mcp.types import CheckpointSpec, OperationParam, OperationSpec, PhaseSpec

HIDDEN_OP: Final[str] = "action.set_hidden"
INVERTED_OP: Final[str] = "action.set_inverted"


@dataclass(frozen=True)
class _Switch:
    op_name: str
    arg: str
    set: Callable[[str, str, bool], str]
    read: Callable[[str, str], bool]
    what: str
    """The start of the description."""
    refused: str
    target: str
    on: str


_SWITCHES: Final[tuple[_Switch, ...]] = (
    _Switch(
        op_name=HIDDEN_OP,
        arg="hidden",
        set=setup_flags.set_hidden,
        read=setup_flags.is_hidden,
        what=(
            "Hide or show an inner node of an Action or GMask Tracer node, such as a GMask. A "
            "hidden GMask is not in the matte. node.read_channels says in result.innerNodes which "
            "nodes are hidden. "
        ),
        refused="is not in an Action or GMask Tracer",
        target="An 'action_node' selector: the inner node.",
        on="true hides the node, false shows it.",
    ),
    _Switch(
        op_name=INVERTED_OP,
        arg="inverted",
        set=setup_flags.set_inverted,
        read=setup_flags.is_inverted,
        what=(
            "Invert a GMask inside an Action or GMask Tracer node, or undo that. "
            "action.read_shape says in result.inverted how it is. "
        ),
        refused="is not a GMask",
        target="An 'action_node' selector that names the GMask.",
        on="true inverts the mask, false does not.",
    ),
)


def _saved_write(switch: _Switch) -> SavedWrite:
    def name(args: Args) -> str:
        return str(args["target"]["name"])

    def edit(text: str, args: Args) -> Edited:
        return Edited(switch.set(text, name(args), args[switch.arg]), None)

    def judge(edited: Edited, after: str, args: Args) -> Judgement:
        now = switch.read(after, name(args))
        wrong = {} if now == args[switch.arg] else {switch.arg: f"it is {now}"}
        verdict = setup_write.judge(
            setup_write.by_place(edited.text), setup_write.by_place(after), name(args), []
        )
        return Judgement({switch.arg: now}, wrong, verdict.others)

    return SavedWrite(
        op_name=switch.op_name,
        edit=edit,
        judge=judge,
        outside=lambda text, _args: setup_write.outside_channels(text),
    )


def _register(registry: Registry, switch: _Switch) -> None:
    write = _saved_write(switch)
    registry.register(
        OperationSpec(
            name=switch.op_name,
            brief_paths=("node", "inner", switch.arg),
            category="action",
            description=(
                switch.what + "Flame's Python API has no attribute for this: "
                "the setup is saved, edited in the server, loaded, and saved again to read it "
                "back, as node.write_channels does, and the group need not be current. If the "
                "node changed in Flame in between, nothing is written (CONFLICT). "
                f"result: node, stable, inner, file, {switch.arg}, mismatched, otherDifferences, "
                "otherFilesChanged, connectionsLost, connectionsGained. PRECONDITION_UNMET: the "
                f"node already is as asked, or {switch.refused}. "
                + CHECKPOINTED_NODE_NOTE
                + "Undo: checkpoint -- journal.revert restores the group as saved before the write."
            ),
            effect="reversible",
            undo="checkpoint",
            params=(
                OperationParam(
                    name="target", type="selector", description=switch.target, required=True
                ),
                OperationParam(
                    name=switch.arg, type="boolean", description=switch.on, required=True
                ),
            ),
            accepts=("action_node",),
            to_python=to_python,
            phases=(PhaseSpec(PHASE_SAVE),),
            checkpoint=CheckpointSpec(
                group_selector=lambda a: batch_of_action_node(a["target"]),
                rebind=rebind_params(rebind_action_node, "target"),
                check=write.check,
                run=write.run,
            ),
            requires=(*REQUIRES, *NODE_REQUIRES),
        )
    )


def register(registry: Registry) -> None:
    for switch in _SWITCHES:
        _register(registry, switch)
