"""`bit_depth` of a Render node in a Batch group that is not current.

Measured on Flame 2025.2.4 and 2026.2.3: setting the attribute there ends Flame, loading the
node's setup with the same change does not."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import pytest

from fake_media_tree import FakeAttr, FakeFlame, PyBatch, PyDesktop, PyRenderNode
from flame_mcp.ops import register_all
from flame_mcp.registry import Registry
from op_test_helpers import run_op

DEPTHS = {"8-bit": 124, "10-bit": 137, "12-bit": 139, "16-bit fp": 143, "32-bit fp": 157}
LUT = (
    "<Setup><LogLinTargetPixelFormat>{}</LogLinTargetPixelFormat>"
    "<LogLinHasBeenActivated>{}</LogLinHasBeenActivated></Setup>"
)


class FlameQuit(BaseException):
    pass


class DepthAttr(FakeAttr):
    def __init__(self, node: Render) -> None:
        super().__init__("8-bit", tuple(DEPTHS))
        self._node = node

    def set_value(self, value: Any) -> None:
        if not self._node.current:
            raise FlameQuit
        self._value = value


DepthAttr.__name__ = "PyAttribute"


class Render(PyRenderNode):
    def __init__(self, *, current: bool) -> None:
        super().__init__("out")
        self.current = current
        self.lut = LUT
        self.loads: list[str] = []
        self.folders: list[str] = []
        self.answer = True
        self.saved = True
        self.bit_depth = DepthAttr(self)
        self.attributes.append("bit_depth")

    def save_node_setup(self, path: str) -> bool:
        self.folders.append(os.path.dirname(path))
        depth = DEPTHS[self.bit_depth.get_value()]
        Path(f"{path}.lut_node").write_text(self.lut.format(depth, "False"), "utf-8")
        Path(f"{path}.output_node").write_text("<Setup><UseLuts>False</UseLuts></Setup>", "utf-8")
        return self.saved

    def load_node_setup(self, path: str) -> bool:
        lut = Path(path).with_suffix(".lut_node").read_text("utf-8")
        self.loads.append(lut + Path(path).read_text("utf-8"))
        found = re.search(r"PixelFormat>(\d+)<", lut)
        assert found is not None
        by_format = {number: name for name, number in DEPTHS.items()}
        self.bit_depth._value = by_format[int(found[1])]
        return bool(self.answer)


Render.__name__ = "PyRenderNode"


def rig(*, current: bool) -> tuple[Any, Render, dict[str, Any]]:
    node = Render(current=current)
    group = PyBatch("bg", uid="uid-bg", nodes=[node])
    other = PyBatch("other", uid="uid-other")
    desktop = PyDesktop(
        batch_groups=[group, other], current_batch_group=group if current else other
    )
    flame = FakeFlame(desktop=desktop)
    target = {"kind": "node", "batch": {"kind": "batch", "uid": "uid-bg"}, "name": "out"}
    return flame, node, target


def write(flame: Any, target: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    registry = Registry()
    register_all(registry)
    args = {"target": target, "values": values}
    return dict(run_op(registry, "node.set_attributes", args, flame)["value"])


@pytest.mark.parametrize("depth", [name for name in DEPTHS if name != "8-bit"])
def test_a_group_that_is_not_current_takes_the_depth_through_the_setup(depth: str) -> None:
    flame, node, target = rig(current=False)
    result = write(flame, target, {"bit_depth": depth, "tape_name": "T1"})
    assert result["after"] == {"bit_depth": depth, "tape_name": "T1"}
    assert result["revert"]["args"]["values"]["bit_depth"] == "8-bit"
    loaded = node.loads[0]
    assert f"PixelFormat>{DEPTHS[depth]}<" in loaded
    assert "Activated>True<" in loaded and "<UseLuts>True<" in loaded
    assert not os.path.exists(node.folders[0])


def test_the_current_group_takes_it_as_an_attribute() -> None:
    flame, node, target = rig(current=True)
    assert write(flame, target, {"bit_depth": "10-bit"})["applied"] == ["bit_depth"]
    assert node.folders == []


def test_the_depth_it_has_already_loads_nothing() -> None:
    flame, node, target = rig(current=False)
    assert write(flame, target, {"bit_depth": "8-bit"})["changedKeys"] == []
    assert node.folders == []


def test_a_setup_without_the_tag_is_not_loaded() -> None:
    flame, node, target = rig(current=False)
    node.lut = "<Setup/>"
    failed = write(flame, target, {"bit_depth": "10-bit"})["failed"]
    assert "bit_depth was not written: <LogLinTargetPixelFormat> is 0" in failed["bit_depth"]
    assert node.loads == []
    assert not os.path.exists(node.folders[0])


def test_a_load_that_does_not_answer_true_is_a_failure() -> None:
    flame, node, target = rig(current=False)
    node.answer = False
    result = write(flame, target, {"bit_depth": "10-bit"})
    assert "load_node_setup returned False" in result["failed"]["bit_depth"]
    assert result["applied"] == []
    assert result["changedKeys"] == ["bit_depth"]
    assert result["revert"]["args"]["values"] == {"bit_depth": "8-bit"}


def test_the_revert_goes_through_the_setup_too() -> None:
    flame, node, target = rig(current=False)
    back = write(flame, target, {"bit_depth": "10-bit"})["revert"]["args"]
    assert write(flame, back["target"], back["values"])["after"] == {"bit_depth": "8-bit"}
    assert len(node.loads) == 2
    assert "PixelFormat>124<" in node.loads[1] and "<UseLuts>True<" in node.loads[1]


def test_a_depth_without_a_known_number_is_not_written() -> None:
    flame, node, target = rig(current=False)
    node.bit_depth.values = (*DEPTHS, "12-bit u")
    failed = write(flame, target, {"bit_depth": "12-bit u"})["failed"]
    assert "'12-bit u' is not known" in failed["bit_depth"]
    assert node.folders == []


def test_a_save_that_does_not_answer_true_loads_nothing() -> None:
    flame, node, target = rig(current=False)
    node.saved = False
    failed = write(flame, target, {"bit_depth": "10-bit"})["failed"]
    assert "save_node_setup returned False" in failed["bit_depth"]
    assert node.loads == []
