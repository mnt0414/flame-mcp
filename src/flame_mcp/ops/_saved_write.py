"""The run of a write that edits a saved setup in the server: `node.write_channels`,
`action.write_shape`, `action.set_hidden` and `action.set_inverted`.

It is two calls to Flame (`CheckpointSpec.run`): Flame saves the setup, the server edits the file,
`setup_swap_prelude` loads the edited copy, unless the node changed in between, and saves it again
to be read back. An op gives the three things that are its own as a `SavedWrite`."""

from __future__ import annotations

import shutil
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from flame_mcp import execution, selectors, setup_write_xml
from flame_mcp.errors import as_error_code
from flame_mcp.ops._common import build_source, raise_on_error_src
from flame_mcp.registry import RegisteredOperation
from flame_mcp.saved_read import (
    BASE_ARG,
    DIR_ARG,
    SAVE_TIMEOUT_S,
    SAVED_BASE,
    failure,
    run_saved_read,
)
from flame_mcp.setup_channels import SetupFormatError
from flame_mcp.setup_compare import SAVE_NOISE, compare_file
from flame_mcp.setup_swap_prelude import SHADER_SUFFIX
from flame_mcp.setup_write import outside_channels
from flame_mcp.setup_write_xml import (
    OFX_NODE,
    OFX_PARAMETERS,
    RENDER_FILES,
    RENDER_NODE,
    own_files,
)
from flame_mcp.types import PHASE_ARG, Refusal

if TYPE_CHECKING:
    from flame_mcp.runtime import ServerContext

WORK_PREFIX: Final[str] = "wr"
PHASE_SAVE: Final[str] = "save"
LOADER_ARG: Final[str] = "_loader"
DESCRIPTION_FILE: Final[str] = "xml"
"""The description of a Matchbox shader beside its setup."""
DESCRIPTION_ARG: Final[str] = "_description"
"""Reserved args key: its text, for `SavedWrite.edit`."""
FILE_ARG: Final[str] = "_file"
"""Reserved args key: the extension of the file being edited, for `SavedWrite.edit`."""
WRITABLE_FILES: Final[tuple[str, ...]] = ("mask", "action")
"""The setup files that hold the inner nodes: a GMask Tracer's and an Action's. The node loads
`<file>_node`, which reads the one next to it."""
CONFLICT_HINT: Final[str] = (
    "Somebody changed the node in Flame. Read it again and repeat the call if it is still wanted. "
    "When this was a step of a plan, reverting the plan also takes back that change."
)
MAX_OTHERS_LISTED: Final[int] = 20
LINE_TWINS: Final[Mapping[str, str]] = {
    "correct_node": "correct",
    "cw_node": "cw",
    "resize_node": "resize",
}
"""The file that repeats what the node's own file holds, in the line form."""
NOT_TAKEN: Final[Mapping[str, str]] = {
    "blend_node": "Flame does not take the values of a Matte Blend or Colour Blend from a setup "
    "loaded on the node: it adds an empty layer instead. They can only be read"
}
"""The files that a load does not read back as they are. Even an unchanged setup adds
the layer; a setup of the whole Batch is taken. Measured on 2025.2.4, the layer that a Matte Blend
gets on 2026.2.3 too."""
REQUIRES: Final[tuple[str, ...]] = (
    "PyNode.save_node_setup",
    "PyNode.load_node_setup",
    "PyActionNode.nodes",
)

Args = Mapping[str, Any]


class Refused(Exception):
    """The edit cannot be made; nothing was loaded."""

    def __init__(self, message: str, **result: Any) -> None:
        super().__init__(message)
        self.result = result


@dataclass(frozen=True)
class Judgement:
    result: dict[str, Any]
    """What the op answers about what it wrote."""
    mismatched: dict[str, str]
    """What was asked for -> how the read-back differs from it. Not empty: the call failed."""
    others: list[str]
    """The channels that were not asked for and differ."""
    notes: tuple[str, ...] = ()
    """What the caller should know of a write that worked (`degraded`)."""


