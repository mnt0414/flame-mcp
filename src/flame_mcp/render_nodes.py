"""`nodes` of `render.plan` / `render.batch`: render only the named Write File / Render nodes.

`PyBatch.render` takes no node: it renders every Write File / Render node that is not bypassed. So
the others that would render are bypassed for the time of the render. The bypass, the render and
the way back are one call to Flame (`render_prelude._render_only`), so nothing gets in between, and
the old values are in the intent before that call. A node the caller named that is bypassed is
refused, not switched on.

Here: what stops such a render (`selection_problems`), the rows that say what became of each
temporary bypass (`temporaryBypass`: {name, pos, before, after, restored}; `restored` None = not
known), and `journal.revert` of a render group, which takes off the bypasses not seen to be back.
`leftOnByFlame` marks a bypass that Flame's own answer said is still on. Without it, a bypass that
is on now may be someone's, set after the render, so the revert takes it off only with force=true.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from flame_mcp import selectors
from flame_mcp.errors import as_error_code
from flame_mcp.journal import Index, IntentView, JournalLink, new_id
from flame_mcp.runtime import ServerContext
from flame_mcp.types import Refusal, ServerOpError, ServerResult

BYPASS_KEY: Final[str] = "temporaryBypass"
LEFT_ON: Final[str] = "leftOnByFlame"
SET_OP: Final[str] = "node.set_attributes"
NOT_NAMED: Final[str] = "not in nodes"

NOT_STARTED: Final[frozenset[str]] = frozenset(
    {
        "SELECTOR_EMPTY",
        "SELECTOR_AMBIGUOUS",
        "SELECTOR_TYPE",
        "PRECONDITION_UNMET",
        "MAIN_THREAD_UNAVAILABLE",
    }
)
"""An error of the Flame call that has no rows with it: it ended before the first bypass."""

UNKNOWN_END: Final[frozenset[str]] = frozenset({"TIMEOUT", "BRIDGE_LOST"})

Row = dict[str, Any]


def check_nodes_arg(args: Mapping[str, Any]) -> Refusal | None:
    """The refusals of `nodes` that need no Flame."""
    nodes = args.get("nodes")
    if nodes is None:
        return None
    if not nodes:
        return Refusal(
            "INVALID_ARGS",
            "nodes is empty: name at least one Write File / Render node, or leave nodes out to "
            "render every one that is not bypassed",
        )
    issues = [
        f"nodes[{i}]: {issue}"
        for i, node in enumerate(nodes)
        for issue in selectors.validate_selector(node, ("node",))
    ]
    return Refusal("INVALID_ARGS", "; ".join(issues)) if issues else None


def wanted_names(args: Mapping[str, Any]) -> list[list[Any]] | None:
    """What Flame resolves in the target group: [name, pos or None] per entry of `nodes`."""
    nodes = args.get("nodes")
    return None if nodes is None else [[n["name"], n.get("pos")] for n in nodes]


def other_group(args: Mapping[str, Any], batch: Any) -> str | None:
    """Why `nodes` is refused when an entry's `batch` is not the target group."""
    ident = batch if isinstance(batch, Mapping) else {}
    for i, node in enumerate(args.get("nodes") or []):
        given = node["batch"]
        key = "uid" if "uid" in given else "name"
        if given[key] != ident.get(key):
            return (
                f"nodes[{i}].batch is {given[key]!r}, not the target group "
                f"({ident.get('name')!r}, uid {ident.get('uid')!r})"
            )
    return None


def _place(row: Mapping[str, Any]) -> Row:
    return {"name": row.get("name"), "pos": row.get("pos")}


def selection_of(nodes: list[Row], digest: Any) -> Row:
    """`result.selection` of a plan: what renders, and what is bypassed meanwhile."""
    return {
        "render": [_place(n) for n in nodes if n["selected"]],
        "bypass": [_place(n) for n in nodes if not n["selected"] and n.get("bypass") is False],
        "outputsDigest": digest,
    }


def run_args(plan: Mapping[str, Any]) -> Row:
    """What the Flame side needs to render only the selection: the digest of the output nodes the
    plan saw, and which of them (by index) to bypass. No name is sent."""
    selection = plan.get("selection")
    if selection is None:
        return {}
    off = [i for i, n in enumerate(plan["nodes"]) if not n["selected"] and n.get("bypass") is False]
    return {"_only": {"digest": selection["outputsDigest"], "off": off}}


def _problem(code: str, row: Mapping[str, Any], message: str) -> Row:
    return {"code": code, "node": row.get("name"), "message": f"{row.get('name')!r}: {message}"}


def _can_be_named(row: Row, nodes: list[Row]) -> bool:
    name = row.get("name")
    if not isinstance(name, str) or not name.isascii():
        return False
    same = [n for n in nodes if n.get("name") == name and n.get("pos") == row.get("pos")]
    return len(same) == 1


