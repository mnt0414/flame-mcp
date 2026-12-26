"""`node.write_channels`: set the value or the keyframes of channels of a node or an inner node, and
the switches, menu entries and colour curves of a node.

The run is `_saved_write`; what is written into the file and how it is judged is `setup_write` and
`setup_write_xml`, or `setup_lines` for a node that saves itself line by line."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Final

from flame_mcp import setup_write, setup_write_xml
from flame_mcp.menu_places import depends_on, options_of
from flame_mcp.menu_titles import running_version
from flame_mcp.ops._node_common import (
    CHECKPOINTED_NODE_NOTE,
    batch_of_action_node,
    batch_of_node,
    rebind_action_node,
    rebind_node,
    rebind_params,
)
from flame_mcp.ops._saved_write import (
    DESCRIPTION_ARG,
    PHASE_SAVE,
    REQUIRES,
    Args,
    Edited,
    Judgement,
    Refused,
    SavedWrite,
    inner_name,
    to_python,
)
from flame_mcp.ops.node_writes import NODE_REQUIRES
from flame_mcp.registry import RegisteredOperation, Registry
from flame_mcp.setup_channels import Channel, SetupFormatError
from flame_mcp.setup_lines import form_of
from flame_mcp.setup_write import Asked, Change, Channels, Constant, Option, Switch
from flame_mcp.types import (
    CheckpointSpec,
    OperationParam,
    OperationSpec,
    PhaseSpec,
    Refusal,
)

if TYPE_CHECKING:
    from flame_mcp.runtime import ServerContext

VERSION_ARG: Final[str] = "_flame_version"
"""Reserved args key: the version of the running Flame, for the titles of menus."""
WRITE_OP: Final[str] = "node.write_channels"
MAX_NAMES_LISTED: Final[int] = 60

_DESCRIPTION = (
    "Set the value or the keyframes of channels, and the switches, menu entries and colour curves: "
    "of a Batch node that saves them itself, such as "
    "master/gain of a Colour Correct ('node' selector), or of one inner node of an Action or GMask "
    "Tracer node, such as position/x of an Axis ('action_node' selector). Read them with "
    "node.read_channels "
    "first: the names and the units are the same. "
    "channels = {name: change}, a change being one of {'value': 120} (a constant; its keys are "
    "removed), {'keys': [[frame, value], ...]} (replaces every key; straight lines between them; "
    "add "
    "'extrapolation': 'linear' or 'constant' for what comes before the first and after the last "
    "key, "
    "which otherwise stays as the channel has it: node.read_channels returns it) "
    "and {'scale': 1.2, 'offset': 10} (new value = value * scale + offset, on the constant or on "
    "every key; frames and curve types stay). Frames are the Batch group's own frame numbers. "
    "With a 'node' selector also: "
    "a name that several channels have (Matchbox, Pixel Spread, Colour Warper) is refused; use the "
    "`place` of node.read_channels as the name, such as State/Stretch/StretchAmount/Channel:Amount "
    "or, for an OFX plugin, Parameter:valMBAmount/Data/Channel:Blur_Amt. "
    "A place of result.settings (node.read_channels settings=true) takes {'value': true | false} "
    "or {'value': n}, n being the number of the menu entry, or {'option': 'Screen'}, the title of "
    "the entry on Flame's panel (upper and lower case do not matter); node.read_channels "
    "settings=true with `names` lists the titles it knows. "
    "A Render saves three files: give `file`. A Matte Blend or Colour Blend can only "
    "be read. "
    "A colour curve (isCurve) takes {'points': [[0, 0], [0.3, 0.4], [1, 1]]}: two or more, x from "
    "0 to 1; the handles are the smooth ones Flame gives such points. "
    f"At most {setup_write.MAX_CHANNELS} channels and {setup_write.MAX_WRITE_KEYS} keys a call. "
    "The position of an Axis is in pixels from the centre of the frame: x to the right, y up. "
    "To copy a node with all its settings use node.save_setup and node.load_setup instead. "
    "Everything else in the setup stays as it is, and the group need not be current. "
    "How it runs: the setup is saved, edited in the server, loaded, and saved again to read it "
    "back. If the node changed in Flame in between, nothing is written: CONFLICT (read again, "
    "then call again; there is nothing to revert). "
    "result: node, stable, inner (not with a 'node' selector), file, channels {name: {before, "
    "after}}, mismatched, normalized, "
    "otherDifferences, otherFilesChanged, connectionsLost, connectionsGained. A state is {value, "
    "keyCount} or {keyCount, first, last}. FLAME_API_ERROR with result.mismatched {name: why}: the "
    "setup was loaded but a value or key does not read back as asked. normalized lists the "
    "channels whose numbers are as asked and whose handles or curve types Flame wrote another "
    "way. otherDifferences (channels not asked for) and otherFilesChanged [{file, status, hunks}] "
    "(lines outside the channels) come with a `degraded` note and do not fail the call: the first "
    "load into a new node can turn its SceneLinear from yes to no while its colour space is "
    "Unknown. "
    "leftOut (only with a 'node' selector, and when there are any) lists constants whose channel "
    "had a value or keys and that Flame saved without a value, as it "
    "does with some defaults: the number asked for could not be read back, and `degraded` says so. "
    "A channel without a value before and after the write is in mismatched instead: only a number "
    "that is its default can be left out so and be right. The other channels of the call stay "
    "written. "
    "otherFilesNotCompared: writing a setting of a Colour Correct, Colour Warper or Resize & Crop "
    "changes the second file that repeats it, which is then not looked at. "
    "rounded lists the numbers that Flame turned into steps of 1/255 on the load: it did so with "
    "the offsets, histogram and curve points of a Colour Correct in some loads and not in others. "
    "renamed {from, to}: loading a setup names a Matchbox node after "
    "its shader; the op puts the name back, and says so here if that failed. "
    "Flame keeps a number that is outside the range of its field, and cuts it when somebody "
    "touches the field, so a read-back does not prove a number good: the few ranges that were "
    "measured are checked, the others are yours to know. "
    "PRECONDITION_UNMET, before anything is checkpointed: the channel is not there "
    "(result.channelNames, places, settings), it is a heading that keeps no value (writeNote of "
    "node.read_channels), an expression drives it, it is locked, it already is "
    "as asked, two channels of the node have the name, it is a folder, a value or keys are asked "
    "of a colour curve, the number is outside a known range, a "
    "scale is asked of a value Flame left out of the file, the node saves no such channels, or it "
    "is Position, Scaling or Resolution of a Resize & Crop whose State/SavedWidth and "
    "State/SavedHeight (the size of the source) are 0, as in a node just made: write those two in "
    "the same call. Scaling and Resolution do not follow each other: "
    "write both. "
    "The lift, gain and saturation wheels of a Colour Warper are saved as one matrix and cannot be "
    "written here. "
    "INVALID_ARGS: `shape` and `track_shape`, whose keys "
    "belong to the shapes of a mask. "
    + CHECKPOINTED_NODE_NOTE
    + "Undo: checkpoint -- journal.revert restores the group as saved before the write (settings "
    "and keys included)."
)


def _precheck(args: Mapping[str, Any], policy: Any) -> Refusal | None:
    inner = args["target"]["kind"] == "action_node"
    read = setup_write.read_changes if inner else setup_write.read_asked
    _changes, problems = read(args.get("channels"))
    if args.get("file") is not None and inner:
        problems.append("file goes with a 'node' selector only")
    if not problems:
        return None
    return Refusal(
        "INVALID_ARGS",
        "nothing was sent to Flame: " + "; ".join(problems),
        result={"ran": False, "problems": problems},
    )


def _asks_a_title(args: Args) -> bool:
    changes, _problems = setup_write.read_asked(args["channels"])
    return any(isinstance(change, Option) for change in changes.values())


def _with_version(ctx: ServerContext, args: Args) -> Args:
    if not _asks_a_title(args):
        return args
    return {**args, VERSION_ARG: running_version(ctx.run_dir)}


def _numbered(text: str, asked: Mapping[str, Asked], args: Args) -> dict[str, Change]:
    """The changes with the number of the entry in place of its title. Raises `SetupFormatError`
    and names every title that is not in the menu."""
    form = form_of(text)
    changes = {name: c for name, c in asked.items() if not isinstance(c, Option)}
    titled = {name: c.title for name, c in asked.items() if isinstance(c, Option)}
    if not titled:
        return changes
    version = str(args.get(VERSION_ARG) or "")
    description = str(args.get(DESCRIPTION_ARG) or "")
    settings = form.settings(text)
    places = form.resolve(text, asked)
    settings |= {places[n]: c.value for n, c in changes.items() if isinstance(c, Constant)}
    settings |= {places[n]: int(c.on) for n, c in changes.items() if isinstance(c, Switch)}
    problems = []
    for name in sorted(titled, key=lambda n: depends_on(places[n], settings) is not None):
        titles = options_of(places[name], settings, version, description)
        wanted = titled[name].strip().casefold()
        numbers = [number for number, title in titles.items() if title.casefold() == wanted]
        if len(numbers) == 1:
            changes[name] = Constant(float(numbers[0]))
            settings[places[name]] = numbers[0]
        elif titles:
            listed = [titles[number] for number in sorted(titles)]
            problems.append(f"{name!r} has no one entry {titled[name]!r}: it has {listed}")
        elif not version:
            problems.append(f"{name!r}: which Flame runs is not known, so give the number as value")
        else:
            problems.append(f"the titles of {name!r} are not known: give the number as value")
    if problems:
        raise SetupFormatError("; ".join(problems))
    return changes


def _inner(args: Args) -> str | None:
    return inner_name(args["target"])


def _edit(text: str, args: Args) -> Edited:
    inner = _inner(args)
    if inner is None:
        asked, _problems = setup_write.read_asked(args["channels"])
        return _edit_own(text, asked, args)
    changes, _problems = setup_write.read_changes(args["channels"])
    before = setup_write.by_place(text)
    try:
        edited = setup_write.edit(text, inner, changes)
    except SetupFormatError as exc:
        listed = [name for owner, name, _count in before if owner == inner]
        raise Refused(str(exc), channelNames=listed[:MAX_NAMES_LISTED]) from None
    places = {name: name for name in changes}
    return _checked(edited, _State(before, setup_write.by_place(edited), places), inner)


def _edit_own(text: str, asked: Mapping[str, Asked], args: Args) -> Edited:
    form = form_of(text)
    try:
        changes = _numbered(text, asked, args)
        edited = form.edit(text, changes)
    except SetupFormatError as exc:
        raise Refused(str(exc), **_what_is_there(text)) from None
    places = form.resolve(text, changes)
    before, wanted = (form.by_place(t, places.values()) for t in (text, edited))
    return _checked(edited, _State(before, wanted, places), None)


def _what_is_there(text: str) -> dict[str, Any]:
    form = form_of(text)
    try:
        channels = form.by_place(text, [])
    except SetupFormatError:  # it holds none
        channels = {}
    names, places = [], []
    for (_inner_node, place, _count), channel in channels.items():
        names.append(place if channel is None else channel.name)
        places.append(place)
    repeated = [place for name, place in zip(names, places, strict=True) if names.count(name) > 1]
    found = {
        "channelNames": list(dict.fromkeys(names))[:MAX_NAMES_LISTED],
        "places": repeated[:MAX_NAMES_LISTED],
        "settings": list(form.settings(text))[:MAX_NAMES_LISTED],
    }
    return {key: listed for key, listed in found.items() if listed}


@dataclass(frozen=True)
class _State:
    before: Channels
    wanted: Channels
    places: Mapping[str, str]
    """What was asked for -> its place; for an inner node the name itself."""


def _checked(edited: str, state: _State, inner: str | None) -> Edited:
    unread = {
        name
        for name, place in state.places.items()
        for channels in (state.before, state.wanted)
        if channels.get((inner, place, 0)) is None
    }
    if unread:
        raise Refused(f"the keys of {sorted(unread)} do not add up in the setup")
    if setup_write.is_same(state.before, state.wanted, inner, state.places.values()):
        raise Refused("nothing to change: the channels already are as asked")
    return Edited(edited, state)


NEVER_A_VALUE: Final[str] = (
    "Flame saved it without a value before and after the write, so nothing shows that the number "
    "was taken. If the number is the default of the channel, nothing is wrong. If not, the channel "
    "may be a heading of others, repeat a value that is kept at another place, or not be used in "
    "the present mode of the node"
)


def _is_empty(channel: Channel | None) -> bool:
    return channel is not None and not channel.keys and channel.value is None


def _left_out(wanted: Channel | None, got: Channel | None) -> bool:
    """A constant was asked for, and Flame saved the channel without a value."""
    return wanted is not None and not wanted.keys and wanted.value is not None and _is_empty(got)


def _judge(edited: Edited, after: str, args: Args) -> Judgement:
    inner, state = _inner(args), edited.state
    assert isinstance(state, _State)
    if inner is None:
        return _judge_own(state, form_of(after).by_place(after, state.places.values()))
    return _judgement(state, setup_write.by_place(after), inner)


def _judgement(state: _State, got: Channels, inner: str | None) -> Judgement:
    verdict = setup_write.judge(state.wanted, got, inner, state.places.values())
    channels = {
        name: {
            "before": setup_write.summary(state.before.get((inner, place, 0))),
            "after": setup_write.summary(got.get((inner, place, 0))),
        }
        for name, place in state.places.items()
    }
    names = {place: name for name, place in state.places.items()}
    mismatched = {names[place]: why for place, why in verdict.mismatched.items()}
    normalized = [names[place] for place in verdict.normalized]
    result = {"channels": channels, "normalized": normalized}
    return Judgement(result, mismatched, verdict.others)


def _judge_own(state: _State, got: Channels) -> Judgement:
    wanted = dict(state.wanted)
    rounded: list[str] = []
    left_out: list[str] = []
    never: list[str] = []
    for name, place in state.places.items():
        asked, now = wanted[None, place, 0], got.get((None, place, 0))
        if _left_out(asked, now):
            (never if _is_empty(state.before.get((None, place, 0))) else left_out).append(name)
        elif asked is not None and now is not None:
            as_saved = setup_write_xml.settled(place, asked, now)
            if not setup_write_xml.is_rounded(asked, as_saved):
                continue
            if not setup_write.is_same(state.before, got, None, [place]):
                wanted[None, place, 0] = as_saved
                rounded.append(name)
    found = _judgement(replace(state, wanted=wanted), got, None)
    result, notes = dict(found.result), []
    if left_out:
        result["leftOut"] = left_out
        notes.append(
            f"Flame saved {left_out} without a value, as it does with a default, so the number "
            "could not be read back (result.leftOut)"
        )
    if rounded:
        result["rounded"] = rounded
        notes.append(
            f"Flame rounded {rounded} to steps of 1/255 (result.rounded; result.channels has the "
            "numbers it kept)"
        )
    mismatched = {name: why for name, why in found.mismatched.items() if name not in left_out}
    mismatched |= dict.fromkeys(never, NEVER_A_VALUE)
    return Judgement(result, mismatched, found.others, tuple(notes))


def _outside(text: str, args: Args) -> str:
    if _inner(args) is not None:
        return setup_write.outside_channels(text)
    return form_of(text).outside(text, args["channels"])


_WRITE: Final[SavedWrite] = SavedWrite(op_name=WRITE_OP, edit=_edit, judge=_judge, outside=_outside)


def _check(ctx: ServerContext, args: Args) -> Refusal | None:
    return _WRITE.check(ctx, _with_version(ctx, args))


def _run(ctx: ServerContext, op: RegisteredOperation, args: Args) -> dict[str, Any]:
    return _WRITE.run(ctx, op, _with_version(ctx, args))


def _batch(args: Args) -> Mapping[str, Any]:
    batch_of = batch_of_node if _inner(args) is None else batch_of_action_node
    return batch_of(args["target"])


def _rebind(args: Args, stable: dict[str, Any]) -> dict[str, Any]:
    rebind_one = rebind_node if _inner(args) is None else rebind_action_node
    return rebind_params(rebind_one, "target")(args, stable)


def register(registry: Registry) -> None:
    registry.register(
        OperationSpec(
            name=WRITE_OP,
            brief_paths=("node", "inner"),
            category="node",
            description=_DESCRIPTION,
            effect="reversible",
            undo="checkpoint",
            params=(
                OperationParam(
                    name="target",
                    type="selector",
                    description=(
                        "A 'node' selector for the node's own channels, or an 'action_node' "
                        "selector for one inner node of an Action or GMask Tracer."
                    ),
                    required=True,
                ),
                OperationParam(
                    name="channels",
                    type="object",
                    description=(
                        "{channel name or place: {'value': n | true | false} | "
                        "{'option': 'title of a menu entry'} | "
                        "{'points': [[x, y], ...]} | {'keys': [[frame, value], ...], "
                        "'extrapolation'?: 'constant' | 'linear'} | "
                        "{'scale': n, 'offset': n}}."
                    ),
                    required=True,
                ),
                OperationParam(
                    name="file",
                    type="string",
                    description=(
                        "Which file of a Render node holds the channels: 'output_node', "
                        "'lut_node' or 'resize_node', as `file` in node.read_channels. "
                        "Other nodes need no `file`."
                    ),
                ),
            ),
            accepts=("node", "action_node"),
            to_python=to_python,
            phases=(PhaseSpec(PHASE_SAVE),),
            precheck=_precheck,
            checkpoint=CheckpointSpec(
                group_selector=_batch,
                rebind=_rebind,
                check=_check,
                run=_run,
            ),
            requires=(*REQUIRES, *NODE_REQUIRES),
        )
    )