@dataclass(frozen=True)
class Edited:
    text: str
    state: Any
    """What the op read while it made the edit and needs again to judge it."""


@dataclass(frozen=True)
class SavedWrite:
    op_name: str
    edit: Callable[[str, Args], Edited]
    """`(text of the saved file, args)`. Raises `Refused` or `SetupFormatError`."""
    judge: Callable[[Edited, str, Args], Judgement]
    """`(what edit answered, text read back, args)`."""
    outside: Callable[[str, Args], str]
    """The part of the text in which nothing was asked to change and `others` does not look."""

    def check(self, ctx: ServerContext, args: Args) -> Refusal | None:
        """Make the edit once and throw it away, before the group is checkpointed."""
        op = ctx.registry.get(self.op_name)
        assert op is not None

        def finish(env: dict[str, Any], workdir: Path, started: float) -> dict[str, Any]:
            try:
                self._edited(workdir, args)
            except Refused as exc:
                return failure(op, started, exc.result, str(exc), "PRECONDITION_UNMET")
            except OSError as exc:
                return failure(op, started, None, f"the saved setup could not be read ({exc})")
            return env

        env = run_saved_read(ctx, op, _save_args(args), WORK_PREFIX, finish)
        return check_refusal(env)

    def run(self, ctx: ServerContext, op: RegisteredOperation, args: Args) -> dict[str, Any]:
        saved = False

        def finish(_env: dict[str, Any], workdir: Path, started: float) -> dict[str, Any]:
            nonlocal saved
            saved = True
            return self.load_edited(ctx, op, args, workdir, started)

        env = run_saved_read(ctx, op, _save_args(args), WORK_PREFIX, finish)
        return env if saved else _not_written(env)

    def _edited(self, workdir: Path, args: Args) -> tuple[str, Edited]:
        """(the extension of the file, its edit)."""
        file = writable_file(workdir, args["target"], args.get("file"))
        try:
            has_one = (workdir / f"{SAVED_BASE}.{DESCRIPTION_FILE}").is_file()
            description = _read(workdir, DESCRIPTION_FILE) if has_one else ""
            added = {DESCRIPTION_ARG: description, FILE_ARG: file}
            return file, self.edit(_read(workdir, file), {**args, **added})
        except UnicodeDecodeError:
            what = f"the .{file} file, or the description beside it, is not UTF-8 text"
            raise Refused(what) from None
        except SetupFormatError as exc:
            raise Refused(str(exc)) from None

    def load_edited(
        self,
        ctx: ServerContext,
        op: RegisteredOperation,
        args: Args,
        workdir: Path,
        started: float,
    ) -> dict[str, Any]:
        try:
            file, edited = self._edited(workdir, args)
            _write_edited(workdir, file, edited.text)
        except Refused as exc:
            result = {**exc.result, "ran": False}
            return failure(op, started, result, f"nothing was written: {exc}", "PRECONDITION_UNMET")
        except OSError as exc:
            message = f"nothing was written: the edited setup could not be prepared ({exc})"
            return failure(op, started, {"ran": False}, message)
        load = {
            "target": args["target"],
            DIR_ARG: str(workdir),
            BASE_ARG: SAVED_BASE,
            LOADER_ARG: _loader(workdir, file),
        }
        env = execution.run_op(op, load, run_dir=ctx.run_dir, timeout_s=SAVE_TIMEOUT_S)
        if env.get("errorCode") == "CONFLICT":
            env["hint"] = CONFLICT_HINT
        if env.get("ok") is not True:
            return env
        try:
            return self._judged(op, env, workdir, (file, edited), args)
        except (OSError, UnicodeDecodeError, SetupFormatError) as exc:
            message = f"the setup was loaded, but the read-back could not be read ({exc})"
            return failure(op, started, env["result"], message)

    def _judged(
        self,
        op: RegisteredOperation,
        env: dict[str, Any],
        workdir: Path,
        edit: tuple[str, Edited],
        args: Args,
    ) -> dict[str, Any]:
        file, edited = edit
        inner = inner_name(args["target"])
        found = self.judge(edited, _read(workdir / "after", file), args)
        twin = LINE_TWINS.get(file)
        skipped = [twin] if twin is not None and _wrote_a_setting(workdir, file) else []
        files = _other_files(
            workdir,
            file,
            lambda text: self.outside(text, args),
            [f"{SAVED_BASE}.{name}" for name in skipped],
        )
        for key in ("error", "errorCode"):
            env["result"].pop(key, None)
        env["result"].update(
            **({} if inner is None else {"inner": inner}),
            file=file,
            **found.result,
            mismatched=found.mismatched,
            otherDifferences=found.others[:MAX_OTHERS_LISTED],
            otherDifferenceCount=len(found.others),
            otherFilesChanged=files,
            **({"otherFilesNotCompared": skipped} if skipped else {}),
        )
        notes = list(found.notes)
        if found.others or files:
            notes.append(
                f"the setup read back differs outside what was asked for: {len(found.others)} "
                f"channel(s) (result.otherDifferences), files {[entry['file'] for entry in files]} "
                "(result.otherFilesChanged)"
            )
        if notes:
            env["degraded"] = [*env.get("degraded", []), *notes]
        if found.mismatched:
            why = "; ".join(f"{name}: {text}" for name, text in found.mismatched.items())
            failed = failure(op, 0.0, env["result"], f"loaded, but not as asked: {why}")
            failed.update(durationMs=env.get("durationMs"), degraded=env.get("degraded", []))
            return failed
        return env