def selection_problems(plan: Mapping[str, Any]) -> list[Row]:
    """What stops a render of the named nodes, beside what stops any render."""
    problems: list[Row] = []
    nodes = plan.get("nodes") or []
    for row in nodes:
        if not isinstance(row.get("bypass"), bool):
            problems.append(
                _problem(
                    "bypass_unreadable",
                    row,
                    "its bypass could not be read, so it could not be put back after the render",
                )
            )
        elif row["selected"] and row["bypass"]:
            problems.append(
                _problem(
                    "node_bypassed",
                    row,
                    "it is bypassed, and render.batch does not switch a node on: take the bypass "
                    "off (node.set_attributes) if it is meant to render",
                )
            )
        elif not row["selected"] and not row["bypass"] and not _can_be_named(row, nodes):
            problems.append(
                _problem(
                    "bypass_not_addressable",
                    row,
                    "it would be bypassed while the render runs, and if that failed to come off no "
                    "op could name the node: rename it (ASCII, and not the name and position of "
                    "another output node)",
                )
            )
        if row["selected"] and row.get("wiredInputs") is None:
            problems.append(
                _problem("wiring_unreadable", row, "its input wiring could not be read")
            )
        elif row["selected"] and row["wiredInputs"] == 0:
            problems.append(
                _problem("node_unwired", row, "it has no input connected (node.connect)")
            )
    return problems


def bypass_before(plan: Mapping[str, Any]) -> list[Row] | None:
    """The intent's `temporaryBypass`; None for a render without `nodes`."""
    selection = plan.get("selection")
    if selection is None:
        return None
    return [{**place, "before": False} for place in selection["bypass"]]


def bypass_after(before: list[Row], flame: Any, code: Any) -> list[Row]:
    """The rows as Flame left them: [] when it bypassed nothing (`code` is the error of the call),
    `restored` None when its answer does not say."""
    seen = flame.get(BYPASS_KEY) if isinstance(flame, Mapping) else None
    if isinstance(seen, list):
        return [{**row, LEFT_ON: True} if row.get("after") is True else row for row in seen]
    if code in NOT_STARTED:
        return []
    return [{**row, "after": None, "restored": None} for row in before]


def not_restored(rows: Any) -> list[Row]:
    return [row for row in rows or [] if row.get("restored") is not True]


def _node_selector(batch: Any, row: Mapping[str, Any]) -> Row:
    found: Row = {"kind": "node", "batch": batch, "name": row["name"]}
    return found if row.get("pos") is None else {**found, "pos": row["pos"]}


def with_put_back(batch: Any, rows: list[Row]) -> list[Row] | None:
    """`result.bypassNotRestored`: each node left bypassed, with the call that puts it back."""
    left = [
        {
            **row,
            "putBack": {
                "op": SET_OP,
                "args": {"target": _node_selector(batch, row), "values": {"bypass": False}},
            },
        }
        for row in not_restored(rows)
    ]
    return left or None


def left_note(rows: Any) -> str | None:
    names = [row.get("name") for row in not_restored(rows)]
    if not names:
        return None
    return (
        f"the bypass set for the render was not seen to be off again on {names!r} (temporaryBypass)"
    )


def _rows_now(before: list[Row], nodes: Any) -> list[Row]:
    """The rows against the group as it is now. A node is found by name and position."""
    rows = []
    for row in before:
        found = [
            n for n in nodes or [] if n.get("name") == row["name"] and n.get("pos") == row["pos"]
        ]
        now = found[0].get("bypass") if len(found) == 1 else None
        rows.append(
            {
                **row,
                "after": now,
                "restored": now is False if isinstance(now, bool) else None,
            }
        )
    return rows


def _intent_rows(view: IntentView) -> list[Row]:
    rows = view.intent.get("temporaryBypass")
    return rows if isinstance(rows, list) else []


def check_bypass(
    view: IntentView, *, polled: Mapping[str, Any] | None, nodes: Any
) -> list[Row] | None:
    """`journal.check`: the rows from the render's answer (`polled`), else from the group's nodes
    now (`nodes`, None = the group is not there). None for a render without `nodes`."""
    if BYPASS_KEY not in view.intent:
        return None
    before = _intent_rows(view)
    if polled is not None:
        return bypass_after(before, polled.get("flame"), polled.get("errorCode"))
    return _rows_now(before, nodes)


def revert_words(rows: Any) -> str:
    """What `journal.revert` does with the rows not seen to be back."""
    if all(row.get(LEFT_ON) for row in not_restored(rows)):
        return "journal.revert of this group takes it off"
    return (
        "Flame's answer does not say it, so someone may have set it after the render: ask the "
        "user, then journal.revert of this group with force=true takes it off"
    )


def _last_rows(index: Index, view: IntentView) -> list[Row]:
    """What is known last: an earlier revert, else the end of the render, else the intent."""
    records: tuple[Mapping[str, Any] | None, ...] = (
        index.group_meta.get(view.group),
        view.outcome or view.resolving_check(),
    )
    for record in records:
        rows = (record or {}).get(BYPASS_KEY)
        if isinstance(rows, list):
            return rows
    return _intent_rows(view)


