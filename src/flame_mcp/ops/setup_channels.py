"""`node.read_channels` and `action.read_shape`: the values, keys and mask points of a Batch node.

Both are reads: Flame saves the node's setup into a work directory the server made
(`node_prelude._node_save_for_read`), and the server reads the files (`saved_read`,
`setup_channels`, `setup_shapes`)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from flame_mcp import selectors, setup_channels, setup_places, setup_shapes
from flame_mcp.menu_places import options_of
from flame_mcp.menu_titles import running_version
from flame_mcp.ops._common import build_source, limit_param, offset_param, raise_on_error_src
from flame_mcp.ops._saved_write import DESCRIPTION_FILE, WRITABLE_FILES
from flame_mcp.ops.node_writes import NODE_REQUIRES
from flame_mcp.registry import RegisteredOperation, Registry
from flame_mcp.saved_read import BASE_ARG, DIR_ARG, SAVED_BASE, failure, run_saved_read
from flame_mcp.setup_channels import Channel, Key, SetupFormatError, SetupText, Unparsed
from flame_mcp.setup_lines import XML, form_of
from flame_mcp.setup_unwritable import write_note
from flame_mcp.setup_write_xml import own_files
from flame_mcp.types import OperationParam, OperationSpec

if TYPE_CHECKING:
    from flame_mcp.runtime import Runtime

CHANNELS_OP: Final[str] = "node.read_channels"
SHAPE_OP: Final[str] = "action.read_shape"
WORK_PREFIX: Final[str] = "rd"
MAX_KEYS: Final[int] = 5000
"""How many keys one answer of `node.read_channels` holds."""
MAX_POINTS: Final[int] = 5000
"""How many points of keyed shapes one answer of `action.read_shape` holds."""
MAX_SETTINGS: Final[int] = 1000
"""How many settings one answer of `node.read_channels` holds."""
VERSION_ARG: Final[str] = "_flame_version"
"""Reserved args key: the version of the Flame that saved the setup, for the titles of menus."""
KEY_DETAILS: Final[tuple[str, ...]] = ("none", "values", "full")

_FILES_NOTE = (
    "The node's setup is saved once into a work directory of the server's own "
    f"(<journal dir>/setups/{WORK_PREFIX}_<12 hex>) and read in the server; the directory is "
    "removed before the call ends (result.cleanupError says so if it could not be), stays after "
    "BRIDGE_LOST and after a TIMEOUT that is not queued, and one older than 7 days is removed by "
    "a later call. The project is not changed: no checkpoint, no journal record. The group need "
    "not be current. "
)

_CHANNELS_DESCRIPTION = (
    "Read the named channels (values and keyframes) of a Batch node, or of one inner node of an "
    "Action / Image / GMask Tracer node, from its saved setup. "
    "Give a 'node' selector for the whole node, or an 'action_node' selector for one inner node "
    "(an Axis: position/x, rotation/z, scaling/x ...). Start without `keys`: a row then has only "
    "keyCount, firstFrame and lastFrame; ask for the keys of the channels you need with `names` "
    "and keys='values' or 'full'. "
    "result: node, stable, innerNodes [{file, name, type, trackingMode, hidden, "
    "channels, animated}], "
    "total, offset, shown, truncated, nextOffset (only when truncated), channels, "
    "unmatchedNames, unparsed, files, notText. "
    "A row of channels is {file, inner, section, name, value, extrapolation, expression, keyCount, "
    "firstFrame, lastFrame, keys}: file is the extension of the setup file, inner the inner node, "
    "section the element around the channel in an XML setup (one name can occur in several "
    "sections). inner, section, expression, firstFrame, lastFrame and keys are left out when they "
    "do not apply. An inner node can have several channels of one name: they come in the order of "
    "the file. "
    "value is the number in the file, in the setup's own unit, which is not always the unit the "
    "panel shows; it is null when Flame left it out of the file. On a channel with keys, value is "
    "what Flame saved beside them, so use the keys. "
    "place (XML setups) says where the channel is, such as "
    "State/Stretch/StretchAmount/Channel:Amount: node.write_channels takes it when several "
    "channels have one name, as in a Matchbox, Pixel Spread or Colour Warper. isCurve: a colour "
    "curve, whose keys are its points [x, y] with x from 0 to 1. "
    "settings=true adds result.settings [{file, place, value}] and settingsTotal: the switches "
    "(true / false, or 0 / 1), the numbers of menu entries and the plain numbers of a node, "
    "which are no channels and have no keys; `names` picks them by place. "
    f"At most {MAX_SETTINGS} are returned. The parameters of a Matchbox have no name of their "
    "own there: Parameter[2] is the second one of the shader. "
    "option (on a setting that is a known menu) is the title that Flame's panel shows for the "
    "number; with `names` the row also has options {number: title}, all the entries. "
    "A row without option is no menu, or one whose titles are not known. "
    "writeNote (on a channel or setting) says that node.write_channels cannot write there, or that "
    "a write did nothing on a new node. "
    "keys='values' gives [frame, value] pairs; 'full' gives {frame, value, curve, order, tangent, "
    "left, right}, left and right being the [frames, value] offsets of the handles from the key. "
    f"At most {MAX_KEYS} keys are returned; result.keysOmitted lists the channels whose keys were "
    "left out as {file, inner, name, offset}: ask again with the same arguments, that offset and "
    f"limit 1. The keys of one channel with more than {MAX_KEYS} are not returned. "
    "A channel that does not add up is not read as an empty one: it is named in result.unparsed "
    "with the reason, and degraded says so. A file that is not UTF-8 text is named in "
    "result.notText and in degraded. PRECONDITION_UNMET: no file of the setup is text, a file "
    "stops in the middle or is not in a form this op reads, or the inner node is not in it. "
    + _FILES_NOTE
)

_SHAPE_DESCRIPTION = (
    "Read the points of a GMask inside an Action or GMask Tracer node, from the saved setup. "
    "target is an 'action_node' selector that names the GMask (action.list_nodes lists them). "
    "result: node, stable, inner, file, units, frameSize {width, height}, points, shapeFrames, "
    "gradient, gradientFrames, closed, inverted, hasOffsets, otherSettings, shapes, "
    "shapesOmitted, notText. points is the current shape, one "
    "{x, y, in, out} for each point in order; in and out are [angle, length] of the tangents. "
    "The numbers are those of the setup file (units 'setup') and do not include the movement of "
    "a parent Axis: read that with node.read_channels. shapeFrames lists the frames where the "
    "shape itself is keyed ([] when it is not animated); keyed_shapes=true also returns those "
    "shapes as {frame, index, points}, at "
    f"most {MAX_POINTS} points in all, and names the frames left out in result.shapesOmitted. "
    "gradient is the soft edge, [{at, width}]: at is the number of a point, with a fraction for "
    "a place on the way to the next one, and counts round the outline; width is in pixels, "
    "outwards from the outline, or inwards when negative; between two gradient points it changes "
    "smoothly. gradientFrames lists the frames where the gradient itself is keyed: gradient is "
    "then the one Flame saved as current. closed is false for an outline that is open. inverted: "
    "action.set_inverted writes it. hasOffsets is true when the points are moved one by one on top "
    "of these numbers (a tracked shape). otherSettings {name: value} holds the settings that can "
    "change the matte, are not as in a new mask, and that no op writes. An open outline, offsets "
    "and otherSettings are also named in `degraded`: a mask made from the points alone would "
    "differ. To copy a whole Tracer as it is, use node.save_setup and node.load_setup. "
    "PRECONDITION_UNMET: the node is not a GMask, two "
    "GMasks have the name, or its points do not "
    "add up. " + _FILES_NOTE
)


@dataclass(frozen=True)
class _Saved:
    """The files of one saved setup, by extension."""

    texts: dict[str, str]
    not_text: list[str]


def _save_to_python(args: Mapping[str, Any]) -> str:
    target = args["target"]
    inner = target["kind"] == "action_node"
    node, batch = ("target__node", "target__node__batch") if inner else ("target", "target__batch")
    return build_source(
        selectors.resolve_code(target, "target"),
        f"_result = _node_save_for_read({batch}, {node}, {args.get(DIR_ARG)!r}, "
        f"{args.get(BASE_ARG)!r})",
        raise_on_error_src("FLAME_API_ERROR"),
        "_affected = 0",
    )


def _read_files(workdir: Path) -> _Saved:
    texts: dict[str, str] = {}
    not_text: list[str] = []
    for path in sorted(p for p in workdir.iterdir() if p.is_file() and not p.is_symlink()):
        extension = path.name.removeprefix(SAVED_BASE).removeprefix(".")
        try:
            texts[extension] = path.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            not_text.append(extension)
    return _Saved(texts, not_text)


def _inner_name(target: Mapping[str, Any]) -> str | None:
    return str(target["name"]) if target["kind"] == "action_node" else None


def _key_row(key: Key, detail: str) -> Any:
    if detail == "values":
        return [key.frame, key.value]
    row = {
        "frame": key.frame,
        "value": key.value,
        "curve": key.curve,
        "order": key.order,
        "tangent": key.tangent,
        "left": None if key.left is None else list(key.left),
        "right": None if key.right is None else list(key.right),
    }
    return {name: value for name, value in row.items() if value is not None}


def _channel_row(file: str, channel: Channel) -> dict[str, Any]:
    row: dict[str, Any] = {"file": file}
    for name in ("inner", "section"):
        if getattr(channel, name) is not None:
            row[name] = getattr(channel, name)
    row.update(name=channel.name, value=channel.value, extrapolation=channel.extrapolation)
    if channel.place is not None:
        row["place"] = channel.place
    if channel.is_curve:
        row["isCurve"] = True
    if channel.expression is not None:
        row["expression"] = channel.expression
    row["keyCount"] = len(channel.keys)
    if channel.keys:
        row.update(firstFrame=channel.keys[0].frame, lastFrame=channel.keys[-1].frame)
    return row


def _rows_with_keys(
    page: Sequence[tuple[str, Channel]], offset: int, detail: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The rows of the page that starts at `offset`, and the channels whose keys did not fit."""
    rows, omitted, room = [], [], MAX_KEYS
    for position, (file, channel) in enumerate(page, offset):
        row = _channel_row(file, channel)
        if detail != "none" and channel.keys:
            if len(channel.keys) > room:
                where = {"file": file, "inner": channel.inner, "name": channel.name}
                omitted.append({**where, "offset": position})
            else:
                room -= len(channel.keys)
                row["keys"] = [_key_row(key, detail) for key in channel.keys]
        rows.append(row)
    return rows, omitted


