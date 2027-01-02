"""Tests for `action.disconnect`, `action.delete_node`, `action.add_media`, `action.import_fbx` and
the links `action.list_nodes` returns, over the fake Flame tree. What a real Flame answers is
measured by scripts/p7_action_edit_e2e.py."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from fake_media_tree import PyActionNode, PyCoNode
from journal_test_helpers import BG1, Rig, make_rig
from rig_fixtures import rig_fixture
from test_ops_action_p23b import (
    ACTION,
    BLUR,
    action_node,
    inner,
    inner_names,
    left_nothing_behind,
    second_action,
    sent,
)

rig = rig_fixture(make_rig)


@pytest.fixture
def linked(rig: Rig) -> PyActionNode:
    """axis1 -> axis2 -> gmask1, and gmask1 as the mask of surface1."""
    action = action_node(rig)
    action.nodes = [PyCoNode("Default", "Camera"), PyCoNode("Perspective", "Camera")]
    kinds = {"axis1": "Axis", "axis2": "Axis", "gmask1": "GMask", "surface1": "Surface"}
    made = {name: PyCoNode(name, kind) for name, kind in kinds.items()}
    action.nodes += made.values()
    action.connect_nodes(made["axis1"], made["axis2"], "Default")
    action.connect_nodes(made["axis2"], made["gmask1"], "Default")
    action.connect_nodes(made["gmask1"], made["surface1"], "GMask")
    return action


def make_current(rig: Rig) -> None:
    rig.flame._desktop.current_batch_group.set_value(rig.handles["bg1"])


def make_another_current(rig: Rig) -> None:
    rig.flame._desktop.current_batch_group.set_value(rig.handles["bg2"])


def links(rig: Rig) -> list[tuple[str, str, str]]:
    env = rig.do("action.list_nodes", {"target": ACTION})
    assert env["ok"] is True, env
    return [(x["parent"], x["child"], x["linkType"]) for x in env["result"]["links"]]


CHAIN = [("axis1", "axis2", "default"), ("axis2", "gmask1", "default")]
MASK = ("gmask1", "surface1", "gmask")


def test_list_nodes_returns_every_link_with_its_type(rig: Rig, linked: PyActionNode) -> None:
    assert links(rig) == [*CHAIN, MASK]


def test_list_nodes_names_what_it_could_not_read(rig: Rig, linked: PyActionNode) -> None:
    del linked.media_nodes
    result = rig.do("action.list_nodes", {"target": ACTION})["result"]
    assert result["mediaNodes"] is None and result["links"]
    assert [text.split(":")[0] for text in result["unreadable"]] == ["mediaNodes"]


def test_disconnect_cuts_the_link_of_that_type_and_leaves_the_others(
    rig: Rig, linked: PyActionNode
) -> None:
    args = {"parent": inner("gmask1"), "child": inner("surface1"), "link_type": "GMask"}
    env = rig.do("action.disconnect", args)
    assert env["ok"] is True, env
    assert env["result"]["disconnected"] is True
    assert (env["result"]["linksOfChild"], env["result"]["alsoCut"]) == ([], [])
    assert links(rig) == CHAIN
    assert rig.do("journal.revert", {"group": env["journal"]["group"]})["ok"] is True


def test_create_node_says_where_flame_linked_what_it_made(rig: Rig, linked: PyActionNode) -> None:
    made = PyCoNode("mask9", "GMask")

    def create_under_the_surface(node_type: str) -> PyCoNode:
        linked.nodes.append(made)
        surface = next(n for n in linked.nodes if n.name.get_value() == "surface1")
        linked.connect_nodes(surface, made, "Default")
        return made

    linked.create_node = create_under_the_surface  # type: ignore[method-assign]
    env = rig.do("action.create_node", {"target": ACTION, "type": "GMask"})
    assert env["result"]["links"] == [
        {"parent": "surface1", "child": "mask9", "linkType": "default"}
    ]


def test_a_link_that_is_not_there_is_refused_before_a_checkpoint(
    rig: Rig, linked: PyActionNode
) -> None:
    env = rig.do("action.disconnect", {"parent": inner("gmask1"), "child": inner("surface1")})
    assert env["errorCode"] == "PRECONDITION_UNMET" and "no 'default' link" in env["error"]
    assert env["result"]["links"] == [
        {"parent": "gmask1", "child": "surface1", "linkType": "gmask"}
    ]
    assert left_nothing_behind(rig)


def test_disconnect_that_leaves_the_link_is_a_silent_noop(rig: Rig, linked: PyActionNode) -> None:
    linked.disconnect_makes_nothing = True
    env = rig.do("action.disconnect", {"parent": inner("axis1"), "child": inner("axis2")})
    assert env["errorCode"] == "SILENT_NOOP" and env["result"]["disconnected"] is False


def test_disconnect_refuses_an_unknown_link_type_and_two_actions(
    rig: Rig, linked: PyActionNode
) -> None:
    ends = {"parent": inner("axis1"), "child": inner("axis2")}
    env = rig.do("action.disconnect", {**ends, "link_type": "glue"})
    assert env["errorCode"] == "INVALID_ARGS"
    other = inner("Default", second_action(rig))
    env = rig.do("action.disconnect", {**ends, "child": other})
    assert env["errorCode"] == "PRECONDITION_UNMET"
    assert left_nothing_behind(rig)


def test_delete_node_removes_it_and_names_the_children_left(rig: Rig, linked: PyActionNode) -> None:
    env = rig.do("action.delete_node", {"target": inner("axis2")})
    assert env["ok"] is True, env
    result = env["result"]
    assert (result["deleted"], result["orphaned"]) == ("axis2", ["gmask1"])
    assert [(x["parent"], x["child"]) for x in result["links"]] == [p[:2] for p in CHAIN]
    assert "axis2" not in inner_names(rig) and links(rig) == [MASK]


@pytest.mark.parametrize("camera", ["Default", "Perspective"])
def test_the_two_fixed_cameras_are_not_deleted(rig: Rig, linked: PyActionNode, camera: str) -> None:
    env = rig.do("action.delete_node", {"target": inner(camera)})
    assert env["errorCode"] == "PRECONDITION_UNMET" and "keeps its camera" in env["error"]
    assert left_nothing_behind(rig)


def test_delete_of_a_node_that_is_not_there_runs_nothing(rig: Rig, linked: PyActionNode) -> None:
    env = rig.do("action.delete_node", {"target": inner("nope")})
    assert env["errorCode"] == "SELECTOR_EMPTY" and left_nothing_behind(rig)


def test_a_node_still_there_after_the_delete_is_a_silent_noop(
    rig: Rig, linked: PyActionNode
) -> None:
    linked.delete_makes_nothing = True
    env = rig.do("action.delete_node", {"target": inner("axis1")})
    assert env["errorCode"] == "SILENT_NOOP" and env["result"]["deleted"] is None


def test_add_media_makes_a_layer_under_the_name_given(rig: Rig) -> None:
    make_current(rig)
    env = rig.do("action.add_media", {"target": ACTION, "name": "plate"})
    assert env["ok"] is True, env
    result = env["result"]
    assert (result["media"], result["inputSockets"]) == ("plate", ["Front", "Matte"])
    assert sorted(row["type"] for row in result["added"]) == ["Axis", "Surface"]
    listing = rig.do("action.list_nodes", {"target": ACTION})["result"]
    assert listing["mediaNodes"] == ["plate"]
    assert not env.get("degraded")


def test_a_media_name_another_node_has_is_said(rig: Rig) -> None:
    make_current(rig)
    other = second_action(rig)
    assert rig.do("action.add_media", {"target": ACTION})["result"]["media"] == "media1"
    env = rig.do("action.add_media", {"target": other})
    assert env["ok"] is True and "does not tell them apart" in str(env["degraded"])


@pytest.mark.parametrize("char", ["\n", "\t", "\x00", "\x1b", "\x7f"])
@pytest.mark.parametrize(
    ("op", "args"),
    [
        ("node.create", {"target": BG1, "type": "Blur", "name": "a%sb"}),
        ("action.add_media", {"target": ACTION, "name": "a%sb"}),
        ("node.set_attributes", {"target": ACTION, "values": {"name": "a%sb"}}),
        (
            "action.set_attributes",
            {
                "target": {"kind": "action_node", "node": ACTION, "name": "axis1"},
                "values": {"name": "a%sb"},
            },
        ),
    ],
)
def test_a_node_name_with_a_control_character_is_refused_and_nothing_is_sent(
    rig: Rig, op: str, args: dict[str, Any], char: str
) -> None:
    def filled(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: filled(item) for key, item in value.items()}
        return value.replace("%s", char) if isinstance(value, str) else value

    env = rig.do(op, filled(args))
    assert env["ok"] is False and env["errorCode"] == "INVALID_ARGS", env
    assert f"U+{ord(char):04X}" in env["error"] and char not in env["error"]
    assert rig.exec.calls == [] and rig.records() == []


def test_revert_puts_back_an_old_name_that_has_a_control_character(rig: Rig) -> None:
    node = action_node(rig)
    old = "act\n1"
    node.name.set_value(old)
    env = rig.do(
        "node.set_attributes", {"target": {**ACTION, "name": old}, "values": {"name": "clean"}}
    )
    assert env["ok"] is True, env
    back = rig.do("journal.revert", {"group": env["journal"]["group"]})
    assert back["ok"] is True, back
    assert node.name.get_value() == old


def test_a_comment_of_a_node_may_have_lines(rig: Rig) -> None:
    env = rig.do("node.set_attributes", {"target": ACTION, "values": {"note": "one\ntwo"}})
    assert "control character" not in str(env.get("error"))


def test_add_media_refuses_a_name_that_is_taken(rig: Rig) -> None:
    make_current(rig)
    env = rig.do("action.add_media", {"target": ACTION, "name": "blur1"})
    assert env["errorCode"] == "INVALID_ARGS" and left_nothing_behind(rig)


@pytest.mark.parametrize("name", ["layer1", "layer_10", "7"])
def test_add_media_refuses_a_name_flame_changes(rig: Rig, name: str) -> None:
    make_current(rig)
    env = rig.do("action.add_media", {"target": ACTION, "name": name})
    assert env["errorCode"] == "INVALID_ARGS", env
    assert "another name" in env["error"] and env["result"] == {"ran": False}
    assert rig.exec.calls == [] and rig.records() == []


@pytest.mark.parametrize("name", ["plate1", "shot_010", "bg_v2", "layer1_bg"])
def test_add_media_takes_another_name_with_a_number(rig: Rig, name: str) -> None:
    make_current(rig)
    env = rig.do("action.add_media", {"target": ACTION, "name": name})
    assert env["ok"] is True and env["result"]["media"] == name, env


@pytest.fixture
def scene(tmp_path: Path) -> str:
    path = tmp_path / "scene.fbx"
    path.write_text("fbx")
    return str(path)


@pytest.mark.parametrize("op", ["action.add_media", "action.import_fbx"])
def test_a_group_that_is_not_current_is_refused_before_a_checkpoint(
    rig: Rig, scene: str, op: str
) -> None:
    make_another_current(rig)
    extra: dict[str, Any] = {"path": scene} if op == "action.import_fbx" else {}
    env = rig.do(op, {"target": ACTION, **extra})
    assert env["errorCode"] == "PRECONDITION_UNMET" and "current" in env["error"]
    assert op not in sent(rig) and left_nothing_behind(rig)
    env = rig.do(op, {"target": BLUR, **extra})
    assert env["errorCode"] == "SELECTOR_TYPE"


def test_import_fbx_lists_what_came_in(rig: Rig, scene: str) -> None:
    make_current(rig)
    env = rig.do("action.import_fbx", {"target": ACTION, "path": scene, "lights": False})
    assert env["ok"] is True, env
    assert [row["type"] for row in env["result"]["added"]] == ["Axis", "Camera 3D"]
    assert [x["linkType"] for x in env["result"]["links"]] == ["default"]
    [(path, options)] = action_node(rig).import_calls
    assert path == scene
    assert options == {
        "cameras": True,
        "lights": False,
        "models": True,
        "create_media": True,
        "unit_to_pixels": 10.0,
    }


def test_an_fbx_flame_cannot_read_is_an_error_with_its_words(rig: Rig, scene: str) -> None:
    make_current(rig)
    action_node(rig).import_fails = True
    env = rig.do("action.import_fbx", {"target": ACTION, "path": scene})
    assert env["errorCode"] == "FLAME_API_ERROR" and "Could not import" in env["error"]


@pytest.mark.parametrize(
    ("args", "code"),
    [
        ({"path": "scene.fbx"}, "INVALID_ARGS"),
        ({"path": "/nowhere/scene.abc"}, "INVALID_ARGS"),
        ({"path": "/nowhere/scene.fbx"}, "PRECONDITION_UNMET"),
        ({"path": "/nowhere/scene.fbx", "unit_to_pixels": 0}, "INVALID_ARGS"),
    ],
)
def test_a_bad_import_is_refused_without_asking_flame(
    rig: Rig, args: dict[str, Any], code: str
) -> None:
    env = rig.do("action.import_fbx", {"target": ACTION, **args})
    assert env["errorCode"] == code and sent(rig) == []


def test_the_four_ops_can_be_steps_of_one_plan(rig: Rig, linked: PyActionNode) -> None:
    make_current(rig)
    steps = [
        {"op": "action.disconnect", "args": {"parent": inner("axis1"), "child": inner("axis2")}},
        {"op": "action.delete_node", "args": {"target": inner("gmask1")}},
        {"op": "action.add_media", "args": {"target": ACTION, "name": "plate"}},
    ]
    env = rig.do("plan.run", {"steps": steps})
    assert env["ok"] is True, env
    assert "gmask1" not in inner_names(rig)


def test_a_link_the_check_could_not_read_is_looked_for_in_flame(
    rig: Rig, linked: PyActionNode, monkeypatch: pytest.MonkeyPatch
) -> None:
    real, calls = PyCoNode.parents, []

    def fails_once(self: PyCoNode, link_type: str = "Default") -> list[PyCoNode]:
        calls.append(link_type)
        if len(calls) == 1:
            raise RuntimeError("not now")
        return real(self, link_type)

    monkeypatch.setattr(PyCoNode, "parents", fails_once)
    env = rig.do("action.disconnect", {"parent": inner("gmask1"), "child": inner("surface1")})
    assert env["errorCode"] == "PRECONDITION_UNMET" and "nothing was cut" in env["error"]


def test_a_child_with_another_parent_is_not_called_orphaned(rig: Rig, linked: PyActionNode) -> None:
    by_name = {str(n.name.get_value()): n for n in linked.nodes}
    linked.connect_nodes(by_name["axis1"], by_name["gmask1"], "Default")
    env = rig.do("action.delete_node", {"target": inner("axis2")})
    assert env["ok"] is True and env["result"]["orphaned"] == []
    env = rig.do("action.delete_node", {"target": inner("gmask1")})
    assert env["result"]["orphaned"] == []


def test_other_nodes_gone_with_the_deleted_one_is_partial(rig: Rig, linked: PyActionNode) -> None:
    real = linked.delete_inner

    def takes_the_child_too(inner: PyCoNode) -> bool:
        linked.nodes = [n for n in linked.nodes if n.name.get_value() != "gmask1"]
        return real(inner)

    linked.delete_inner = takes_the_child_too  # type: ignore[method-assign]
    env = rig.do("action.delete_node", {"target": inner("axis2")})
    assert env["errorCode"] == "FLAME_API_ERROR" and "partial:" in env["error"]
    assert env["result"]["alsoRemoved"] == ["gmask1"]


def test_add_media_that_makes_nothing_is_a_silent_noop(rig: Rig) -> None:
    make_current(rig)
    action_node(rig).add_media = lambda: None  # type: ignore[method-assign]
    env = rig.do("action.add_media", {"target": ACTION})
    assert env["errorCode"] == "SILENT_NOOP" and env["result"]["media"] is None


def test_a_media_node_that_does_not_take_its_name_is_partial(rig: Rig) -> None:
    make_current(rig)
    action = action_node(rig)
    real = action.add_media

    def refuse(value: Any) -> None:
        raise RuntimeError("bad name")

    def stubborn() -> Any:
        made = real()
        assert made is not None
        made.name.set_value = refuse  # type: ignore[method-assign]
        return made

    action.add_media = stubborn  # type: ignore[method-assign]
    env = rig.do("action.add_media", {"target": ACTION, "name": "plate"})
    assert env["errorCode"] == "FLAME_API_ERROR" and "(bad name)" in env["error"]
    assert (env["result"]["media"], len(env["result"]["added"])) == ("media1", 2)