def _refuse_unknown_setter(
    ctx: ServerContext, group: str, batch: Any, kept: list[Row], rows: list[Row]
) -> None:
    """Refuses when a bypass is on and nothing says that it is the render's. The rows are journaled,
    so that force=true leaves alone what was off at the refusal."""
    unknown = [row for row in rows if row["after"] is True and not row.get(LEFT_ON)]
    if not unknown:
        return
    names = [row["name"] for row in unknown]
    unsaved = ctx.journal.append_group(group, None, temporaryBypass=[*kept, *rows])
    note = "" if unsaved is None else f". What is off now could not be journaled ({unsaved})"
    raise ServerOpError(
        "PRECONDITION_UNMET",
        f"nothing was written: {names!r} are bypassed, but Flame's answer to the render was lost, "
        f"so the bypass may be the render's or someone's, set after it{note}",
        result={"group": group, "bypassNotRestored": with_put_back(batch, unknown)},
        hint="Ask the user about each node. force=true takes the bypass off all of them; to take "
        "it off some, use the calls in result.bypassNotRestored.",
    )


def revert_bypass(ctx: ServerContext, index: Index, group: str, force: bool) -> ServerResult | None:
    """`journal.revert` of a render group: takes off the bypasses of the render that were not
    seen to be off again; one that may be someone's only with `force`. None when there is none
    (the output itself cannot be undone). The caller holds the lock."""
    views = [v for v in index.groups[group] if not_restored(_last_rows(index, v))]
    if not views:
        return None
    view = views[0]
    if view.is_in_doubt():
        raise ServerOpError(
            "PRECONDITION_UNMET",
            f"group {group} has no outcome yet (state unknown): run journal.check first",
        )
    batch = view.intent.get("target") or {}
    env = ctx.do("render.plan", {"target": batch})
    if env.get("ok") is not True:
        raise ServerOpError(
            as_error_code(str(env.get("errorCode"))),
            f"nothing was written: the Batch group could not be read ({env.get('error')})",
        )
    if env["result"].get("rendering"):
        raise ServerOpError(
            "PRECONDITION_UNMET", "nothing was written: Flame is rendering for a render.batch"
        )
    known = _last_rows(index, view)
    rows = _rows_now(not_restored(known), env["result"]["nodes"])
    kept = [row for row in known if row.get("restored") is True]
    if not force:
        _refuse_unknown_setter(ctx, group, batch, kept, rows)
    return _put_back(ctx, group, batch, kept, rows)


def _write_back(
    ctx: ServerContext, batch: Any, rows: list[Row], link: JournalLink
) -> tuple[list[Row], str | None]:
    """The rows after writing, and the code of the first write that failed. After a write whose
    end is not known the rest is left alone (the server refuses writes until journal.check)."""
    after: list[Row] = []
    code: str | None = None
    for row in rows:
        if row["restored"]:
            after.append(row)
        elif row["after"] is None:
            error = "no single output node of that name is at that pos"
            after.append({**row, "error": error})
            code = code or "CONFLICT"
        elif code in UNKNOWN_END:
            after.append({**row, "error": "left alone: the write before it has no known end"})
        else:
            env = ctx.do(
                SET_OP,
                {"target": _node_selector(batch, row), "values": {"bypass": False}},
                link=link,
                precondition={"bypass": True},
            )
            if env.get("ok") is True:
                after.append({**row, "after": False, "restored": True, "written": True})
            else:
                after.append({**row, "error": env.get("error")})
                found = str(env.get("errorCode"))
                code = found if found in UNKNOWN_END else code or found
    return after, code


def _put_back(
    ctx: ServerContext, group: str, batch: Any, kept: list[Row], rows: list[Row]
) -> ServerResult | None:
    link = JournalLink(new_id("g"))
    after, code = _write_back(ctx, batch, rows, link)
    done = [row for row in after if row.get("written")]
    failed = not_restored(after)
    # so that a later revert leaves alone what was seen to be back
    unsaved = ctx.journal.append_group(group, None, temporaryBypass=[*kept, *after])
    if not done and not failed:
        return None
    result: Row = {
        "group": group,
        "bypassRestored": done,
        "bypassNotRestored": failed or None,
        "note": "only the bypass was put back: the files and clips of the render stay",
    }
    if unsaved is not None:
        result["note"] += (
            f". This could not be journaled ({unsaved}): do not revert this group again"
        )
    if failed:
        raise ServerOpError(
            as_error_code(code),
            f"the bypass of {[row['name'] for row in failed]!r} was not taken off "
            "(result.bypassNotRestored)",
            result=result,
            hint="After TIMEOUT or BRIDGE_LOST run journal.check first. Else find the nodes with "
            "node.list and set bypass to false with node.set_attributes.",
            affected=len(done),
            partial={"done": len(done), "failed": len(failed), "notRun": 0},
            journal={"group": link.group} if done or code in UNKNOWN_END else None,
        )
    return ServerResult(result=result, affected=len(done), journal={"group": link.group})
