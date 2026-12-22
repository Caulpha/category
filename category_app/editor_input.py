"""Pure helpers for editor quick-input snippets and auto-pairing.

This module deliberately avoids GTK imports.  The editable state and settings
normalisation live here so they remain directly unit-testable.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any

QUICK_INPUT_DEFAULT_KEY = "Tab"
QUICK_INPUT_KEY_MAX = 40
QUICK_INPUT_FROM_MAX = 80
QUICK_INPUT_TO_MAX = 1000
QUICK_INPUT_ITEMS_MAX = 200
QUICK_INPUT_CANDIDATE_LIMIT = 8
QUICK_INPUT_ENABLED_DEFAULT = True
AUTO_PAIR_ENABLED_DEFAULT = True

AUTO_PAIR_OPENERS = {
    "(": ")",
    "[": "]",
    "{": "}",
    '"': '"',
    "'": "'",
    "`": "`",
    "（": "）",
    "【": "】",
    "「": "」",
    "《": "》",
}
AUTO_PAIR_CLOSERS = {close: opener for opener, close in AUTO_PAIR_OPENERS.items()}
AUTO_PAIR_QUOTES = {'"', "'", "`"}

_SPECIAL_KEY_ALIASES = {
    "tab": "Tab",
    "enter": "Return",
    "return": "Return",
    "space": "space",
    "escape": "Escape",
    "esc": "Escape",
    "backspace": "BackSpace",
    "delete": "Delete",
    "insert": "Insert",
    "home": "Home",
    "end": "End",
    "pageup": "Page_Up",
    "page_up": "Page_Up",
    "pagedown": "Page_Down",
    "page_down": "Page_Down",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
}


def format_time_marker(now: datetime | None = None) -> str:
    """Return the local time as a parenthesized 24-hour ``HH:MM`` string."""
    moment = now if now is not None else datetime.now()
    return f"({moment:%H:%M})"


def insert_time_marker(buffer: Any, now: datetime | None = None) -> str:
    """Insert the current time marker at the buffer cursor as one undo step."""
    marker = format_time_marker(now)
    buffer.begin_user_action()
    try:
        buffer.insert_at_cursor(marker)
    finally:
        buffer.end_user_action()
    return marker


def normalize_quick_input_key(value: Any) -> str:
    """Return a non-empty, bounded accelerator string for the confirm key."""
    if not isinstance(value, str):
        return QUICK_INPUT_DEFAULT_KEY
    text = value.strip()
    if not text:
        return QUICK_INPUT_DEFAULT_KEY
    alias = _SPECIAL_KEY_ALIASES.get(text.casefold())
    if alias is not None:
        return alias
    return text[:QUICK_INPUT_KEY_MAX]


def normalize_quick_input_items(value: Any) -> list[dict[str, str]]:
    """Normalise a user-supplied snippet list.

    ``from`` is the abbreviation typed in the editor and ``to`` is the text
    substituted when the candidate is confirmed.  Invalid entries and
    case-insensitive duplicates are dropped, keeping the first occurrence.
    """
    if not isinstance(value, (list, tuple)):
        return []
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for raw in value:
        if not isinstance(raw, dict):
            continue
        source = raw.get("from")
        target = raw.get("to")
        if not isinstance(source, str) or not isinstance(target, str):
            continue
        source = source.strip()
        if not source:
            continue
        key = source.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "from": source[:QUICK_INPUT_FROM_MAX],
                "to": target[:QUICK_INPUT_TO_MAX],
            }
        )
        if len(out) >= QUICK_INPUT_ITEMS_MAX:
            break
    return out


def snippet_candidates(
    text_before_cursor: str,
    items: Iterable[dict[str, str]],
    *,
    limit: int = QUICK_INPUT_CANDIDATE_LIMIT,
) -> tuple[str, list[dict[str, str]]]:
    """Find abbreviation candidates for the end of ``text_before_cursor``.

    Returns ``(matched_suffix, candidates)``.  The suffix is the portion that
    would be replaced when a candidate is accepted.  Matching is
    case-insensitive, and the longest possible suffix always wins so that a
    more specific abbreviation is not shadowed by a shorter one.
    """
    normalised = normalize_quick_input_items(list(items))
    if not normalised or limit <= 0:
        return "", []
    source_lengths = {len(item["from"]) for item in normalised}
    max_source = max(source_lengths)
    head = text_before_cursor
    upper = min(len(head), max_source)
    for size in range(upper, 0, -1):
        suffix = head[-size:].casefold()
        matches = [
            item for item in normalised if item["from"].casefold().startswith(suffix)
        ]
        if matches:
            matches.sort(
                key=lambda item: (
                    len(item["from"]),
                    item["from"].casefold(),
                    item["to"],
                )
            )
            return head[-size:], matches[:limit]
    return "", []


def replacement_after_accept(
    text: str, cursor: int, token_length: int, replacement: str
) -> tuple[str, int]:
    """Return the text and caret offset after replacing the matched suffix."""
    start = max(0, cursor - max(0, token_length))
    return text[:start] + replacement + text[cursor:], start + len(replacement)


def auto_pair_insert(text: str, cursor: int, char: str) -> tuple[str, int] | None:
    """Plan a parenthesis/quote insertion, or ``None`` to let normal typing run.

    When the cursor is directly before the matching closing character, a
    closing quote is treated as a skip-over.  The caller handles selection
    wrapping separately because that needs both selection bounds.
    """
    close = AUTO_PAIR_OPENERS.get(char)
    if close is None:
        return None
    following = text[cursor : cursor + 1]
    if char in AUTO_PAIR_QUOTES:
        if following == char:
            return text, cursor + 1
        if following and (following.isalnum() or following == "_"):
            return None
    elif following == close:
        return None
    return text[:cursor] + char + close + text[cursor:], cursor + 1


def auto_pair_backspace(text: str, cursor: int) -> int | None:
    """If the caret is between a matching pair, return the deletion offset."""
    if cursor <= 0 or cursor >= len(text):
        return None
    before = text[cursor - 1]
    after = text[cursor]
    if AUTO_PAIR_OPENERS.get(before) == after:
        return cursor - 1
    return None
