"""Tests for the generic attribute ops (`*.get_attributes` / `*.set_attributes`).

Run the generated code against the fake tree in `fake_media_tree` (no bridge).

The failure modes the doubles below stand in for (measured on Flame 2025.2.4): an enumerated
attribute whose invalid value would raise `RuntimeError('This is not an option')`
(checked BEFORE the write), a numeric attribute with a `(min, max)` range, a write
that raises nothing but does not stick (PySegment.dynamic_*), and a PyAttribute
wrapper that is stale after a write (so the read-back must go through a freshly
fetched `getattr(obj, key)`)."""

from __future__ import annotations

import json
from typing import Any, ClassVar

import pytest

from conftest import make_registry
from fake_media_tree import (
    FakeAttr,
    FakeFlame,
    PyActionNode,
    PyBatch,
    PyClip,
    PyCoNode,
    PyDesktop,
    PyNode,
    PyReel,
    PyReelGroup,
    PyResolution,
    PySegment,
    build_default_tree,
)
from flame_mcp import envelope as envelope_mod
from flame_mcp.ops._attributes import register_attribute_ops
from flame_mcp.opschema import validate_op_args
from flame_mcp.registry import RegistrationError, Registry
from flame_mcp.transport import BridgeResult
from flame_mcp.types import Category
from op_test_helpers import run_op

BLEND = ("Flame", "Photoshop", "Gimp")


class SpyAttr(FakeAttr):
    """Records every set_value call (a rejected value must never reach it)."""

    def __init__(self, value: Any, values: tuple[Any, ...] | None = None) -> None:
        super().__init__(value, values)
        self.set_calls: list[Any] = []

    def set_value(self, value: Any) -> None:
        self.set_calls.append(value)
        super().set_value(value)


class NoopAttr(SpyAttr):
    def set_value(self, value: Any) -> None:
        self.set_calls.append(value)  # accepted, ignored: no exception, no effect


class ClampAttr(SpyAttr):
    """Stores a rounded value, like an attribute that quantises on write."""

    def __init__(self, value: Any, values: tuple[Any, ...] | None, ndigits: int) -> None:
        super().__init__(value, values)
        self._ndigits = ndigits

    def set_value(self, value: Any) -> None:
        self.set_calls.append(value)
        self._value = round(value, self._ndigits)


class RaisingAttr(SpyAttr):
    def set_value(self, value: Any) -> None:
        self.set_calls.append(value)
        raise RuntimeError("This is not an option")


for _cls in (SpyAttr, NoopAttr, ClampAttr, RaisingAttr):
    _cls.__name__ = "PyAttribute"


class _View:
    """One freshly fetched wrapper over a shared store."""

    def __init__(self, store: dict[str, Any], mode: str) -> None:
        self._store = store
        self._mode = mode
        self._snapshot = store["v"]
        self._local: Any = None
        self._local_set = False
        self.values = None

    def get_value(self) -> Any:
        if self._mode == "stale-after-write":  # real write, but this wrapper never refreshes
            return self._snapshot
        if self._local_set:  # "phantom": this wrapper claims the write, the store never got it
            return self._local
        return self._store["v"]

    def set_value(self, value: Any) -> None:
        if self._mode == "stale-after-write":
            self._store["v"] = value
        else:
            self._local, self._local_set = value, True


_View.__name__ = "PyAttribute"


class _FreshViewNode(PyNode):
    """`getattr(node, 'dynamic_name')` builds a NEW wrapper every time, like Flame."""

    def __init__(self, mode: str) -> None:
        super().__init__("comp1", "Comp")
        self._store = {"v": "before"}
        self._mode = mode
        self.attributes.append("dynamic_name")

    @property
    def dynamic_name(self) -> _View:
        return _View(self._store, self._mode)


class _FakePyTime:
    def __init__(self, timecode: str, frame: int) -> None:
        self.timecode = timecode
        self.frame = frame


_FakePyTime.__name__ = "PyTime"


def call(registry: Registry, op: str, args: dict[str, Any], flame: Any) -> dict[str, Any]:
    """Validate like flame_do does, then run: the arguments must be a legal call."""
    result = validate_op_args(registry.get(op), args)  # type: ignore[arg-type]
    assert result.ok, result.issues
    return run_op(registry, op, args, flame)


def add_attr(obj: Any, key: str, attr: FakeAttr) -> None:
    setattr(obj, key, attr)
    obj.attributes.append(key)


def set_call(
    registry: Registry, op: str, target: dict[str, Any], values: dict[str, Any], flame: Any
) -> dict[str, Any]:
    return call(registry, op, {"target": target, "values": values}, flame)


def to_envelope(registry: Registry, op_name: str, args: dict[str, Any], raw: dict[str, Any]) -> Any:
    op = registry.get(op_name)
    assert op is not None
    br = BridgeResult(
        ok=True,
        result=raw,
        error_code=None,
        error=None,
        traceback=None,
        queued_ms=0,
        run_ms=0,
        timeout_phase=None,
        pending_handle=None,
        app_log=(),
        app_log_note=None,
        crash=None,
        inflight_path=None,
        duration_ms=1,
    )
    return envelope_mod.from_bridge_result(op, br)


def make_batch_world() -> tuple[FakeFlame, dict[str, Any]]:
    comp = PyNode("comp1", "Comp", extra={"blend_type": SpyAttr("Flame", BLEND)})
    comp.pos_x = SpyAttr(0.0, (-100000.0, 100000.0))
    expo = PyNode(
        "exposure1", "Exposure", extra={"exposure_red": SpyAttr(0.0, (-10000.0, 10000.0))}
    )
    blur = PyNode("blur1", "Blur")
    action = PyActionNode("action1", [PyCoNode("axis1"), PyCoNode("Default")])
    bg1 = PyBatch("BG1", "uid-b1", nodes=[blur, comp, expo, action])
    bg2 = PyBatch("BG2", "uid-b2", nodes=[PyNode("blur1", "Blur")])
    reel = PyReel("Reel 1", "uid-reel", "/wt/RG/Reel 1", children=[PyClip("c1", "/wt/c1")])
    reel_group = PyReelGroup("RG", "/wt/RG", reels=[reel])
    desktop = PyDesktop(batch_groups=[bg1, bg2], reel_groups=[reel_group], current_batch_group=bg2)
    flame, _handles = build_default_tree()
    flame.projects.current_project.current_workspace.desktop = desktop
    return flame, {
        "bg1": bg1,
        "bg2": bg2,
        "comp": comp,
        "expo": expo,
        "blur": blur,
        "action": action,
        "reel": reel,
        "reel_group": reel_group,
    }


BG1 = {"kind": "batch", "name": "BG1"}
COMP = {"kind": "node", "batch": BG1, "name": "comp1"}
EXPO = {"kind": "node", "batch": BG1, "name": "exposure1"}


def test_get_attributes_returns_every_listed_attribute() -> None:
    registry = make_registry()
    flame, _h = make_batch_world()
    result = call(registry, "node.get_attributes", {"target": COMP}, flame)
    assert result["opError"] is None
    value = result["value"]
    assert value["type"] == "PyNode"
    assert set(value["attributes"]) == {"name", "type", "pos_x", "pos_y", "bypass", "blend_type"}
    assert value["attributes"]["blend_type"] == {"value": "Flame"}
    assert value["attributes"]["bypass"] == {"value": False}


def test_get_attributes_include_values_adds_candidates_and_ranges() -> None:
    registry = make_registry()
    flame, _h = make_batch_world()
    result = call(
        registry,
        "node.get_attributes",
        {"target": COMP, "keys": ["blend_type", "pos_x", "name"], "include_values": True},
        flame,
    )
    attrs = result["value"]["attributes"]
    assert attrs["blend_type"] == {"value": "Flame", "values": ["Flame", "Photoshop", "Gimp"]}
    assert attrs["pos_x"]["values"] == [-100000.0, 100000.0]
    assert attrs["name"] == {"value": "comp1", "values": None}


def test_get_attributes_unknown_key_is_a_per_key_error_not_a_failure() -> None:
    registry = make_registry()
    flame, _h = make_batch_world()
    result = call(
        registry, "node.get_attributes", {"target": COMP, "keys": ["blend_type", "nope"]}, flame
    )
    assert result["opError"] is None
    assert result["value"]["attributes"]["blend_type"] == {"value": "Flame"}
    assert "error" in result["value"]["attributes"]["nope"]