def _inner_rows(parsed: Mapping[str, SetupText]) -> list[dict[str, Any]]:
    rows = []
    for file, text in parsed.items():
        counts: dict[str | None, list[int]] = {}
        for channel in text.channels:
            count = counts.setdefault(channel.inner, [0, 0])
            count[0] += 1
            count[1] += bool(channel.keys)
        for node in text.nodes:
            channels, animated = counts.get(node.name, (0, 0))
            rows.append(
                {
                    "file": file,
                    "name": node.name,
                    "type": node.type,
                    "trackingMode": node.tracking_mode,
                    "hidden": node.hidden,
                    "channels": channels,
                    "animated": animated,
                }
            )
    return rows


def _parse_files(saved: _Saved) -> dict[str, SetupText]:
    parsed = {}
    for file, text in saved.texts.items():
        try:
            found = setup_channels.parse(text)
        except SetupFormatError as exc:
            raise SetupFormatError(f".{file}: {exc}") from None
        if found is not None:
            parsed[file] = found
    return parsed


def _is_named(names: Sequence[str | None], pattern: str) -> bool:
    """A place has brackets, so only * and ? are special."""
    escaped = pattern.replace("[", "[[]")
    return any(fnmatchcase(name, escaped) for name in names if name is not None)


def _places(text: str) -> Mapping[str, Any]:
    return setup_places.places(text.encode()) if form_of(text) is XML else {}


