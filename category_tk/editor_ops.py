"""Small, UI-free text search helpers used by the Tk editor."""

from __future__ import annotations


def find_matches(text: str, needle: str, *, match_case: bool = False) -> list[tuple[int, int]]:
    """Return non-overlapping (start, end) spans for literal matches."""
    if not needle:
        return []
    haystack = text if match_case else text.casefold()
    target = needle if match_case else needle.casefold()
    matches: list[tuple[int, int]] = []
    start = 0
    while True:
        index = haystack.find(target, start)
        if index < 0:
            return matches
        end = index + len(needle)
        matches.append((index, end))
        start = end


def replace_all(
    text: str, needle: str, replacement: str, *, match_case: bool = False
) -> tuple[str, int]:
    """Replace every literal occurrence and return (new_text, count)."""
    matches = find_matches(text, needle, match_case=match_case)
    if not matches:
        return text, 0
    pieces: list[str] = []
    cursor = 0
    for start, end in matches:
        pieces.append(text[cursor:start])
        pieces.append(replacement)
        cursor = end
    pieces.append(text[cursor:])
    return "".join(pieces), len(matches)