def test_get_attributes_tuple_and_pytime_values_are_json_safe() -> None:
    registry = make_registry()
    flame, h = make_batch_world()
    add_attr(h["comp"], "colour", FakeAttr((0.1, 0.2, 0.3)))
    add_attr(h["comp"], "start", FakeAttr(_FakePyTime("00:00:01+00", 24)))
    result = call(
        registry, "node.get_attributes", {"target": COMP, "keys": ["colour", "start"]}, flame
    )
    attrs = result["value"]["attributes"]
    assert attrs["colour"] == {"value": [0.1, 0.2, 0.3]}
    assert attrs["start"] == {"value": {"timecode": "00:00:01+00", "frame": 24}}


def test_set_enumerated_value_reads_back_and_revert_restores_it() -> None:
    registry = make_registry()
    flame, h = make_batch_world()
    result = set_call(registry, "node.set_attributes", COMP, {"blend_type": "Photoshop"}, flame)
    assert result["opError"] is None
    value = result["value"]
    assert value["before"] == {"blend_type": "Flame"}
    assert value["after"] == {"blend_type": "Photoshop"}
    assert value["applied"] == ["blend_type"]
    assert value["failed"] == {}
    assert h["comp"].blend_type.get_value() == "Photoshop"
    assert result["partial"] is None
    assert result["affected"] == 1
    assert value["revert"] == {
        "op": "node.set_attributes",
        "args": {
            "target": {
                "kind": "node",
                "batch": {"kind": "batch", "uid": "uid-b1"},
                "name": "comp1",
            },
            "values": {"blend_type": "Flame"},
        },
    }

    back = call(registry, value["revert"]["op"], value["revert"]["args"], flame)
    assert back["opError"] is None
    assert h["comp"].blend_type.get_value() == "Flame"


def test_set_numeric_value_within_range_and_tolerance() -> None:
    registry = make_registry()
    flame, h = make_batch_world()
    add_attr(h["expo"], "gain", ClampAttr(0.0, (-10.0, 10.0), ndigits=9))
    result = set_call(registry, "node.set_attributes", EXPO, {"gain": 0.1234567891}, flame)
    assert result["opError"] is None, result["opError"]
    assert result["value"]["applied"] == ["gain"]


def test_set_multiple_keys_writes_in_order_and_reports_each() -> None:
    registry = make_registry()
    flame, h = make_batch_world()
    result = set_call(
        registry,
        "node.set_attributes",
        COMP,
        {"blend_type": "Gimp", "pos_x": 100.0, "bypass": True},
        flame,
    )
    assert result["opError"] is None
    assert result["value"]["applied"] == ["blend_type", "pos_x", "bypass"]
    assert h["comp"].pos_x.get_value() == 100.0
    assert h["comp"].bypass.get_value() is True
    assert result["value"]["revert"]["args"]["values"] == {
        "blend_type": "Flame",
        "pos_x": 0.0,
        "bypass": False,
    }


def test_set_to_the_current_value_succeeds_with_no_revert() -> None:
    registry = make_registry()
    flame, _h = make_batch_world()
    result = set_call(registry, "node.set_attributes", COMP, {"blend_type": "Flame"}, flame)
    assert result["opError"] is None
    assert result["value"]["applied"] == ["blend_type"]
    assert result["value"]["revert"] is None


def test_set_tuple_attribute_accepts_a_list_and_reverts_as_a_list() -> None:
    registry = make_registry()
    flame, h = make_batch_world()
    add_attr(h["comp"], "colour", SpyAttr((0.1, 0.2, 0.3)))
    result = set_call(registry, "node.set_attributes", COMP, {"colour": [0.5, 0.6, 0.7]}, flame)
    assert result["opError"] is None, result["opError"]
    assert h["comp"].colour.get_value() == (0.5, 0.6, 0.7)
    assert h["comp"].colour.set_calls == [(0.5, 0.6, 0.7)]  # converted to a tuple
    assert result["value"]["revert"]["args"]["values"] == {"colour": [0.1, 0.2, 0.3]}
    back = call(registry, "node.set_attributes", result["value"]["revert"]["args"], flame)
    assert back["opError"] is None
    assert h["comp"].colour.get_value() == (0.1, 0.2, 0.3)


def test_value_outside_the_enumeration_is_rejected_and_never_set() -> None:
    registry = make_registry()
    flame, h = make_batch_world()
    result = set_call(registry, "node.set_attributes", COMP, {"blend_type": "NoSuchMode"}, flame)
    assert result["opErrorCode"] == "INVALID_ARGS"
    assert h["comp"].blend_type.set_calls == []
    assert h["comp"].blend_type.get_value() == "Flame"
    failed = result["value"]["failed"]
    assert "not one of" in failed["blend_type"] and failed["blend_type"].startswith("rejected")
    assert result["value"]["applied"] == []
    assert result["value"]["revert"] is None
    assert result["partial"] == {"applied": 0, "failed": 1}
    assert result["affected"] == 0


@pytest.mark.parametrize("bad", [10000.5, -10001.0])
def test_numeric_value_outside_the_range_is_rejected_and_never_set(bad: float) -> None:
    registry = make_registry()
    flame, h = make_batch_world()
    result = set_call(registry, "node.set_attributes", EXPO, {"exposure_red": bad}, flame)
    assert result["opErrorCode"] == "INVALID_ARGS"
    assert h["expo"].exposure_red.set_calls == []
    assert "outside the range" in result["value"]["failed"]["exposure_red"]


def test_range_boundaries_are_inclusive() -> None:
    registry = make_registry()
    flame, _h = make_batch_world()
    for edge in (10000.0, -10000.0):
        result = set_call(registry, "node.set_attributes", EXPO, {"exposure_red": edge}, flame)
        assert result["opError"] is None, edge


def test_unknown_attribute_is_rejected() -> None:
    registry = make_registry()
    flame, _h = make_batch_world()
    result = set_call(registry, "node.set_attributes", COMP, {"not_an_attribute": 1}, flame)
    assert result["opErrorCode"] == "INVALID_ARGS"
    assert "no such attribute" in result["value"]["failed"]["not_an_attribute"]


def test_type_mismatch_is_rejected_and_never_set() -> None:
    registry = make_registry()
    flame, h = make_batch_world()
    add_attr(h["comp"], "colour", SpyAttr((0.1, 0.2, 0.3)))
    for key, bad in (("pos_x", "wide"), ("bypass", 1), ("blend_type", 3), ("colour", 0.5)):
        result = set_call(registry, "node.set_attributes", COMP, {key: bad}, flame)
        assert result["opErrorCode"] == "INVALID_ARGS", key
        assert "expected a value shaped like" in result["value"]["failed"][key], key
    assert h["comp"].pos_x.set_calls == []


def test_a_bool_is_not_a_number() -> None:
    registry = make_registry()
    flame, h = make_batch_world()
    result = set_call(registry, "node.set_attributes", COMP, {"pos_x": True}, flame)
    assert result["opErrorCode"] == "INVALID_ARGS"
    assert h["comp"].pos_x.set_calls == []


def test_a_pytime_attribute_other_than_current_time_is_rejected() -> None:
    registry = make_registry()
    flame, h = make_batch_world()
    add_attr(h["comp"], "start", SpyAttr(_FakePyTime("00:00:01+00", 24)))
    result = set_call(registry, "node.set_attributes", COMP, {"start": "00:00:02+00"}, flame)
    assert result["opErrorCode"] == "INVALID_ARGS"
    assert "PyTime" in result["value"]["failed"]["start"]
    assert h["comp"].start.set_calls == []


def test_empty_values_is_invalid_args() -> None:
    registry = make_registry()
    flame, _h = make_batch_world()
    result = set_call(registry, "node.set_attributes", COMP, {}, flame)
    assert result["opErrorCode"] == "INVALID_ARGS"


def test_any_rejected_key_means_nothing_is_written() -> None:
    # Validation finishes before any key is written: if a later key is invalid, nothing is
    # written, even when the first key is valid.
    registry = make_registry()
    flame, h = make_batch_world()
    result = set_call(
        registry,
        "node.set_attributes",
        COMP,
        {"blend_type": "Gimp", "bogus": 1, "pos_x": 5.0},
        flame,
    )
    assert result["opErrorCode"] == "INVALID_ARGS"
    assert h["comp"].blend_type.set_calls == []
    assert h["comp"].pos_x.set_calls == []
    assert set(result["value"]["failed"]) == {"bogus"}
    assert result["value"]["applied"] == []
    assert result["partial"] == {"applied": 0, "failed": 1}


