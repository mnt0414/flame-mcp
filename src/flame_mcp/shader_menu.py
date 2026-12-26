"""The titles of the one menu of a Matchbox shader, from the description saved beside its setup.

A setup keeps the menus and switches of a shader without a name, in an order that is not the one of
the description. So a title is sure only when both have exactly one of them. A shader that is one
`.mx` file has no description to read."""

from __future__ import annotations

import re
from collections.abc import Collection
from typing import Final

from flame_mcp.menu_titles import Titles
from flame_mcp.setup_places import Element, SetupFormatError, tree

_UNNAMED: Final[re.Pattern[str]] = re.compile(r"State/ShaderParameters/Parameter(\[\d+\])?/value")


def _all(element: Element, tag: str) -> list[Element]:
    found = [element] if element.tag == tag else []
    return found + [one for child in element.children for one in _all(child, tag)]


def only_menu(description: str, places: Collection[str]) -> tuple[str, Titles] | None:
    """(place, titles) of the menu; None when it is not sure which one it is."""
    unnamed = [place for place in places if _UNNAMED.fullmatch(place)]
    if len(unnamed) != 1:
        return None
    try:
        uniforms = {
            one.attributes.get("Name"): one
            for one in _all(tree(description.encode()), "Uniform")
            if one.attributes.get("ValueType") == "Popup" or one.attributes.get("Type") == "bool"
        }
        [uniform] = uniforms.values()
        titles = {
            int(entry.attributes["Value"]): entry.attributes["Title"]
            for entry in _all(uniform, "PopupEntry")
        }
    except (SetupFormatError, ValueError, KeyError):
        return None
    return (unnamed[0], titles) if titles else None