def check_refusal(env: Mapping[str, Any]) -> Refusal | None:
    """The refusal of a write whose check, a saved read, ended in `env`; None when it passed."""
    if env.get("ok") is True:
        return None
    raw = env.get("result")
    found = {k: v for k, v in raw.items() if k != "error"} if isinstance(raw, dict) else {}
    return Refusal(
        as_error_code(str(env.get("errorCode"))),
        f"nothing was run: {env.get('error')}",
        hint=env.get("hint"),
        result={**found, "ran": False},
    )


def to_python(args: Args) -> str:
    """The save (`PHASE_SAVE`) or the load of the edited copy."""
    resolve = selectors.resolve_code(args["target"], "target")
    node = "target__node__batch, target__node"
    if inner_name(args["target"]) is None:
        node = "target__batch, target"
    where = f"{args.get(DIR_ARG)!r}, {args.get(BASE_ARG)!r}"
    if args.get(PHASE_ARG) == PHASE_SAVE:
        return build_source(
            resolve,
            f"_result = _node_save_for_read({node}, {where})",
            raise_on_error_src("FLAME_API_ERROR"),
            "_affected = 0",
        )
    return build_source(
        resolve,
        f"_result = _sw_load_edited({node}, {where}, {args.get(LOADER_ARG)!r}, {SAVE_NOISE!r})",
        raise_on_error_src(),
        "_affected = 1",
    )


def inner_name(target: Mapping[str, Any]) -> str | None:
    """The inner node an 'action_node' selector names; None for a 'node' selector."""
    return str(target["name"]) if target["kind"] == "action_node" else None


def _save_args(args: Args) -> dict[str, Any]:
    return {"target": args["target"], PHASE_ARG: PHASE_SAVE}


def _bytes(directory: Path, file: str) -> bytes:
    return (directory / f"{SAVED_BASE}.{file}").read_bytes()


def _read(directory: Path, file: str) -> str:
    return _bytes(directory, file).decode("utf-8")