def test_silent_noop_is_detected_by_reading_back() -> None:
    registry = make_registry()
    flame, h = make_batch_world()
    add_attr(h["comp"], "dynamic_name", NoopAttr("x"))
    result = set_call(registry, "node.set_attributes", COMP, {"dynamic_name": "y"}, flame)
    assert result["opErrorCode"] == "SILENT_NOOP"
    assert result["value"]["failed"]["dynamic_name"].startswith("silent_noop")
    assert result["value"]["applied"] == []
    assert result["value"]["after"] == {"dynamic_name": "x"}
    assert result["value"]["revert"] is None  # nothing changed
    assert h["comp"].dynamic_name.set_calls == ["y"]  # it was attempted


class ColourLabelAttr(SpyAttr):
    """A colour label like Flame's: matched against the colour coding table ignoring letter
    case (spaces are not folded), stored in the table's spelling; '' clears it."""

    TABLE: ClassVar[dict[str, str]] = {"red": "Red", "green": "Green", "light grey": "Light Grey"}

    def set_value(self, value: str) -> None:
        self.set_calls.append(value)
        if value == "":
            self._value = ""
            return
        if value.lower() not in self.TABLE:
            raise RuntimeError("The colour label does not exist in the colour coding table.")
        self._value = self.TABLE[value.lower()]


class LowercasingName(SpyAttr):
    def set_value(self, value: str) -> None:
        self.set_calls.append(value)
        self._value = value.lower()


for _cls in (ColourLabelAttr, LowercasingName):
    _cls.__name__ = "PyAttribute"


def _swap_in_fresh_view_node(h: dict[str, Any], mode: str) -> None:
    h["bg1"].nodes[1] = _FreshViewNode(mode)


def test_read_back_goes_through_a_freshly_fetched_attribute() -> None:
    # "phantom": the wrapper that was written claims the new value, the store never
    # changed -- a read-back through that same wrapper would say OK
    registry = make_registry()
    flame, h = make_batch_world()
    _swap_in_fresh_view_node(h, "phantom")
    result = set_call(registry, "node.set_attributes", COMP, {"dynamic_name": "after"}, flame)
    assert result["opErrorCode"] == "SILENT_NOOP"
    assert result["value"]["after"] == {"dynamic_name": "before"}


def test_a_stale_wrapper_does_not_cause_a_false_failure() -> None:
    # the write really landed, but the wrapper we wrote through never refreshes
    registry = make_registry()
    flame, h = make_batch_world()
    _swap_in_fresh_view_node(h, "stale-after-write")
    result = set_call(registry, "node.set_attributes", COMP, {"dynamic_name": "after"}, flame)
    assert result["opError"] is None, result["opError"]
    assert result["value"]["applied"] == ["dynamic_name"]
    assert result["value"]["after"] == {"dynamic_name": "after"}


def test_a_value_flame_rounded_to_another_value_is_a_partial_write_and_stays_revertable() -> None:
    registry = make_registry()
    flame, h = make_batch_world()
    add_attr(h["comp"], "gain", ClampAttr(1.0, None, ndigits=1))
    result = set_call(registry, "node.set_attributes", COMP, {"gain": 2.26}, flame)
    assert result["opErrorCode"] == "FLAME_API_ERROR"  # the value moved: not a SILENT_NOOP
    assert result["value"]["failed"]["gain"].startswith("partial:")
    assert result["value"]["after"] == {"gain": 2.3}
    assert result["value"]["changedKeys"] == ["gain"] and result["value"]["applied"] == []
    # the value did change (to something else): the revert must still put it back
    assert result["value"]["revert"]["args"]["values"] == {"gain": 1.0}


def test_failure_in_the_middle_stops_and_leaves_later_keys_unwritten() -> None:
    registry = make_registry()
    flame, h = make_batch_world()
    add_attr(h["comp"], "dynamic_name", NoopAttr("x"))
    result = set_call(
        registry,
        "node.set_attributes",
        COMP,
        {"blend_type": "Gimp", "dynamic_name": "y", "pos_x": 9.0},
        flame,
    )
    assert result["opErrorCode"] == "SILENT_NOOP"
    value = result["value"]
    assert value["applied"] == ["blend_type"]
    assert set(value["failed"]) == {"dynamic_name"}
    assert h["comp"].blend_type.get_value() == "Gimp"  # the earlier write stays
    assert h["comp"].pos_x.get_value() == 0.0  # the later one was never attempted
    assert result["partial"] == {"applied": 1, "failed": 1}
    assert result["affected"] == 1
    assert value["revert"]["args"]["values"] == {"blend_type": "Flame"}  # only what changed


def test_set_value_raising_is_an_error_that_also_stops() -> None:
    registry = make_registry()
    flame, h = make_batch_world()
    add_attr(h["comp"], "mode", RaisingAttr("a"))
    result = set_call(
        registry, "node.set_attributes", COMP, {"mode": "b", "blend_type": "Gimp"}, flame
    )
    assert result["opErrorCode"] == "FLAME_API_ERROR"
    assert result["value"]["failed"]["mode"].startswith("error: RuntimeError")
    assert h["comp"].blend_type.set_calls == []


@pytest.mark.parametrize("key", ["colour_label", "schematic_colour_label"])
def test_a_colour_label_stored_in_the_tables_spelling_is_applied_not_a_silent_noop(
    key: str,
) -> None:
    registry = make_registry()
    flame, h = make_batch_world()
    add_attr(h["comp"], key, ColourLabelAttr("Red"))
    result = set_call(registry, "node.set_attributes", COMP, {key: "green"}, flame)
    assert result["opError"] is None, result["opError"]
    value = result["value"]
    assert value["applied"] == [key]
    assert value["failed"] == {}
    assert value["after"] == {key: "Green"}
    assert result["partial"] is None
    assert getattr(h["comp"], key).set_calls == ["green"]


@pytest.mark.parametrize("key", ["colour_label", "schematic_colour_label"])
def test_the_revert_of_a_colour_label_write_restores_the_previous_spelling(key: str) -> None:
    registry = make_registry()
    flame, h = make_batch_world()
    add_attr(h["comp"], key, ColourLabelAttr("Light Grey"))
    result = set_call(registry, "node.set_attributes", COMP, {key: "green"}, flame)
    revert = result["value"]["revert"]
    assert revert["args"]["values"] == {key: "Light Grey"}
    back = call(registry, revert["op"], revert["args"], flame)
    assert back["opError"] is None, back["opError"]
    assert getattr(h["comp"], key).get_value() == "Light Grey"


def test_a_colour_label_written_in_the_stored_spelling_is_still_applied() -> None:
    registry = make_registry()
    flame, h = make_batch_world()
    add_attr(h["comp"], "colour_label", ColourLabelAttr("Red"))
    result = set_call(registry, "node.set_attributes", COMP, {"colour_label": "Green"}, flame)
    assert result["opError"] is None
    assert result["value"]["after"] == {"colour_label": "Green"}


def test_an_empty_string_clears_a_colour_label_and_the_revert_puts_it_back() -> None:
    registry = make_registry()
    flame, h = make_batch_world()
    add_attr(h["comp"], "colour_label", ColourLabelAttr("Green"))
    result = set_call(registry, "node.set_attributes", COMP, {"colour_label": ""}, flame)
    assert result["opError"] is None, result["opError"]
    assert result["value"]["after"] == {"colour_label": ""}
    assert result["value"]["applied"] == ["colour_label"]
    revert = result["value"]["revert"]
    assert revert["args"]["values"] == {"colour_label": "Green"}
    back = call(registry, revert["op"], revert["args"], flame)
    assert back["opError"] is None
    assert h["comp"].colour_label.get_value() == "Green"


def test_a_case_only_difference_on_another_attribute_is_a_partial_write() -> None:
    registry = make_registry()
    flame, h = make_batch_world()
    h["comp"].name = LowercasingName("comp1")
    result = set_call(registry, "node.set_attributes", COMP, {"name": "Comp1_X"}, flame)
    assert result["opErrorCode"] == "FLAME_API_ERROR"  # the name moved, to another spelling
    assert result["value"]["failed"]["name"].startswith("partial:")
    assert result["value"]["applied"] == [] and result["value"]["changedKeys"] == ["name"]
    assert result["value"]["after"] == {"name": "comp1_x"}


