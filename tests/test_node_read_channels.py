"""Tests `node.read_channels` and `action.read_shape`: the node's setup is saved into a work
directory of the server's own, read there and removed. Run through the real Runtime over the fake
Flame tree; the fake save writes the synthetic texts of setup_text_helpers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from fake_media_tree import PyNode
from flame_mcp.ops import setup_channels as ops
from flame_mcp.setup_work import work_root
from journal_test_helpers import BG1, Rig, make_rig
from rig_fixtures import rig_fixture
from setup_place_texts import (
    GRADE,
    INVERT,
    MENU,
    OFX,
    OFX_NODE,
    PARALLAX,
    RED,
    SPREAD,
    STRETCH,
    shader,
)
from setup_text_helpers import CORRECT_XML, SQUARE, axis, gmask, line_channel, mask_text

CHANNELS = "node.read_channels"
SHAPE = "action.read_shape"
ACTION = {"kind": "node", "batch": BG1, "name": "action1"}
POSITION = line_channel("position/x", 3, [(1, 0), (2, 1.5), (3, 4)])
AXIS = axis("axis1", [POSITION, line_channel("scaling/x", 120)], tracking=6)
MASK = mask_text(AXIS, gmask("gmask1", shapes={5: SQUARE, 9: SQUARE}))

rig = rig_fixture(make_rig)


def inner(name: str) -> dict[str, Any]:
    return {"kind": "action_node", "node": ACTION, "name": name}


def writes(monkeypatch: pytest.MonkeyPatch, files: dict[str, bytes], returned: Any = True) -> None:
    def save_node_setup(self: PyNode, path: str) -> Any:
        for extension, content in files.items():
            Path(f"{path}.{extension}").write_bytes(content)
        return returned

    monkeypatch.setattr(PyNode, "save_node_setup", save_node_setup)


@pytest.fixture
def mask(monkeypatch: pytest.MonkeyPatch, rig: Rig) -> Rig:
    writes(monkeypatch, {"mask": MASK.encode(), "mask_node": b"<Setup><NAME>m</NAME></Setup>"})
    group = rig.handles["bg1"]
    action = next(n for n in group.nodes if n.name.get_value() == "action1")
    names = {n.name.get_value() for n in action.nodes}
    for name in ("axis1", "gmask1", "light9"):
        if name not in names:
            action.nodes.append(type(action.nodes[0])(name))
    return rig


def result(env: dict[str, Any]) -> dict[str, Any]:
    assert env["ok"] is True, env
    found = env["result"]
    assert isinstance(found, dict)
    return found


def nothing_left(rig: Rig) -> bool:
    root = Path(work_root())
    return rig.records() == [] and (not root.exists() or list(root.iterdir()) == [])


@pytest.mark.parametrize("name", [CHANNELS, SHAPE])
def test_the_ops_are_wrapped_reads_with_no_undo(rig: Rig, name: str) -> None:
    op = rig.registry.get(name)
    assert op is not None and op.wrap is not None and op.checkpoint is None
    assert (op.effect, op.undo) == ("read", "none")
    assert op.description.isascii() and "plan/" not in op.description


def test_a_node_lists_its_inner_nodes_and_channels_without_the_keys(mask: Rig) -> None:
    got = result(mask.do(CHANNELS, {"target": ACTION, "names": ["position/*", "scaling/x"]}))
    assert got["innerNodes"] == [
        {
            "file": "mask",
            "name": "axis1",
            "type": "Axis",
            "trackingMode": 6,
            "hidden": False,
            "channels": 2,
            "animated": 1,
        },
        {
            "file": "mask",
            "name": "gmask1",
            "type": "GMask",
            "trackingMode": 0,
            "hidden": False,
            "channels": 1,
            "animated": 1,
        },
    ]
    assert got["channels"] == [
        {
            "file": "mask",
            "inner": "axis1",
            "name": "position/x",
            "value": 3,
            "extrapolation": "constant",
            "keyCount": 3,
            "firstFrame": 1,
            "lastFrame": 3,
        },
        {
            "file": "mask",
            "inner": "axis1",
            "name": "scaling/x",
            "value": 120,
            "extrapolation": "constant",
            "keyCount": 0,
        },
    ]
    assert (got["total"], got["truncated"], got["unparsed"]) == (2, False, [])
    assert got["node"]["name"] == "action1"
    assert nothing_left(mask)


def test_an_inner_node_gives_its_own_channels_with_keys(mask: Rig) -> None:
    got = result(
        mask.do(CHANNELS, {"target": inner("axis1"), "keys": "values", "animated_only": True})
    )
    assert [(c["name"], c["keys"]) for c in got["channels"]] == [
        ("position/x", [[1, 0], [2, 1.5], [3, 4]])
    ]
    full = result(mask.do(CHANNELS, {"target": inner("axis1"), "keys": "full"}))
    assert full["channels"][0]["keys"][0] == {
        "frame": 1,
        "value": 0,
        "curve": "bezier",
        "order": "cubic",
        "tangent": "smooth",
        "left": [-0.25, -1],
        "right": [0.25, 1],
    }


def test_the_page_and_the_names_that_match_nothing(mask: Rig) -> None:
    args = {"target": ACTION, "names": ["position/x", "scaling/x", "gain"], "limit": 1, "offset": 1}
    got = result(mask.do(CHANNELS, args))
    assert [c["name"] for c in got["channels"]] == ["scaling/x"]
    assert (got["total"], got["offset"], got["truncated"]) == (2, 1, False)
    assert "nextOffset" not in got
    cut = result(mask.do("node.read_channels", {**args, "offset": 0}))
    assert (cut["truncated"], cut["nextOffset"]) == (True, 1)
    assert got["unmatchedNames"] == ["gain"]


def test_keys_past_the_limit_are_left_out_and_said_so(
    mask: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ops, "MAX_KEYS", 2)
    got = result(mask.do(CHANNELS, {"target": inner("axis1"), "keys": "values"}))
    assert got["keysOmitted"] == [
        {"file": "mask", "inner": "axis1", "name": "position/x", "offset": 0}
    ]
    assert "keys" not in got["channels"][0] and got["channels"][0]["keyCount"] == 3


def test_an_xml_setup_is_read_with_its_sections(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    writes(monkeypatch, {"correct_node": CORRECT_XML.encode()})
    got = result(rig.do(CHANNELS, {"target": ACTION, "names": ["master/*"]}))
    assert [(c["section"], c["name"], c["value"]) for c in got["channels"]] == [
        ("Master", "master/gain", 105.5),
        ("Master", "master/gamma", None),
        ("Other", "master/gain", 7),
    ]
    assert got["innerNodes"] == []


def test_a_channel_is_picked_by_its_place(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    writes(monkeypatch, {"pixelspread_node": SPREAD.encode()})
    got = result(rig.do(CHANNELS, {"target": ACTION, "names": ["Amount"]}))
    assert [c["place"] for c in got["channels"]] == [STRETCH, PARALLAX]
    got = result(rig.do(CHANNELS, {"target": ACTION, "names": [PARALLAX, "State/No*"]}))
    assert [c["value"] for c in got["channels"]] == [3] and "settings" not in got
    assert got["unmatchedNames"] == ["State/No*"]


@pytest.mark.parametrize(
    ("files", "names", "found"),
    [
        ({"pixelspread_node": SPREAD}, ["State/*Mode"], {"State/OutputMode": 0, "State/Mode": 1}),
        ({"matchbox_node": shader(), "mx": "\x01"}, [INVERT], {INVERT: 0}),
        ({"matchbox_node": shader()}, ["*Parameter[2]*"], {INVERT: 0}),
        ({"openfx_node": OFX_NODE, "params.xml": OFX}, None, {MENU: 0}),
        ({"mask": MASK, "mask_node": SPREAD}, None, {}),
    ],
)
def test_the_settings_are_listed_when_asked_for(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, files: dict[str, str], names: Any, found: Any
) -> None:
    writes(monkeypatch, {name: text.encode() for name, text in files.items()})
    args = {"target": ACTION, "settings": True, **({"names": names} if names else {})}
    got = result(rig.do(CHANNELS, args))
    assert {row["place"]: row["value"] for row in got["settings"]} == found
    assert got["settingsTotal"] == len(found) and got["unmatchedNames"] == []


def test_a_colour_curve_is_marked(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    writes(monkeypatch, {"correct_node": GRADE.encode()})
    got = result(rig.do(CHANNELS, {"target": ACTION, "names": ["red", "master/gain"]}))
    assert [(c["place"] == RED, c.get("isCurve", False)) for c in got["channels"]] == [
        (True, True),
        (False, False),
    ]


def test_a_channel_that_cannot_be_read_is_named(mask: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    writes(monkeypatch, {"mask": MASK.replace("Size 3", "Size 7", 1).encode()})
    env = mask.do(CHANNELS, {"target": inner("axis1")})
    got = result(env)
    assert got["unparsed"][0]["name"] == "position/x" and "7 keys" in got["unparsed"][0]["reason"]
    assert any("could not be read" in note for note in env["degraded"])


def test_a_file_that_is_not_text_is_named_and_a_setup_without_text_is_refused(
    mask: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    writes(monkeypatch, {"mask": MASK.encode(), "bin": b"\xff\xfe"})
    assert result(mask.do(CHANNELS, {"target": ACTION}))["notText"] == ["bin"]
    writes(monkeypatch, {"bin": b"\xff\xfe"})
    env = mask.do(CHANNELS, {"target": ACTION})
    assert (env["ok"], env["errorCode"]) == (False, "PRECONDITION_UNMET")
    assert nothing_left(mask)


@pytest.mark.parametrize(
    ("op", "target"), [(CHANNELS, ACTION), (CHANNELS, inner("axis1")), (SHAPE, inner("gmask1"))]
)
def test_an_unreadable_main_file_is_said_and_not_taken_for_a_missing_node(
    mask: Rig, monkeypatch: pytest.MonkeyPatch, op: str, target: dict[str, Any]
) -> None:
    writes(monkeypatch, {"mask": MASK.encode() + b"\xe9", "mask_node": b"<Setup/>"})
    env = mask.do(op, {"target": target})
    said = env["error"] if target is not ACTION else " ".join(env["degraded"])
    assert env["ok"] is (target is ACTION)
    assert "not UTF-8 text" in said and "mask" in said


def test_a_setup_that_stops_in_the_middle_is_refused(
    mask: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    writes(monkeypatch, {"mask": MASK[: MASK.index("\t\tTrackable")].encode()})
    env = mask.do(CHANNELS, {"target": ACTION})
    assert (env["ok"], env["errorCode"]) == (False, "PRECONDITION_UNMET")
    assert "ends inside" in env["error"]


def test_a_shape_is_read_from_a_file_with_windows_line_ends(
    mask: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    writes(monkeypatch, {"mask": MASK.replace("\n", "\r\n").encode()})
    assert len(result(mask.do(SHAPE, {"target": inner("gmask1")}))["points"]) == 4


@pytest.mark.parametrize(
    ("files", "returned"), [({}, True), ({"mask": MASK.encode()}, False), ({}, None)]
)
def test_a_save_that_failed_or_wrote_nothing_is_an_error(
    mask: Rig, monkeypatch: pytest.MonkeyPatch, files: dict[str, bytes], returned: Any
) -> None:
    writes(monkeypatch, files, returned)
    env = mask.do(CHANNELS, {"target": ACTION})
    assert (env["ok"], env["errorCode"]) == (False, "FLAME_API_ERROR")
    assert nothing_left(mask)


def test_an_inner_node_the_file_does_not_have_is_refused(mask: Rig) -> None:
    env = mask.do(CHANNELS, {"target": inner("light9")})
    assert (env["ok"], env["errorCode"]) == (False, "PRECONDITION_UNMET")
    assert "light9" in env["error"]


def test_the_shape_is_read_in_the_numbers_of_the_file(mask: Rig) -> None:
    got = result(mask.do(SHAPE, {"target": inner("gmask1")}))
    assert got["frameSize"] == {"width": 1920, "height": 1080}
    assert got["points"][0] == {"x": -10, "y": -10, "in": [180, 5], "out": [0, 5]}
    assert len(got["points"]) == 4 and got["shapeFrames"] == [5, 9]
    assert got["units"] == "setup" and "shapes" not in got
    assert nothing_left(mask)


def test_the_keyed_shapes_are_read_when_asked_for(
    mask: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = {"target": inner("gmask1"), "keyed_shapes": True}
    got = result(mask.do(SHAPE, args))
    assert [(s["frame"], s["index"], len(s["points"])) for s in got["shapes"]] == [
        (5, 0, 4),
        (9, 1, 4),
    ]
    monkeypatch.setattr(ops, "MAX_POINTS", 5)
    got = result(mask.do(SHAPE, args))
    assert [s["frame"] for s in got["shapes"]] == [5] and got["shapesOmitted"] == [9]


def test_a_node_that_is_not_a_mask_has_no_shape(mask: Rig) -> None:
    env = mask.do(SHAPE, {"target": inner("axis1")})
    assert (env["ok"], env["errorCode"]) == (False, "PRECONDITION_UNMET")
    assert "no GMask named" in env["error"]


def test_what_the_points_do_not_say_is_read_too(mask: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    got = mask.do(SHAPE, {"target": inner("gmask1")})
    said = ("closed", "inverted", "hasOffsets", "otherSettings")
    assert [got["result"][k] for k in said] == [True, False, False, {}] and not got["degraded"]
    text = mask_text(AXIS, gmask("gmask1", offsets=[(0, 0, 3, 0, 0, 0)] * 4))
    lines = "\t\tInvert yes\n\t\tClosure 0\n\t\tBlendModel 0\n\t\tVertexTuple"
    writes(monkeypatch, {"mask": text.replace("\t\tVertexTuple", lines).encode()})
    got = mask.do(SHAPE, {"target": inner("gmask1")})
    assert [got["result"][k] for k in said] == [False, True, True, {"BlendModel": "0"}]
    assert len(got["degraded"]) == 3