def _setting_rows(
    saved: _Saved, patterns: Sequence[str] | None, version: str
) -> list[dict[str, Any]]:
    if any(file in saved.texts for file in WRITABLE_FILES):  # its inner nodes hold what it saves
        return []
    rows = []
    for file in own_files(saved.texts, lambda f: "<Channel Name=" in saved.texts[f]):
        text = saved.texts[file]
        settings = form_of(text).settings(text)
        for place, value in settings.items():
            if patterns is not None and not any(_is_named([place], p) for p in patterns):
                continue
            row: dict[str, Any] = {"file": file, "place": place, "value": value}
            titles = options_of(place, settings, version, saved.texts.get(DESCRIPTION_FILE, ""))
            if value in titles:
                row["option"] = titles[int(value)]
            if titles and patterns is not None:
                row["options"] = {str(number): title for number, title in titles.items()}
            note = write_note(place, settings)
            rows.append({**row, "writeNote": note} if note else row)
    return rows


def _add_write_notes(rows: Sequence[dict[str, Any]], saved: _Saved) -> None:
    places = {file: _places(saved.texts[file]) for file in {row["file"] for row in rows}}
    for row in rows:
        note = write_note(str(row.get("place")), places[row["file"]])
        if note is not None:
            row["writeNote"] = note