def test_an_unknown_colour_label_is_an_api_error_with_a_colour_coding_table_hint() -> None:
    registry = make_registry()
    flame, h = make_batch_world()
    add_attr(h["comp"], "colour_label", ColourLabelAttr("Red"))
    result = set_call(registry, "node.set_attributes", COMP, {"colour_label": "lightgrey"}, flame)
    assert result["opErrorCode"] == "FLAME_API_ERROR"
    reason = result["value"]["failed"]["colour_label"]
    assert reason.startswith("error: RuntimeError")
    assert "colour label does not exist" in reason
    assert "colour coding table" in reason and "letter case does not matter" in reason
    assert "'Light Grey'" in reason and "'lightgrey'" in reason
    assert "means no colour" in reason
    assert "colour coding table" in result["opError"]
    assert h["comp"].colour_label.get_value() == "Red"
    assert result["value"]["applied"] == [] and result["value"]["revert"] is None


def test_the_name_in_use_hint_is_not_added_to_a_colour_label_error() -> None:
    registry = make_registry()
    flame, h = make_batch_world()
    add_attr(h["comp"], "colour_label", ColourLabelAttr("Red"))
    result = set_call(registry, "node.set_attributes", COMP, {"colour_label": "nope"}, flame)
    assert "CURRENT Batch group" not in result["value"]["failed"]["colour_label"]


@pytest.mark.parametrize(
    "op_name",
    ["desktop.set_attributes", "segment.set_attributes", "node.set_attributes"],
)
def test_set_attributes_description_tells_the_caller_how_to_set_a_colour(op_name: str) -> None:
    registry = make_registry()
    op = registry.get(op_name)
    assert op is not None
    text = op.description
    assert "colour_coding.cfg" in text and "MediaPanel" in text
    assert "read it instead of guessing" in text and "match the user's word" in text
    assert "confirm the label before writing it" in text
    assert "custom colour" in text and "`colour`" in text
    assert text.isascii()
    assert "not measured" not in text and "plan/" not in text
    assert "/opt/" not in text


def test_a_partial_failure_reaches_the_envelope_with_result_and_partial() -> None:
    registry = make_registry()
    flame, h = make_batch_world()
    add_attr(h["comp"], "dynamic_name", NoopAttr("x"))
    args = {"target": COMP, "values": {"blend_type": "Gimp", "dynamic_name": "y"}}
    raw = call(registry, "node.set_attributes", args, flame)
    env = to_envelope(registry, "node.set_attributes", args, raw)
    assert env["ok"] is False
    assert env["errorCode"] == "SILENT_NOOP"
    assert env["partial"] == {"applied": 1, "failed": 1}
    assert env["affected"] == 1
    assert env["result"]["applied"] == ["blend_type"]
    assert env["result"]["revert"]["op"] == "node.set_attributes"


def test_a_clean_success_reaches_the_envelope_without_partial() -> None:
    registry = make_registry()
    flame, _h = make_batch_world()
    args = {"target": COMP, "values": {"blend_type": "Gimp"}}
    env = to_envelope(
        registry, "node.set_attributes", args, call(registry, "node.set_attributes", args, flame)
    )
    assert env["ok"] is True
    assert env["partial"] is None
    assert env["result"]["applied"] == ["blend_type"]


def test_node_revert_addresses_the_node_by_its_new_name() -> None:
    registry = make_registry()
    flame, h = make_batch_world()
    result = set_call(registry, "node.set_attributes", COMP, {"name": "comp_renamed"}, flame)
    assert result["opError"] is None
    revert = result["value"]["revert"]
    assert revert["args"]["target"]["name"] == "comp_renamed"
    assert revert["args"]["values"] == {"name": "comp1"}
    back = call(registry, revert["op"], revert["args"], flame)
    assert back["opError"] is None
    assert h["comp"].name.get_value() == "comp1"


def test_batch_set_attributes_rename_and_revert_by_uid() -> None:
    registry = make_registry()
    flame, h = make_batch_world()
    result = set_call(registry, "batch.set_attributes", BG1, {"name": "BG1_new"}, flame)
    assert result["opError"] is None
    revert = result["value"]["revert"]
    assert revert["args"]["target"] == {"kind": "batch", "uid": "uid-b1"}
    back = call(registry, revert["op"], revert["args"], flame)
    assert back["opError"] is None
    assert h["bg1"].name.get_value() == "BG1"


def test_desktop_set_attributes_reaches_a_library_entry_and_reverts_by_wiretap() -> None:
    registry = make_registry()
    flame, h = build_default_tree()
    target = {"kind": "path", "path": ["P1O", "R1"]}
    result = set_call(registry, "desktop.set_attributes", target, {"name": "R1_new"}, flame)
    assert result["opError"] is None
    assert h["reel"].name.get_value() == "R1_new"
    revert = result["value"]["revert"]
    assert revert["op"] == "desktop.set_attributes"
    assert revert["args"]["target"] == {"kind": "wiretap", "id": "/projects/p/ws/P1O/R1"}
    back = call(registry, revert["op"], revert["args"], flame)
    assert back["opError"] is None
    assert h["reel"].name.get_value() == "R1"


def test_desktop_set_attributes_on_a_batch_group_reverts_by_batch_uid() -> None:
    registry = make_registry()
    flame, h = make_batch_world()
    target = {"kind": "path", "path": ["BG1"], "root": "desktop"}
    result = set_call(registry, "desktop.set_attributes", target, {"name": "BG1_x"}, flame)
    assert result["opError"] is None
    assert result["value"]["type"] == "PyBatch"
    revert = result["value"]["revert"]
    assert revert["args"]["target"] == {"kind": "batch", "uid": "uid-b1"}
    # the revert is a legal call of desktop.set_attributes itself (call() validates it) ...
    back = call(registry, revert["op"], revert["args"], flame)
    assert back["opError"] is None
    assert h["bg1"].name.get_value() == "BG1"
    # ... and desktop.get_attributes can read the group back through the same selector
    read = call(registry, "desktop.get_attributes", {"target": revert["args"]["target"]}, flame)
    assert attr_of(read, "name") == "BG1"


def attr_of(env: dict[str, Any], key: str) -> Any:
    return env["value"]["attributes"][key]["value"]


def test_desktop_revert_is_none_when_no_wiretap_id_can_be_obtained() -> None:
    registry = make_registry()
    flame, h = build_default_tree()
    entry = PyClip("solo", wiretap_id="")  # empty id: not a usable address
    flame.media_panel.selected_entries = [entry]
    result = set_call(
        registry, "desktop.set_attributes", {"kind": "selection"}, {"name": "n"}, flame
    )
    assert result["opError"] is None
    assert h  # unused handles
    assert result["value"]["revert"] is None
    assert result["value"]["after"] == {"name": "n"}


def _segment_world() -> tuple[FakeFlame, dict[str, Any], dict[str, Any]]:
    flame, h = build_default_tree()
    seg = h["seg1"]
    add_attr_list(seg, "shot_name", SpyAttr(""))
    add_attr_list(seg, "comment", SpyAttr("old"))
    add_attr_list(seg, "dynamic_name", NoopAttr("d"))
    selector = {
        "kind": "segment",
        "parent": {"kind": "wiretap", "id": h["seq"].get_wiretap_node_id()},
        "version": 0,
        "track": 0,
        "index": 1,
    }
    return flame, h, selector


def add_attr_list(obj: PySegment, key: str, attr: FakeAttr) -> None:
    setattr(obj, key, attr)
    obj.attributes.append(key)


def test_segment_set_attributes_and_revert_selector_uses_the_sequence_wiretap() -> None:
    registry = make_registry()
    flame, h, selector = _segment_world()
    result = set_call(
        registry,
        "segment.set_attributes",
        selector,
        {"shot_name": "SH010", "comment": "checked"},
        flame,
    )
    assert result["opError"] is None, result["opError"]
    assert h["seg1"].shot_name.get_value() == "SH010"
    revert = result["value"]["revert"]
    assert revert["args"]["target"] == selector
    assert revert["args"]["values"] == {"shot_name": "", "comment": "old"}
    back = call(registry, revert["op"], revert["args"], flame)
    assert back["opError"] is None
    assert h["seg1"].shot_name.get_value() == ""
    assert h["seg1"].comment.get_value() == "old"