def _loader(workdir: Path, file: str) -> str:
    """The file to load for the edited one to be read."""
    if file in RENDER_FILES and (workdir / f"{SAVED_BASE}.{RENDER_NODE}").is_file():
        return RENDER_NODE
    if file == OFX_PARAMETERS:
        return OFX_NODE
    return f"{file}_node" if file in WRITABLE_FILES else file


def writable_file(workdir: Path, target: Mapping[str, Any], asked: str | None) -> str:
    """The extension of the file with the channels: the inner nodes' or the node's own. `asked` is
    the one the caller chose."""
    files = [p.name.removeprefix(f"{SAVED_BASE}.") for p in workdir.iterdir() if p.is_file()]
    saved = [f".{file}" for file in sorted(files)]
    inner = [file for file in WRITABLE_FILES if file in files]
    if inner_name(target) is not None:
        if len(inner) == 1:
            return inner[0]
        what = "only the inner nodes of an Action or GMask Tracer node can be written"
        raise Refused(what, savedFiles=saved)
    if inner:
        what = "give an 'action_node' selector: the channels of this node belong to its inner nodes"
        raise Refused(what, savedFiles=saved)
    own = own_files(files, lambda f: b"<Channel Name=" in _bytes(workdir, f))
    if asked is not None and asked not in own:
        raise Refused(f"no file {asked!r} of this node can be written", files=own)
    refused = next((NOT_TAKEN[name] for name in own if name in NOT_TAKEN), None)
    if refused is not None:
        raise Refused(refused, savedFiles=saved)
    if RENDER_NODE in own:
        if asked is None:
            raise Refused(f"a Render saves several files: give `file`, one of {own}", files=own)
        return asked
    if len(own) != 1:
        raise Refused(
            f"{len(own)} files of the setup hold what the node saves, not one", savedFiles=saved
        )
    return own[0]


def _write_edited(workdir: Path, file: str, text: str) -> None:
    """`edited/` with every file of the save, the edited one replaced, and the two directories
    Flame saves into."""
    saved = [p for p in workdir.iterdir() if p.is_file()]
    for name in ("edited", "now", "after"):
        (workdir / name).mkdir(mode=0o700)
    for path in saved:
        shutil.copy2(path, workdir / "edited" / path.name)
    (workdir / "edited" / f"{SAVED_BASE}.{file}").write_bytes(text.encode("utf-8"))


def _wrote_a_setting(workdir: Path, file: str) -> bool:
    """The edit changed more than channels, so the line form of the file must change too."""
    before, after = (
        setup_write_xml.outside(_read(directory, file), [])
        for directory in (workdir, workdir / "edited")
    )
    return before != after


def _other_files(
    workdir: Path, file: str, outside: Callable[[str], str], skipped: Collection[str]
) -> list[dict[str, Any]]:
    """The files that Flame saved after the load with another content than was loaded, each with the
    lines that differ; `file` itself only for the part `outside` keeps."""
    twin = f"{SAVED_BASE}.{LINE_TWINS[file]}" if file in LINE_TWINS else None
    names = {
        p.name
        for side in ("edited", "after")
        for p in (workdir / side).iterdir()
        if p.suffix != SHADER_SUFFIX and p.name not in skipped
    }
    kept: dict[str, Callable[[str], str]] = {f"{SAVED_BASE}.{file}": outside}
    if twin is not None:
        kept[twin] = outside_channels
    entries = []
    for name in sorted(names):
        one, two = workdir / "edited" / name, workdir / "after" / name
        entry, _cut = compare_file(
            name.removeprefix(SAVED_BASE + "."),
            one if one.is_file() else None,
            two if two.is_file() else None,
            kept.get(name, str),
        )
        if entry is not None:
            entries.append(entry)
    return entries


def _not_written(env: dict[str, Any]) -> dict[str, Any]:
    """The envelope of a run that ended at its first save."""
    raw = env.get("result")
    env["result"] = {**(raw if isinstance(raw, dict) else {}), "ran": False}
    env["error"] = f"nothing was written: the setup could not be saved ({env.get('error')})"
    return env
