from __future__ import annotations

from category_tk.editor_ops import find_matches, replace_all


def test_find_matches_is_case_insensitive_by_default() -> None:
    assert find_matches("Alpha alpha ALPHA", "alpha") == [(0, 5), (6, 11), (12, 17)]


def test_find_matches_respects_case_and_avoid_empty_needle() -> None:
    assert find_matches("Alpha alpha", "alpha", match_case=True) == [(6, 11)]
    assert find_matches("anything", "") == []


def test_replace_all_counts_and_preserves_case_of_untouched_text() -> None:
    text, count = replace_all("one two ONE", "one", "1", match_case=False)
    assert text == "1 two 1"
    assert count == 2


def test_replace_all_no_match_returns_same_text() -> None:
    text, count = replace_all("hello", "world", "x")
    assert text == "hello"
    assert count == 0