def test_segment_dynamic_attribute_is_a_silent_noop_failure() -> None:
    registry = make_registry()
    flame, h, selector = _segment_world()
    result = set_call(registry, "segment.set_attributes", selector, {"dynamic_name": "x"}, flame)
    assert result["opErrorCode"] == "SILENT_NOOP"
    assert h["seg1"].dynamic_name.get_value() == "d"


def test_segment_get_attributes_lists_the_attributes() -> None:
    registry = make_registry()
    flame, _h, selector = _segment_world()
    result = call(registry, "segment.get_attributes", {"target": selector}, flame)
    attrs = result["value"]["attributes"]
    assert {"name", "shot_name", "comment", "dynamic_name"} <= set(attrs)
    assert "type" not in attrs  # PySegment.type is a plain str, not an attribute key
    assert attrs["comment"] == {"value": "old"}


@pytest.mark.parametrize("category", ["desktop", "segment", "batch", "node"])
def test_set_attributes_is_a_reversible_value_undo_zero_op(category: str) -> None:
    registry = make_registry()
    op = registry.get(f"{category}.set_attributes")
    assert op is not None
    assert (op.effect, op.undo, op.thread, op.pacing) == ("reversible", "value", "main", "none")
    assert "set_value" in op.description and "revert" in op.description
    read = registry.get(f"{category}.get_attributes")
    assert read is not None and read.effect == "read"


def test_batch_and_node_categories_do_not_require_current() -> None:
    registry = make_registry()
    cats = registry.categories()
    for name in ("batch", "node"):
        assert cats[name].preconditions == ()
        assert (cats[name].default_thread, cats[name].default_pacing) == ("main", "none")


def test_set_attributes_rejects_unknown_params_and_wrong_selector_kinds() -> None:
    registry = make_registry()
    node_set = registry.get("node.set_attributes")
    assert node_set is not None
    ok = validate_op_args(node_set, {"target": COMP, "values": {"a": 1}})
    assert ok.ok
    wrong = validate_op_args(node_set, {"target": BG1, "values": {"a": 1}})
    assert not wrong.ok and any("not accepted" in i.message for i in wrong.issues)
    missing = validate_op_args(node_set, {"target": COMP})
    assert not missing.ok
    not_object = validate_op_args(node_set, {"target": COMP, "values": ["a"]})
    assert not not_object.ok


def test_action_node_selector_is_accepted_by_the_action_ops_and_the_channel_read() -> None:
    registry = make_registry()
    accepting = sorted(op.name for op in registry.list_ops() if "action_node" in op.accepts)
    assert accepting == [
        "action.connect",
        "action.delete_node",
        "action.disconnect",
        "action.get_attributes",
        "action.read_shape",
        "action.set_attributes",
        "action.set_hidden",
        "action.set_inverted",
        "action.write_shape",
        "node.read_channels",
        "node.write_channels",
    ]


def test_every_revert_selector_is_accepted_by_the_op_that_returned_it() -> None:
    registry = make_registry()
    # a fresh world per case: several of them rename the same object
    cases: list[tuple[str, dict[str, Any], str, Any]] = [
        (
            "desktop.set_attributes",
            {"kind": "path", "path": ["P1O", "R1"]},
            "name",
            build_default_tree()[0],
        ),
        (
            "desktop.set_attributes",
            {"kind": "path", "path": ["BG1"], "root": "desktop"},
            "name",
            make_batch_world()[0],
        ),
        ("batch.set_attributes", BG1, "name", make_batch_world()[0]),
        ("node.set_attributes", COMP, "name", make_batch_world()[0]),
        ("segment.set_attributes", {}, "comment", None),
    ]
    seen_kinds: set[tuple[str, str]] = set()
    for op_name, target, key, world in cases:
        if world is None:  # the segment case needs its own selector's world
            world, _h, target = _segment_world()
        result = set_call(registry, op_name, target, {key: "changed_by_test"}, world)
        assert result["opError"] is None, (op_name, result["opError"])
        revert = result["value"]["revert"]
        assert revert is not None, op_name
        op = registry.get(revert["op"])
        assert op is not None
        validation = validate_op_args(op, revert["args"])
        assert validation.ok, (op_name, validation.issues)
        assert revert["args"]["target"]["kind"] in op.accepts
        seen_kinds.add((op_name, revert["args"]["target"]["kind"]))
    assert seen_kinds == {
        ("desktop.set_attributes", "wiretap"),
        ("desktop.set_attributes", "batch"),
        ("batch.set_attributes", "batch"),
        ("node.set_attributes", "node"),
        ("segment.set_attributes", "segment"),
    }


def test_registering_attribute_ops_whose_revert_kind_is_not_accepted_is_refused() -> None:
    registry = Registry()
    registry.register_category(
        Category(
            name="probe",
            description="p",
            default_thread="main",
            default_pacing="none",
            allowed_thread=frozenset({"main"}),
            allowed_pacing=frozenset({"none"}),
        )
    )
    with pytest.raises(RegistrationError, match="revert selector kind"):
        register_attribute_ops(
            registry,
            category="probe",
            noun="thing",
            accepts=("wiretap",),
            target_description="t",
            stable_src=lambda _args: "_stable = None",
            revert_kinds=("wiretap", "batch"),
            requires=(),
        )


def test_desktop_attribute_ops_accept_a_batch_selector() -> None:
    registry = make_registry()
    for name in ("desktop.get_attributes", "desktop.set_attributes"):
        op = registry.get(name)
        assert op is not None and "batch" in op.accepts, name
    # A journaled write goes through the target's STABLE address, and a Batch group's
    # is a 'batch' selector -- so desktop.rename accepts it too.
    other = registry.get("desktop.rename")
    assert other is not None and "batch" in other.accepts
    listing = registry.get("desktop.list_children")
    assert listing is not None and "batch" not in listing.accepts  # the read ops do not widen


class _GuardedName(SpyAttr):
    """A node's `name` that behaves like Flame's set_value.

    The duplicate
    check runs against the nodes of the CURRENT Batch group, whatever group the node
    is in -- and a duplicate inside a non-current group is silently accepted.
    """

    def __init__(self, value: str, desktop: PyDesktop) -> None:
        super().__init__(value)
        self._desktop = desktop

    def set_value(self, value: Any) -> None:
        self.set_calls.append(value)
        current = self._desktop.current_batch_group.get_value()
        if value in [n.name.get_value() for n in current.nodes]:
            raise RuntimeError("Could not set Batch node name, name is already being used.")
        self._value = value


_GuardedName.__name__ = "PyAttribute"


def make_guarded_world() -> tuple[FakeFlame, dict[str, Any]]:
    """BG1 (not current): comp1 / blur1 / exposure1 / action1.  BG2 (current): blur1 / onlyB."""
    flame, h = make_batch_world()
    desktop = flame.projects.current_project.current_workspace.desktop
    h["bg2"].nodes.append(PyNode("onlyB", "Mux"))
    for group in (h["bg1"], h["bg2"]):
        for node in group.nodes:
            node.name = _GuardedName(node.name.get_value(), desktop)
    return flame, h


def node_names(group: Any) -> list[str]:
    return [n.name.get_value() for n in group.nodes]


def test_renaming_to_another_nodes_name_in_the_same_group_is_refused_before_any_write() -> None:
    registry = make_registry()
    flame, h = make_guarded_world()
    # BG1 is not current and BG2 has no "exposure1": without the check Flame would
    # silently make two of them
    result = set_call(
        registry,
        "node.set_attributes",
        COMP,
        {"pos_x": 5.0, "name": "exposure1", "bypass": True},
        flame,
    )
    assert result["opErrorCode"] == "INVALID_ARGS"
    assert set(result["value"]["failed"]) == {"name"}
    assert "already named 'exposure1'" in result["value"]["failed"]["name"]
    assert result["value"]["applied"] == []
    assert node_names(h["bg1"]) == ["blur1", "comp1", "exposure1", "action1"]  # nothing written
    assert h["comp"].pos_x.set_calls == [] and h["comp"].name.set_calls == []
    assert result["partial"] == {"applied": 0, "failed": 1}


def test_without_the_group_check_a_same_group_duplicate_would_be_written_silently() -> None:
    # documents what the check prevents: the guarded fake (Flame's behaviour) accepts it
    _flame, h = make_guarded_world()
    h["comp"].name.set_value("exposure1")
    assert node_names(h["bg1"]).count("exposure1") == 2


