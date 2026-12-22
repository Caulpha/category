from __future__ import annotations

from datetime import datetime

from category_app.editor_input import (
    AUTO_PAIR_ENABLED_DEFAULT,
    QUICK_INPUT_DEFAULT_KEY,
    QUICK_INPUT_ENABLED_DEFAULT,
    auto_pair_backspace,
    auto_pair_insert,
    format_time_marker,
    insert_time_marker,
    normalize_quick_input_items,
    normalize_quick_input_key,
    replacement_after_accept,
    snippet_candidates,
)


def test_quick_input_defaults_are_enabled_with_tab_confirmation() -> None:
    assert QUICK_INPUT_ENABLED_DEFAULT is True
    assert AUTO_PAIR_ENABLED_DEFAULT is True
    assert QUICK_INPUT_DEFAULT_KEY == "Tab"


def test_time_marker_is_parenthesized_24_hour_time() -> None:
    assert format_time_marker(datetime(2026, 1, 2, 3, 4)) == "(03:04)"
    assert format_time_marker(datetime(2026, 12, 19, 16, 6)) == "(16:06)"


def test_insert_time_marker_inserts_at_cursor_as_one_action() -> None:
    class Buffer:
        def __init__(self) -> None:
            self.events: list[str] = []
            self.inserted: list[str] = []

        def begin_user_action(self) -> None:
            self.events.append("begin")

        def insert_at_cursor(self, text: str) -> None:
            self.inserted.append(text)

        def end_user_action(self) -> None:
            self.events.append("end")

    buffer = Buffer()
    marker = insert_time_marker(buffer, datetime(2026, 12, 19, 16, 6))
    assert marker == "(16:06)"
    assert buffer.inserted == ["(16:06)"]
    assert buffer.events == ["begin", "end"]


def test_normalize_quick_input_key_accepts_friendly_special_keys() -> None:
    assert normalize_quick_input_key("tab") == "Tab"
    assert normalize_quick_input_key("enter") == "Return"
    assert normalize_quick_input_key("ctrl+j") == "ctrl+j"
    assert normalize_quick_input_key("") == "Tab"
    assert normalize_quick_input_key(None) == "Tab"


def test_normalize_quick_input_items_strips_and_deduplicates() -> None:
    items = normalize_quick_input_items(
        [
            {"from": " sig ", "to": "signature"},
            {"from": "SIG", "to": "shadowed"},
            {"from": "", "to": "ignored"},
            {"from": "ok", "to": "yes"},
            "bad",
        ]
    )
    assert items == [
        {"from": "sig", "to": "signature"},
        {"from": "ok", "to": "yes"},
    ]


def test_snippet_candidates_use_longest_suffix_and_prefix_matching() -> None:
    items = [
        {"from": "sig", "to": "signature"},
        {"from": "sig2", "to": "second"},
        {"from": "todo", "to": "[]"},
    ]
    token, matches = snippet_candidates("hello sig", items)
    assert token == "sig"
    assert [item["from"] for item in matches] == ["sig", "sig2"]

    token, matches = snippet_candidates("hello sig2", items)
    assert token == "sig2"
    assert [item["from"] for item in matches] == ["sig2"]

    token, matches = snippet_candidates("hello TO", items)
    assert token == "TO"
    assert [item["from"] for item in matches] == ["todo"]

    assert snippet_candidates("nothing", items) == ("", [])


def test_snippet_candidates_honor_limit() -> None:
    items = [{"from": f"a{i}", "to": str(i)} for i in range(20)]
    _token, matches = snippet_candidates("a", items, limit=3)
    assert len(matches) == 3


def test_replacement_after_accept_replaces_only_the_token() -> None:
    text, cursor = replacement_after_accept("say sig now", 7, 3, "signature")
    assert text == "say signature now"
    assert cursor == 13


def test_auto_pair_insert_handles_openers_quotes_and_closers() -> None:
    assert auto_pair_insert("", 0, "(") == ("()", 1)
    assert auto_pair_insert("x", 1, "[") == ("x[]", 2)
    assert auto_pair_insert("()", 1, "(") is None
    assert auto_pair_insert('""', 1, '"') == ('""', 2)
    assert auto_pair_insert("foo", 0, '"') is None
    assert auto_pair_insert("", 0, ")") is None


def test_auto_pair_backspace_removes_only_matching_pairs() -> None:
    assert auto_pair_backspace("()", 1) == 0
    assert auto_pair_backspace('""', 1) == 0
    assert auto_pair_backspace("(x)", 2) is None
    assert auto_pair_backspace("()", 0) is None
    assert auto_pair_backspace("()", 2) is None
