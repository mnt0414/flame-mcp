"""Puts back the colour of a segment that a replacement cleared (`CheckpointSpec.follow_up` of
`segment.replace` and `timeline.overwrite`).

The op's Flame code only reads the colour before and after (`segment_colour_prelude`)
and says in `result.colour.cleared` whether it went. The write is a Flame call of its own, under
the op's checkpoint and journal entry: the fingerprint does not see attributes, so
`journal.revert` of the op still applies, and its restore brings the old colour with it.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Final

from flame_mcp import execution
from flame_mcp.journaled_write import UNKNOWN_END_CODES
from flame_mcp.policy import deny_operation

if TYPE_CHECKING:
    from flame_mcp.runtime import ServerContext

SET_OP: Final[str] = "segment.set_attributes"
UNREAD_NOTE: Final[str] = (
    "the segment's colour could not be read before and after, so whether it was cleared is not "
    "known (result.colour)"
)


def _values(colour: Mapping[str, Any]) -> dict[str, Any]:
    """The label when Flame can be sent it (ASCII only), else the RGB."""
    label = colour.get("label")
    if label and (label.isascii() or not colour["rgb"]):
        return {"colour_label": label}
    return {"colour": colour["rgb"]}


def _target(result: Mapping[str, Any]) -> dict[str, Any]:
    """The segment by its record_in. Without `expect_source_name`: a name that is not ASCII cannot
    be sent to Flame."""
    position = result.get("position") or result["placed"]
    selector = position["selector"]
    return {key: value for key, value in selector.items() if key != "expect_source_name"}


def _with_note(env: Mapping[str, Any], note: str) -> dict[str, Any]:
    return {**env, "degraded": [*(env.get("degraded") or []), note]}


def _with_colour(env: Mapping[str, Any], **changes: Any) -> dict[str, Any]:
    result = env["result"]
    return {**env, "result": {**result, "colour": {**result["colour"], **changes}}}


def put_back(ctx: ServerContext, env: dict[str, Any]) -> dict[str, Any]:
    """`env` (the envelope of the replacement) after the colour was written back, if it has to be.
    A write that fails leaves the replacement ok, with a `degraded` note and the call that puts
    the colour back; one that got no answer makes the whole call end as unknown."""
    result = env.get("result")
    colour = result.get("colour") if isinstance(result, dict) else None
    if env.get("ok") is not True or not isinstance(result, dict) or not isinstance(colour, dict):
        return env
    if colour["cleared"] is None:
        return _with_note(env, UNREAD_NOTE)
    if colour["cleared"] is not True:
        return env
    values = _values(colour["before"])
    args = {"target": _target(result), "values": values}
    op = ctx.registry.get(SET_OP)
    assert op is not None
    denial = deny_operation(op, ctx.policy)
    if denial is not None:
        return _failed(env, args, denial.message)
    now = {"colour_label": colour["after"]["label"], "colour": colour["after"]["rgb"]}
    expected = {key: now[key] for key in values}
    written = execution.run_op(op, {**args, "_expected": expected}, run_dir=ctx.run_dir)
    env = {**env, "durationMs": (env.get("durationMs") or 0) + (written.get("durationMs") or 0)}
    if written.get("errorCode") in UNKNOWN_END_CODES:
        return _unknown(env, args, written)
    if written.get("ok") is not True:
        return _failed(env, args, str(written.get("error")))
    return _with_colour(env, restored=True)


def _put_back_call(args: Mapping[str, Any]) -> dict[str, Any]:
    return {"op": SET_OP, "args": dict(args)}


def _failed(env: Mapping[str, Any], args: Mapping[str, Any], why: str) -> dict[str, Any]:
    """The note says how to put the colour back before it says why: a plan cuts a note short and
    leaves `putBack` out of a step's brief."""
    marked = _with_colour(env, restored=False, putBack=_put_back_call(args))
    return _with_note(
        marked,
        f"the segment's colour is gone: {SET_OP} {json.dumps(args['values'])} on the segment at "
        f"record_in {args['target']['record_in']} puts it back (result.colour.putBack). {why}",
    )


def _unknown(
    env: Mapping[str, Any], args: Mapping[str, Any], written: Mapping[str, Any]
) -> dict[str, Any]:
    """The replacement's envelope, ended by the write that got no answer."""
    ended = {
        key: written.get(key)
        for key in ("errorCode", "pending", "traceback", "context", "crash", "timeoutPhase")
    }
    return {
        **_with_colour(env, putBack=_put_back_call(args)),
        **ended,
        "ok": False,
        "retryable": False,
        "error": "the replacement was made, but whether the colour it cleared was written back is "
        f"not known: {written.get('error')}",
        "hint": "Do not repeat the replacement. Run journal.check, read the segment's colour, and "
        "call result.colour.putBack if it is still gone.",
        **{
            k: [*(env.get(k) or []), *(written.get(k) or [])]
            for k in ("degraded", "notices", "logs")
        },
    }