def _channels_answer(saved: _Saved, args: Mapping[str, Any]) -> dict[str, Any]:
    parsed = _parse_files(saved)
    inner_rows = _inner_rows(parsed)
    inner = _inner_name(args["target"])
    if inner is not None:
        inner_rows = [row for row in inner_rows if row["name"] == inner]
        if not inner_rows:
            raise SetupFormatError(f"the saved setup has no inner node named {inner!r}")
    patterns = args.get("names")

    def wanted(found: Channel | Unparsed) -> bool:
        return (inner is None or found.inner == inner) and (
            patterns is None or any(_is_named([found.name, found.place], p) for p in patterns)
        )

    named = [(f, c) for f, t in parsed.items() for c in t.channels if wanted(c)]
    unparsed = [
        {
            "file": f,
            "inner": u.inner,
            "name": u.name,
            "reason": u.reason,
            **({"place": u.place} if u.place else {}),
        }
        for f, t in parsed.items()
        for u in t.unparsed
        if wanted(u)
    ]
    version = str(args.get(VERSION_ARG) or "")
    settings = _setting_rows(saved, patterns, version) if args.get("settings", False) else []
    seen = [name for _, c in named for name in (c.name, c.place)]
    seen += [str(u["name"]) for u in unparsed] + [str(row["place"]) for row in settings]
    if args.get("animated_only", False):
        named = [(f, c) for f, c in named if c.keys]
    offset, limit = int(args.get("offset", 0)), int(args["limit"])
    rows, omitted = _rows_with_keys(
        named[offset : offset + limit], offset, args.get("keys", "none")
    )
    _add_write_notes(rows, saved)
    answer: dict[str, Any] = {
        "innerNodes": inner_rows,
        "total": len(named),
        "offset": offset,
        "shown": len(rows),
        "truncated": offset + len(rows) < len(named),
        "channels": rows,
        "unmatchedNames": [p for p in patterns or [] if not _is_named(seen, p)],
        "unparsed": unparsed,
        "files": list(saved.texts),
        "notText": saved.not_text,
    }
    if args.get("settings", False):
        answer.update(settings=settings[:MAX_SETTINGS], settingsTotal=len(settings))
    if answer["truncated"]:
        answer["nextOffset"] = offset + len(rows)
    return {**answer, "keysOmitted": omitted} if omitted else answer


def _point_rows(points: Sequence[setup_shapes.Point]) -> list[dict[str, Any]]:
    return [{"x": p[2], "y": p[3], "in": [p[0], p[1]], "out": [p[4], p[5]]} for p in points]


def _keyed_rows(mask: setup_shapes.Mask) -> dict[str, Any]:
    rows, omitted, room = [], [], MAX_POINTS
    for shape in mask.shapes:
        if len(shape.points) > room:
            omitted.append(shape.frame)
            continue
        room -= len(shape.points)
        points = _point_rows(shape.points)
        rows.append({"frame": shape.frame, "index": shape.index, "points": points})
    return {"shapes": rows, "shapesOmitted": omitted}


def _shape_answer(saved: _Saved, args: Mapping[str, Any]) -> dict[str, Any]:
    name = str(args["target"]["name"])
    files = [f for f, text in saved.texts.items() if setup_shapes.has_mask(text, name)]
    if len(files) != 1:
        raise SetupFormatError(
            f"{len(files)} files of the setup have the GMask {name!r}: {files}"
            if files
            else f"there is no GMask named {name!r} in the setup"
        )
    [file] = files
    mask = setup_shapes.read_mask(saved.texts[file], name)
    return {
        "inner": name,
        "file": file,
        "units": "setup",
        "frameSize": {"width": mask.frame_width, "height": mask.frame_height},
        "points": _point_rows(mask.current),
        "shapeFrames": [shape.frame for shape in mask.shapes],
        "gradient": [{"at": g.at, "width": g.width} for g in mask.gradient],
        "gradientFrames": list(mask.gradient_frames),
        "closed": mask.closed,
        "inverted": mask.inverted,
        "hasOffsets": mask.has_offsets,
        "otherSettings": dict(mask.other_settings),
        **(_keyed_rows(mask) if args.get("keyed_shapes", False) else {}),
        "notText": saved.not_text,
    }


