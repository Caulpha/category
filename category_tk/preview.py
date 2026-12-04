"""Markdown preview helpers for the Tk frontend.

The Tk client deliberately avoids embedding a browser.  This module turns a
CommonMark document into a flat list of styled text runs that a ``tk.Text``
widget can render with tags.  It is UI-free so the conversion can be tested
without Tk or a display.
"""

from __future__ import annotations

from typing import Iterable

from markdown_it import MarkdownIt


Segment = tuple[tuple[str, ...], str]


def _inline_segments(children: Iterable[object], base: str = "") -> list[Segment]:
    """Convert inline markdown tokens into text runs."""
    segments: list[Segment] = []
    styles: list[str] = [base] if base else []
    for token in children:
        kind = token.type
        if kind == "text":
            tags = tuple(styles)
            segments.append((tags, token.content))
        elif kind == "code_inline":
            tags = tuple([*styles, "code"])
            segments.append((tags, token.content))
        elif kind == "strong_open":
            styles.append("strong")
        elif kind == "strong_close":
            if "strong" in styles:
                styles.remove("strong")
        elif kind == "em_open":
            styles.append("em")
        elif kind == "em_close":
            if "em" in styles:
                styles.remove("em")
        elif kind in {"link_open", "link_close"}:
            pass
        elif kind == "softbreak":
            segments.append((tuple(styles), " "))
        elif kind == "hardbreak":
            segments.append((tuple(styles), "\n"))
        elif kind == "image":
            segments.append((tuple(styles), token.content))
        elif kind in {"html_inline", "html_block"}:
            continue
    return segments


def preview_segments(source: str) -> list[Segment]:
    """Return styled runs for *source* that can be inserted into a Text widget."""
    if not source:
        return []
    tokens = MarkdownIt("commonmark").parse(source)
    result: list[Segment] = []
    list_depth = 0
    ordered_depth = 0
    quote_depth = 0
    heading_level: str | None = None

    def append(tags: tuple[str, ...], text: str) -> None:
        if not text:
            return
        if text == "\n" and result and result[-1][1].endswith("\n"):
            return
        if text == "\n\n" and result and result[-1][1].endswith("\n\n"):
            return
        if text == "\n\n" and result and not result[-1][1].endswith("\n"):
            result.append((("body",), text))
            return
        result.append((tags, text))

    for index, token in enumerate(tokens):
        kind = token.type
        if kind in {"fence", "code_block"}:
            code = token.content
            if code and not code.endswith("\n"):
                code += "\n"
            append(("code",), code)
            if not code.endswith("\n\n"):
                append(("body",), "\n")
        elif kind == "heading_open":
            heading_level = token.tag[1:] if token.tag.startswith("h") else "1"
            append((f"h{heading_level}",), "\n")
        elif kind == "heading_close":
            heading_level = None
            append(("body",), "\n")
        elif kind == "paragraph_open":
            if quote_depth:
                append(("quote",), "│ " * quote_depth)
        elif kind == "paragraph_close":
            append(("body",), "\n" if getattr(token, "hidden", False) else "\n\n")
        elif kind == "blockquote_open":
            quote_depth += 1
        elif kind == "blockquote_close":
            quote_depth = max(0, quote_depth - 1)
            append(("body",), "\n")
        elif kind == "bullet_list_open":
            list_depth += 1
        elif kind == "ordered_list_open":
            list_depth += 1
            ordered_depth += 1
        elif kind == "bullet_list_close":
            list_depth = max(0, list_depth - 1)
            append(("body",), "\n")
        elif kind == "ordered_list_close":
            list_depth = max(0, list_depth - 1)
            ordered_depth = max(0, ordered_depth - 1)
            append(("body",), "\n")
        elif kind == "list_item_open":
            marker = "• " if ordered_depth == 0 else "1. "
            append(("bullet",), "  " * max(0, list_depth - 1) + marker)
        elif kind == "list_item_close":
            append(("body",), "\n")
        elif kind == "inline":
            base = f"h{heading_level}" if heading_level else ""
            for tags, text in _inline_segments(token.children or [], base=base):
                append(tags, text)
        elif kind == "hr":
            append(("body",), "─" * 32 + "\n")
        elif kind == "table_open":
            append(("body",), "\n")
        # HTML, math and other block types are left to the GTK renderer.
    if result:
        tags, text = result[0]
        result[0] = (tags, text.lstrip("\n"))
    return [(tags, text) for tags, text in result if text]


def plain_text(segments: Iterable[Segment]) -> str:
    """Flatten runs, useful for tests and accessibility/debug output."""
    return "".join(text for _tags, text in segments)
