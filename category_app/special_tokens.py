"""Single source of truth for inline Category special tokens.

The Markdown renderer and the Carpe source editor both use the patterns and
the scanner in this module.  Adding a token kind here makes it available to
both surfaces instead of teaching each parser a new regular expression.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

EMBED_RE = re.compile(r"\{\{multae:(\d+)(?:\|([^{}]*))?\}\}")
FILE_REF_RE = re.compile(r"\{\{(?:file|category):(\d+)\}\}")
CATEGORY_REF_RE = re.compile(r"\{\{category:(\d+)\}\}")
CALL_RE = re.compile(
    r"\{\{\s*call\s+pos\s*:\s*(?P<call_name>[^\s{}]+)\s*\}\}"
)


@dataclass(frozen=True)
class SpecialToken:
    """One recognised token, or one malformed ``{{…}}`` candidate."""

    kind: str
    start: int
    end: int
    raw: str
    valid: bool
    name: str | None = None
    sentences: str | None = None
    number: int | None = None
    options: str | None = None


VALID_TAG_NAME = "special-token"
INVALID_TAG_NAME = "special-token-invalid"


def ensure_token_tags(buffer: Any) -> tuple[Any, Any]:
    """Create (or reuse) the one valid/invalid tag pair on a TextBuffer."""
    table = buffer.get_tag_table()
    valid = table.lookup(VALID_TAG_NAME)
    if valid is None:
        valid = buffer.create_tag(
            VALID_TAG_NAME, background="#fff1b8", foreground="#4a3600"
        )
    invalid = table.lookup(INVALID_TAG_NAME)
    if invalid is None:
        invalid = buffer.create_tag(
            INVALID_TAG_NAME,
            background="#ffe1e1",
            foreground="#7a1d1d",
            underline=4,
        )
    return valid, invalid


def apply_token_tags(buffer: Any, text: str) -> None:
    """Apply the shared highlight to every token in text.

    This is display-only: it never inserts marker characters into the buffer.
    """
    valid, invalid = ensure_token_tags(buffer)
    start = buffer.get_start_iter()
    end = buffer.get_end_iter()
    buffer.remove_tag(valid, start, end)
    buffer.remove_tag(invalid, start, end)
    for token in scan_special_tokens(text):
        token_start = buffer.get_iter_at_offset(token.start)
        token_end = buffer.get_iter_at_offset(token.end)
        if token_start.get_offset() >= token_end.get_offset():
            continue
        buffer.apply_tag(valid if token.valid else invalid, token_start, token_end)


def _skip_space(text: str, index: int) -> int:
    while index < len(text) and text[index] in " \t\r\n":
        index += 1
    return index


def _escaped(text: str, index: int) -> bool:
    """Return True when the brace at index is escaped by a backslash."""
    backslashes = 0
    cursor = index - 1
    while cursor >= 0 and text[cursor] == "\\":
        backslashes += 1
        cursor -= 1
    return backslashes % 2 == 1


def _parse_position(text: str, start: int) -> SpecialToken | None:
    r"""Parse ``{{pos:name}{sentences}}`` with balanced inner braces.

    The sentence is often KaTeX, so a plain ``[^{}]*`` body stops at the first
    ``\mathbf{...}`` group.  Counting balanced (non-escaped) braces keeps the
    whole expression inside one token.
    """
    if not text.startswith("{{", start):
        return None
    index = _skip_space(text, start + 2)
    if text[index : index + 3] != "pos":
        return None
    index += 3
    if index < len(text) and text[index] not in " \t\r\n:":
        return None
    index = _skip_space(text, index)
    if index >= len(text) or text[index] != ":":
        return None
    index = _skip_space(text, index + 1)
    name_start = index
    while index < len(text) and text[index] not in " \t\r\n{}":
        index += 1
    if index == name_start:
        return None
    name = text[name_start:index]
    index = _skip_space(text, index)
    if index >= len(text) or text[index] != "}":
        return None
    index = _skip_space(text, index + 1)
    if index >= len(text) or text[index] != "{":
        return None

    sentence_start = index + 1
    index = sentence_start
    depth = 1
    sentence_end = -1
    while index < len(text):
        char = text[index]
        if char == "\n":
            return None
        if char == "{" and not _escaped(text, index):
            depth += 1
        elif char == "}" and not _escaped(text, index):
            depth -= 1
            if depth == 0:
                sentence_end = index
                index += 1
                break
        index += 1
    if sentence_end < 0:
        return None
    index = _skip_space(text, index)
    if index >= len(text) or text[index] != "}":
        return None
    end = index + 1
    return SpecialToken(
        "pos",
        start,
        end,
        text[start:end],
        True,
        name=name,
        sentences=text[sentence_start:sentence_end],
    )


def _valid_tokens(text: str) -> list[SpecialToken]:
    tokens: list[SpecialToken] = []
    for match in EMBED_RE.finditer(text):
        tokens.append(
            SpecialToken(
                "multae",
                match.start(),
                match.end(),
                match.group(0),
                True,
                number=int(match.group(1)),
                options=match.group(2),
            )
        )
    for match in FILE_REF_RE.finditer(text):
        raw = match.group(0)
        kind = "category" if raw.startswith("{{category:") else "file"
        tokens.append(
            SpecialToken(
                kind,
                match.start(),
                match.end(),
                raw,
                True,
                number=int(match.group(1)),
            )
        )
    for match in CALL_RE.finditer(text):
        tokens.append(
            SpecialToken(
                "call",
                match.start(),
                match.end(),
                match.group(0),
                True,
                name=match.group("call_name"),
            )
        )

    cursor = 0
    while True:
        opening = text.find("{{", cursor)
        if opening < 0:
            break
        token = _parse_position(text, opening)
        if token is None:
            cursor = opening + 2
            continue
        tokens.append(token)
        cursor = token.end

    tokens.sort(key=lambda token: token.start)
    deduped: list[SpecialToken] = []
    last_end = -1
    for token in tokens:
        if token.start < last_end:
            continue
        deduped.append(token)
        last_end = token.end
    return deduped


def _invalid_tokens(
    text: str, start: int, end: int
) -> list[SpecialToken]:
    """Report ``{{…}}``-shaped text that no valid pattern accepted.

    A missing closing brace is highlighted only to the end of its line: a
    half-written token in a note should not paint the rest of the document
    red and hide everything else.
    """
    tokens: list[SpecialToken] = []
    cursor = start
    while True:
        opening = text.find("{{", cursor, end)
        if opening < 0:
            break
        closing = text.find("}}", opening + 2, end)
        line_end = text.find("\n", opening, end)
        if closing < 0 or (line_end >= 0 and line_end < closing):
            stop = line_end if line_end >= 0 else end
        else:
            stop = closing + 2
        if stop <= opening:
            break
        tokens.append(
            SpecialToken("invalid", opening, stop, text[opening:stop], False)
        )
        cursor = stop
    return tokens


def scan_special_tokens(text: str) -> list[SpecialToken]:
    """Return valid tokens and malformed ``{{…}}`` candidates in text order."""
    tokens: list[SpecialToken] = []
    cursor = 0
    for token in _valid_tokens(text):
        tokens.extend(_invalid_tokens(text, cursor, token.start))
        tokens.append(token)
        cursor = token.end
    tokens.extend(_invalid_tokens(text, cursor, len(text)))
    return tokens