def _shape_notes(answer: Mapping[str, Any]) -> list[str]:
    """What a mask made from the points alone would not have."""
    notes = []
    if answer["hasOffsets"]:
        notes.append("points and shapes are without the offsets this mask has on its points")
    if answer["points"] and not answer["closed"]:
        notes.append("the outline is open: action.write_shape writes a closed one")
    if answer["otherSettings"]:
        notes.append("the mask has settings that no op writes: see result.otherSettings")
    return notes


def _run(
    rt: Runtime, op: RegisteredOperation, op_args: dict[str, Any], *, group: str | None = None
) -> dict[str, Any]:
    answer_of = _shape_answer if op.name == SHAPE_OP else _channels_answer

    def finish(env: dict[str, Any], workdir: Path, started: float) -> dict[str, Any]:
        base = {key: env["result"][key] for key in ("node", "stable")}
        try:
            saved = _read_files(workdir)
        except OSError as exc:
            return failure(op, started, base, f"the saved setup could not be read ({exc})")
        if not saved.texts and not saved.not_text:
            return failure(op, started, base, "save_node_setup wrote no file")
        unread = f"not UTF-8 text, so not read: {saved.not_text}" if saved.not_text else ""
        if not saved.texts:
            return failure(op, started, base, unread, "PRECONDITION_UNMET")
        wants_titles = op_args.get("settings", False)
        version = running_version(rt.run_dir) if wants_titles else ""
        try:
            answer = answer_of(saved, {**op_args, VERSION_ARG: version})
        except SetupFormatError as exc:
            base["notText"] = saved.not_text
            message = f"{exc}; {unread}" if unread else str(exc)
            return failure(op, started, base, message, "PRECONDITION_UNMET")
        env["result"] = {**base, **answer}
        shape_notes = _shape_notes(answer) if op.name == SHAPE_OP else []
        notes = [*([unread] if unread else []), *shape_notes]
        if answer.get("unparsed"):
            count = len(answer["unparsed"])
            notes.append(f"{count} channel(s) could not be read: see result.unparsed")
        env["degraded"] = [*env.get("degraded", []), *notes]
        return env

    return run_saved_read(rt, op, {"target": op_args["target"]}, WORK_PREFIX, finish)


def _channel_params() -> tuple[OperationParam, ...]:
    return (
        OperationParam(
            name="target",
            type="selector",
            description=(
                "A 'node' selector for the whole node, or an 'action_node' selector for one "
                "inner node."
            ),
            required=True,
        ),
        OperationParam(
            name="names",
            type="array",
            item_type="string",
            description=(
                "Only these channels: names, places or patterns with * (upper and lower case "
                "differ), such as ['position/*', 'scaling/x']. Default: all."
            ),
        ),
        OperationParam(
            name="keys",
            type="string",
            enum=KEY_DETAILS,
            default="none",
            description="How much of the keyframes to return: 'none', 'values' or 'full'.",
        ),
        OperationParam(
            name="animated_only",
            type="boolean",
            default=False,
            description="Only the channels that have keys.",
        ),
        OperationParam(
            name="settings",
            type="boolean",
            default=False,
            description="Also the switches, menu entries and plain numbers (result.settings).",
        ),
        limit_param("Max channels to return."),
        offset_param(),
    )


def _shape_params() -> tuple[OperationParam, ...]:
    return (
        OperationParam(
            name="target",
            type="selector",
            description="An 'action_node' selector that names the GMask.",
            required=True,
        ),
        OperationParam(
            name="keyed_shapes",
            type="boolean",
            default=False,
            description="Also return the shape at each frame of result.shapeFrames.",
        ),
    )


def register(registry: Registry) -> None:
    requires = ("PyNode.save_node_setup", *NODE_REQUIRES)
    registry.register(
        OperationSpec(
            name=CHANNELS_OP,
            category="node",
            description=_CHANNELS_DESCRIPTION,
            effect="read",
            undo="none",
            params=_channel_params(),
            accepts=("node", "action_node"),
            to_python=_save_to_python,
            wrap=_run,
            requires=(*requires, "PyActionNode.nodes"),
        )
    )
    registry.register(
        OperationSpec(
            name=SHAPE_OP,
            category="action",
            description=_SHAPE_DESCRIPTION,
            effect="read",
            undo="none",
            params=_shape_params(),
            accepts=("action_node",),
            to_python=_save_to_python,
            wrap=_run,
            requires=(*requires, "PyActionNode.nodes"),
        )
    )