def test_the_group_check_counts_the_target_itself_out() -> None:
    registry = make_registry()
    flame, h = make_guarded_world()
    same = set_call(registry, "node.set_attributes", COMP, {"name": "comp1"}, flame)
    assert same["opError"] is None  # its own name is not a duplicate
    fresh = set_call(registry, "node.set_attributes", COMP, {"name": "comp_fresh"}, flame)
    assert fresh["opError"] is None
    assert node_names(h["bg1"])[1] == "comp_fresh"
    back = call(registry, fresh["value"]["revert"]["op"], fresh["value"]["revert"]["args"], flame)
    assert back["opError"] is None and node_names(h["bg1"])[1] == "comp1"


def test_a_name_that_only_exists_in_another_non_current_group_is_not_refused_here() -> None:
    registry = make_registry()
    flame, h = make_guarded_world()
    h["bg1"].nodes.append(PyNode("only_elsewhere", "Mux"))  # another node of BG1, not BG2
    result = set_call(
        registry,
        "node.set_attributes",
        {"kind": "node", "batch": {"kind": "batch", "name": "BG2"}, "name": "onlyB"},
        {"name": "comp1"},  # comp1 exists in BG1 only; BG2 is the current group
        flame,
    )
    assert result["opError"] is None
    assert "comp1" in node_names(h["bg2"])


def test_flames_current_group_conflict_is_reported_with_an_explanation() -> None:
    registry = make_registry()
    flame, h = make_guarded_world()
    result = set_call(registry, "node.set_attributes", COMP, {"name": "onlyB"}, flame)
    assert result["opErrorCode"] == "FLAME_API_ERROR"
    reason = result["value"]["failed"]["name"]
    assert reason.startswith("error: RuntimeError")
    assert "name is already being used" in reason
    assert "CURRENT Batch group" in reason and "node's own group" in reason
    assert "plan/" not in reason
    assert h["comp"].name.get_value() == "comp1"  # unchanged
    assert result["value"]["applied"] == [] and result["value"]["revert"] is None


def test_node_set_attributes_description_warns_about_the_current_group_rule() -> None:
    registry = make_registry()
    op = registry.get("node.set_attributes")
    assert op is not None
    assert "current Batch group" in op.description and "revert" in op.description
    assert "already has that name" in op.description
    other = registry.get("batch.set_attributes")
    assert other is not None and "already has that name" not in other.description


def test_only_node_ops_check_names_against_a_group() -> None:
    registry = make_registry()
    flame, h = make_batch_world()
    result = set_call(registry, "batch.set_attributes", BG1, {"name": "BG2"}, flame)
    assert result["opError"] is None  # batch names are Flame's business, not this check
    assert h["bg1"].name.get_value() == "BG2"


# pos_x is an int attribute with a +-2147483647 range.


class IntAttr(SpyAttr):
    """An integer attribute that, like the one seen on a real node, quietly ignores a float."""

    def set_value(self, value: Any) -> None:
        self.set_calls.append(value)
        if isinstance(value, int) and not isinstance(value, bool):
            self._value = value


IntAttr.__name__ = "PyAttribute"


def _int_world() -> tuple[FakeFlame, dict[str, Any]]:
    flame, h = make_batch_world()
    h["comp"].pos_x = IntAttr(0, (-2147483647, 2147483647))
    return flame, h


@pytest.mark.parametrize("bad", [123.0, 1.5, -2.0, 0.0])
def test_a_float_for_an_integer_attribute_is_refused_up_front_even_when_it_is_whole(
    bad: float,
) -> None:
    registry = make_registry()
    flame, h = _int_world()
    result = set_call(registry, "node.set_attributes", COMP, {"pos_x": bad}, flame)
    assert result["opErrorCode"] == "INVALID_ARGS"  # not a SILENT_NOOP found after the write
    reason = result["value"]["failed"]["pos_x"]
    assert reason.startswith("rejected") and "integer" in reason and repr(bad) in reason
    assert h["comp"].pos_x.set_calls == []  # never reached Flame
    assert result["partial"] == {"applied": 0, "failed": 1}


def test_an_integer_is_accepted_for_an_integer_attribute_and_reverts_as_an_integer() -> None:
    registry = make_registry()
    flame, h = _int_world()
    result = set_call(registry, "node.set_attributes", COMP, {"pos_x": 123}, flame)
    assert result["opError"] is None, result["opError"]
    assert h["comp"].pos_x.get_value() == 123
    assert result["value"]["revert"]["args"]["values"] == {"pos_x": 0}
    assert isinstance(result["value"]["revert"]["args"]["values"]["pos_x"], int)


def test_an_integer_out_of_an_integer_attributes_range_is_still_refused_by_range() -> None:
    registry = make_registry()
    flame, h = _int_world()
    result = set_call(registry, "node.set_attributes", COMP, {"pos_x": 2147483648}, flame)
    assert result["opErrorCode"] == "INVALID_ARGS"
    assert "outside the range" in result["value"]["failed"]["pos_x"]
    assert h["comp"].pos_x.set_calls == []


def test_a_float_attribute_still_takes_both_floats_and_integers() -> None:
    registry = make_registry()
    flame, h = make_batch_world()  # exposure_red is a float attribute (0.0)
    for value in (0.5, 1):
        result = set_call(registry, "node.set_attributes", EXPO, {"exposure_red": value}, flame)
        assert result["opError"] is None, (value, result["opError"])
    assert h["expo"].exposure_red.get_value() == 1


def _sequence_target(h: dict[str, Any]) -> dict[str, Any]:
    return {"kind": "wiretap", "id": h["seq"].get_wiretap_node_id()}


def test_get_attributes_returns_a_wrapper_value_as_its_type_and_name() -> None:
    registry = make_registry()
    flame, h = build_default_tree()
    result = call(registry, "desktop.get_attributes", {"target": _sequence_target(h)}, flame)
    attrs = result["value"]["attributes"]
    assert attrs["primary_track"] == {"value": {"type": "PyTrack", "name": "*"}}
    assert attrs["secondary_track"] == {"value": None}
    assert attrs["subtitles_track"] == {"value": None}
    assert "0x" not in json.dumps(result["value"])  # no address (it changes on every call)


def test_get_attributes_returns_the_wrappers_inside_a_list_the_same_way() -> None:
    registry = make_registry()
    flame, h = build_default_tree()
    result = call(registry, "desktop.get_attributes", {"target": _sequence_target(h)}, flame)
    selected = result["value"]["attributes"]["selected_segments"]["value"]
    assert selected == [
        {"type": "PySegment", "name": "seg0"},
        {"type": "PySegment", "name": "seg1"},
    ]


def test_a_wrapper_whose_name_cannot_be_read_is_just_its_type() -> None:
    class PyMarker:  # a Flame wrapper with no readable name
        @property
        def name(self) -> Any:
            raise RuntimeError("no name")

    registry = make_registry()
    flame, h = build_default_tree()
    add_attr(h["seq"], "marker", FakeAttr(PyMarker()))
    result = call(
        registry,
        "desktop.get_attributes",
        {"target": _sequence_target(h), "keys": ["marker"]},
        flame,
    )
    assert result["value"]["attributes"]["marker"] == {"value": {"type": "PyMarker"}}


def test_a_wrapper_whose_name_is_none_is_just_its_type() -> None:
    # PyFlameObject subclasses answer None for a name they do not define
    from fake_media_tree import PyFlameObject

    class PyBatchIteration(PyFlameObject):
        pass

    registry = make_registry()
    flame, h = build_default_tree()
    add_attr(h["seq"], "iteration", FakeAttr(PyBatchIteration()))
    result = call(
        registry,
        "desktop.get_attributes",
        {"target": _sequence_target(h), "keys": ["iteration"]},
        flame,
    )
    assert result["value"]["attributes"]["iteration"] == {"value": {"type": "PyBatchIteration"}}


