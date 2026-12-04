"""Tests for the Tk Markdown preview converter (no display required)."""

from __future__ import annotations

from category_tk.preview import plain_text, preview_segments


def tags_for(segments, text):
    return [tags for tags, run in segments if run == text]


def test_preview_styles_headings_and_inline_markup():
    segments = preview_segments("# Title\n\nHello **bold** and `code`.\n")
    text = plain_text(segments)
    assert "Title" in text
    assert "Hello bold and code." in text
    assert ("h1",) in tags_for(segments, "Title")
    assert ("strong",) in tags_for(segments, "bold")
    assert ("code",) in tags_for(segments, "code")


def test_preview_renders_tight_and_nested_lists():
    segments = preview_segments("- one\n- two\n  - three\n")
    text = plain_text(segments)
    assert "• one" in text
    assert "• two" in text
    assert "• three" in text
    assert any(tags == ("bullet",) for tags, _run in segments)


def test_preview_renders_code_and_quote_blocks():
    segments = preview_segments("> quoted\n\n```python\nprint(1)\n```\n")
    text = plain_text(segments)
    assert "│ quoted" in text
    assert "print(1)" in text
    assert ("code",) in tags_for(segments, "print(1)\n")


def test_preview_ignores_raw_html_and_handles_empty_input():
    assert preview_segments("") == []
    segments = preview_segments("<span>raw</span>\n\nvisible\n")
    assert "<span>" not in plain_text(segments)
    assert "visible" in plain_text(segments)
