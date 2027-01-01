"""Tests which names are offered in place of one that cannot be written."""

from __future__ import annotations

from flame_mcp import setup_names

NAMES = ["master/hue_shift", "master/red/gain", "master/gain", "shadows/gain", "luminance"]


def test_the_name_with_the_same_words_comes_first() -> None:
    assert setup_names.near("Master Gain", NAMES)[0] == "master/gain"


def test_a_misspelled_name_is_found() -> None:
    assert setup_names.near("luminence", NAMES) == ["luminance"]


def test_what_all_places_share_does_not_count() -> None:
    assert setup_names.near("State/A/Channel:zzz", ["State/B/Channel:gain", "State/Mode"]) == []


def test_no_more_than_a_few_are_offered() -> None:
    names = [f"layer{i}/gain" for i in range(20)]
    assert len(setup_names.near("gain", names)) == setup_names.MAX_NEAR


def test_an_empty_or_unlike_name_offers_nothing() -> None:
    assert setup_names.did_you_mean("", NAMES) == setup_names.did_you_mean("zzz", NAMES) == ""


def test_a_long_list_says_how_many_more() -> None:
    text = setup_names.listed([f"c{i}" for i in range(12)])
    assert text.endswith("'c9' and 2 more") and "c10" not in text