def test_get_attributes_still_converts_pytime_tuples_lists_and_scalars_as_before() -> None:
    registry = make_registry()
    flame, h = build_default_tree()
    seg = h["seg0"]
    result = call(
        registry,
        "segment.get_attributes",
        {
            "target": {
                "kind": "segment",
                "parent": _sequence_target(h),
                "version": 0,
                "track": 0,
                "index": 0,
            }
        },
        flame,
    )
    attrs = result["value"]["attributes"]
    assert attrs["colour"] == {"value": [0.0, 0.0, 0.0]}
    assert attrs["tags"] == {"value": []}
    assert attrs["name"] == {"value": "seg0"}
    start = call(
        registry,
        "desktop.get_attributes",
        {"target": _sequence_target(h), "keys": ["start_time"]},
        flame,
    )
    assert start["value"]["attributes"]["start_time"] == {
        "value": {"timecode": "00:00:00+00", "frame": 0}
    }
    assert seg is not None


def test_a_non_flame_object_value_still_falls_back_to_its_repr() -> None:
    registry = make_registry()
    flame, h = build_default_tree()
    add_attr(h["seq"], "odd", FakeAttr({"not": "a scalar"}))
    result = call(
        registry,
        "desktop.get_attributes",
        {"target": _sequence_target(h), "keys": ["odd"]},
        flame,
    )
    assert result["value"]["attributes"]["odd"] == {"value": repr({"not": "a scalar"})}


class ResolutionAttr(SpyAttr):
    """A PyAttribute that holds a PyResolution and takes every field of what it is given. Every
    read answers a fresh PyResolution, like Flame."""

    def _take(self, value: Any) -> PyResolution:
        return PyResolution(
            value.width, value.height, value.bit_depth, value.frame_ratio, value.scan_mode
        )

    def get_value(self) -> Any:
        return self._take(self._value)

    def set_value(self, value: Any) -> None:
        self.set_calls.append(value)
        self._value = self._take(value)


class ColourSourceResolution(ResolutionAttr):
    """A Colour Source: width and height take; bit_depth takes only as 8 / 16 / 32, and 10 and 12
    become 16 (measured on Flame 2025.2.4)."""

    def _take(self, value: Any) -> PyResolution:
        taken = super()._take(value)
        if taken.bit_depth not in (8, 16, 32):
            taken.bit_depth = 16
        return taken


class FrozenResolution(ResolutionAttr):
    """set_value answers and changes nothing."""

    def set_value(self, value: Any) -> None:
        self.set_calls.append(value)


for _res_cls in (ResolutionAttr, ColourSourceResolution, FrozenResolution):
    _res_cls.__name__ = "PyAttribute"

RES_START = {
    "type": "PyResolution",
    "width": 1920,
    "height": 1080,
    "bit_depth": 16,
    "frame_ratio": 1.7778,
    "scan_mode": "P",
}
RES_NODES = {
    "res_full": ResolutionAttr,
    "res_colour": ColourSourceResolution,
    "res_frozen": FrozenResolution,
}


def add_resolution_nodes(h: dict[str, Any]) -> None:
    """Three nodes in BG1, all starting at 1920x1080, 16 bit, also put into `h` by name. Their
    `resolution` takes everything, behaves like a Colour Source and takes nothing, in that order."""
    for name, attr_cls in RES_NODES.items():
        node = PyNode(
            name, "Colour Source", extra={"resolution": attr_cls(PyResolution(1920, 1080, 16))}
        )
        node._owner = h["bg1"]
        h["bg1"].nodes.append(node)
        h[name] = node


def make_resolution_world() -> tuple[FakeFlame, dict[str, Any]]:
    flame, h = make_batch_world()
    add_resolution_nodes(h)
    return flame, h


def res_node(name: str) -> dict[str, Any]:
    return {"kind": "node", "batch": BG1, "name": name}


def write_resolution(registry: Registry, flame: Any, name: str, resolution: Any) -> dict[str, Any]:
    return set_call(
        registry, "node.set_attributes", res_node(name), {"resolution": resolution}, flame
    )


def res_of(h: dict[str, Any], name: str) -> tuple[Any, ...]:
    res = h[name].resolution.get_value()
    return (res.width, res.height, res.bit_depth, res.frame_ratio, res.scan_mode)


def test_get_attributes_reads_a_resolution_as_its_five_fields() -> None:
    registry = make_registry()
    flame, _h = make_resolution_world()
    result = call(
        registry,
        "node.get_attributes",
        {"target": res_node("res_full"), "keys": ["resolution"]},
        flame,
    )
    assert result["value"]["attributes"]["resolution"] == {"value": RES_START}


def test_get_attributes_include_values_gives_no_candidates_for_a_resolution() -> None:
    registry = make_registry()
    flame, _h = make_resolution_world()
    result = call(
        registry,
        "node.get_attributes",
        {"target": res_node("res_full"), "keys": ["resolution"], "include_values": True},
        flame,
    )
    assert result["value"]["attributes"]["resolution"] == {"value": RES_START, "values": None}


def test_a_resolution_that_takes_is_applied_and_reads_back_all_five_fields() -> None:
    registry = make_registry()
    flame, h = make_resolution_world()
    result = write_resolution(
        registry, flame, "res_full", {"width": 800, "height": 1080, "bit_depth": 16}
    )
    assert result["opError"] is None
    value = result["value"]
    assert value["applied"] == ["resolution"] and value["failed"] == {}
    assert value["after"]["resolution"] == {**RES_START, "width": 800}
    assert value["before"]["resolution"] == RES_START
    assert value["changedKeys"] == ["resolution"]
    assert res_of(h, "res_full") == (800, 1080, 16, 1.7778, "P")
    assert value["revert"]["args"]["values"] == {"resolution": RES_START}


def test_a_resolution_with_only_some_keys_keeps_the_current_value_of_the_others() -> None:
    registry = make_registry()
    flame, h = make_resolution_world()
    result = write_resolution(registry, flame, "res_full", {"height": 720})
    assert result["opError"] is None
    assert res_of(h, "res_full") == (1920, 720, 16, 1.7778, "P")
    built = h["res_full"].resolution.set_calls[0]
    assert type(built).__name__ == "PyResolution"


def test_a_resolution_read_by_get_attributes_can_be_written_back_as_it_is() -> None:
    registry = make_registry()
    flame, h = make_resolution_world()
    result = write_resolution(
        registry, flame, "res_full", {**RES_START, "width": 1280, "height": 720}
    )
    assert result["opError"] is None
    assert res_of(h, "res_full") == (1280, 720, 16, 1.7778, "P")


def test_writing_the_current_resolution_is_applied_with_nothing_changed() -> None:
    registry = make_registry()
    flame, _h = make_resolution_world()
    result = write_resolution(registry, flame, "res_full", {"width": 1920})
    assert result["opError"] is None
    assert result["value"]["applied"] == ["resolution"]
    assert result["value"]["changedKeys"] == [] and result["value"]["revert"] is None


def test_a_bit_depth_the_node_does_not_take_is_a_partial_write_and_names_the_field() -> None:
    registry = make_registry()
    flame, h = make_resolution_world()
    result = write_resolution(
        registry, flame, "res_colour", {"width": 800, "height": 1080, "bit_depth": 10}
    )
    assert result["opErrorCode"] == "FLAME_API_ERROR"
    value = result["value"]
    assert value["applied"] == []
    assert value["failed"]["resolution"].startswith("partial:")
    assert "did not take: bit_depth (asked 10, read back 16)" in value["failed"]["resolution"]
    assert value["after"]["resolution"] == {**RES_START, "width": 800}
    assert value["changedKeys"] == ["resolution"]
    assert result["partial"] == {"applied": 0, "failed": 1}
    assert res_of(h, "res_colour") == (800, 1080, 16, 1.7778, "P")


def test_a_partial_resolution_write_hands_back_a_revert_that_restores_width_and_height() -> None:
    registry = make_registry()
    flame, h = make_resolution_world()
    result = write_resolution(
        registry, flame, "res_colour", {"width": 800, "height": 1080, "bit_depth": 10}
    )
    revert = result["value"]["revert"]
    assert revert is not None and revert["args"]["values"] == {"resolution": RES_START}
    back = call(registry, revert["op"], revert["args"], flame)
    assert back["opError"] is None
    assert res_of(h, "res_colour") == (1920, 1080, 16, 1.7778, "P")


def test_colour_source_bit_depths_8_16_32_take_and_12_does_not() -> None:
    registry = make_registry()
    flame, h = make_resolution_world()
    for depth in (8, 32, 16):
        assert (
            write_resolution(registry, flame, "res_colour", {"bit_depth": depth})["opError"] is None
        )
        assert res_of(h, "res_colour")[2] == depth
    result = write_resolution(registry, flame, "res_colour", {"bit_depth": 12})
    assert result["opErrorCode"] == "SILENT_NOOP"  # 16 -> 12 reads back 16: nothing changed


def test_a_resolution_that_does_not_change_at_all_is_a_silent_noop() -> None:
    registry = make_registry()
    flame, h = make_resolution_world()
    result = write_resolution(registry, flame, "res_frozen", {"width": 800, "height": 600})
    assert result["opErrorCode"] == "SILENT_NOOP"
    value = result["value"]
    assert value["failed"]["resolution"].startswith("silent_noop")
    assert value["applied"] == [] and value["changedKeys"] == [] and value["revert"] is None
    assert value["after"]["resolution"] == RES_START
    assert len(h["res_frozen"].resolution.set_calls) == 1  # it was attempted


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param(800, id="not-a-dict"),
        pytest.param([800, 600], id="a-list"),
        pytest.param({"depth": 8}, id="unknown-key"),
        pytest.param({"type": "PyTime"}, id="wrong-type-tag"),
        pytest.param({"width": 0}, id="zero-width"),
        pytest.param({"height": -1}, id="negative-height"),
        pytest.param({"width": 800.5}, id="float-width"),
        pytest.param({"width": 800.0}, id="whole-float-width"),
        pytest.param({"width": True}, id="bool-width"),
        pytest.param({"width": "800"}, id="string-width"),
        pytest.param({"bit_depth": 7}, id="bit-depth-7"),
        pytest.param({"bit_depth": "16"}, id="bit-depth-string"),
        pytest.param({"bit_depth": True}, id="bit-depth-bool"),
        pytest.param({"frame_ratio": "1.7"}, id="ratio-string"),
        pytest.param({"frame_ratio": True}, id="ratio-bool"),
        pytest.param({"scan_mode": "F9"}, id="unknown-scan-mode"),
        pytest.param({"scan_mode": 1}, id="scan-mode-int"),
    ],
)
def test_a_malformed_resolution_is_refused_before_anything_is_written(bad: Any) -> None:
    registry = make_registry()
    flame, h = make_resolution_world()
    result = write_resolution(registry, flame, "res_full", bad)
    assert result["opErrorCode"] == "INVALID_ARGS"
    assert result["value"]["failed"]["resolution"].startswith("rejected")
    assert h["res_full"].resolution.set_calls == []


def test_a_rejected_resolution_stops_the_other_keys_too() -> None:
    registry = make_registry()
    flame, h = make_resolution_world()
    result = set_call(
        registry,
        "node.set_attributes",
        res_node("res_full"),
        {"pos_x": 9.0, "resolution": {"width": 0}},
        flame,
    )
    assert result["opErrorCode"] == "INVALID_ARGS"
    assert h["res_full"].pos_x.get_value() == 0.0


@pytest.mark.parametrize("bit_depth", [8, 10, 12, 16, 32])
def test_every_bit_depth_flame_has_is_accepted_up_front(bit_depth: int) -> None:
    registry = make_registry()
    flame, h = make_resolution_world()
    result = write_resolution(registry, flame, "res_full", {"bit_depth": bit_depth})
    assert result["opError"] is None
    assert res_of(h, "res_full")[2] == bit_depth


def test_the_scan_mode_it_already_has_is_accepted() -> None:
    registry = make_registry()
    flame, _h = make_resolution_world()
    assert write_resolution(registry, flame, "res_full", {"scan_mode": "P"})["opError"] is None


def test_a_frame_ratio_is_written_as_a_number() -> None:
    registry = make_registry()
    flame, h = make_resolution_world()
    assert write_resolution(registry, flame, "res_full", {"frame_ratio": 1.0})["opError"] is None
    assert res_of(h, "res_full")[3] == 1.0
    assert write_resolution(registry, flame, "res_full", {"frame_ratio": 2})["opError"] is None


def test_the_resolution_of_a_clip_node_is_read_by_node_info_without_a_type_tag() -> None:
    registry = make_registry()
    flame, h = make_batch_world()
    clip_node = h["bg1"].add_clip_node("clipnode")
    result = call(registry, "node.info", {"target": res_node("clipnode")}, flame)
    assert result["value"]["clip"]["resolution"] == {
        "width": 1920,
        "height": 1080,
        "bit_depth": 10,
        "scan_mode": "P",
        "frame_ratio": 1.7778,
    }
    assert clip_node is not None


def test_desktop_get_attributes_reads_a_resolution_the_same_way() -> None:
    registry = make_registry()
    flame, h = build_default_tree()
    add_attr(h["clip1"], "resolution", ResolutionAttr(PyResolution(1920, 1080, 16)))
    result = call(
        registry,
        "desktop.get_attributes",
        {
            "target": {"kind": "wiretap", "id": "/projects/p/ws/P1O/R1/clip1"},
            "keys": ["resolution"],
        },
        flame,
    )
    assert attr_of(result, "resolution") == RES_START


@pytest.mark.parametrize(
    "op_name",
    [
        "node.get_attributes",
        "node.set_attributes",
        "desktop.get_attributes",
        "desktop.set_attributes",
        "batch.get_attributes",
        "segment.set_attributes",
    ],
)
def test_the_attribute_ops_declare_the_pyresolution_names_they_use(op_name: str) -> None:
    op = make_registry().get(op_name)
    assert op is not None
    for symbol in (
        "flame.PyResolution",
        "PyResolution.width",
        "PyResolution.height",
        "PyResolution.bit_depth",
        "PyResolution.frame_ratio",
        "PyResolution.scan_mode",
    ):
        assert symbol in op.requires, (op_name, symbol)


def test_set_attributes_description_says_how_a_resolution_is_written() -> None:
    op = make_registry().get("node.set_attributes")
    assert op is not None
    assert "bit_depth" in op.description and "FLAME_API_ERROR" in op.description
    assert "8 / 16 / 32" in op.description


def test_a_dict_written_to_a_scalar_attribute_is_refused() -> None:
    registry = make_registry()
    flame, h = make_resolution_world()
    result = set_call(
        registry, "node.set_attributes", res_node("res_full"), {"pos_x": {"a": 1}}, flame
    )
    assert result["opErrorCode"] == "INVALID_ARGS"
    assert result["value"]["failed"]["pos_x"].startswith("rejected")
    assert h["res_full"].pos_x.get_value() == 0.0


class UnreadableRatio(PyResolution):
    @property
    def frame_ratio(self) -> float:
        raise RuntimeError("cannot read")

    @frame_ratio.setter
    def frame_ratio(self, value: float) -> None:
        pass


UnreadableRatio.__name__ = "PyResolution"


def test_a_resolution_whose_field_cannot_be_read_needs_that_field_to_be_given() -> None:
    registry = make_registry()
    flame, h = make_resolution_world()
    h["res_full"].resolution = SpyAttr(UnreadableRatio(1920, 1080, 16))
    refused = write_resolution(registry, flame, "res_full", {"width": 800})
    assert refused["opErrorCode"] == "INVALID_ARGS"
    assert "frame_ratio cannot be read" in refused["value"]["failed"]["resolution"]
    assert h["res_full"].resolution.set_calls == []
    given = write_resolution(registry, flame, "res_full", {"width": 800, "frame_ratio": 1.7778})
    assert given["opError"] is None, given


class LiveResolutionAttr(SpyAttr):
    """get_value answers the same object every time and set_value changes it in place (a live
    reference, not a snapshot)."""

    def set_value(self, value: Any) -> None:
        self.set_calls.append(value)
        for field in ("width", "height", "bit_depth", "frame_ratio", "scan_mode"):
            setattr(self._value, field, getattr(value, field))


LiveResolutionAttr.__name__ = "PyAttribute"


def test_a_value_that_is_a_live_reference_is_still_seen_as_changed() -> None:
    registry = make_registry()
    flame, h = make_batch_world()
    node = PyNode(
        "live1",
        "Colour Source",
        extra={"resolution": LiveResolutionAttr(PyResolution(1920, 1080, 16))},
    )
    node._owner = h["bg1"]
    h["bg1"].nodes.append(node)
    result = write_resolution(registry, flame, "live1", {"width": 800})
    assert result["opError"] is None
    assert result["value"]["changedKeys"] == ["resolution"]
    assert result["value"]["before"]["resolution"]["width"] == 1920
    assert result["value"]["revert"]["args"]["values"]["resolution"]["width"] == 1920
