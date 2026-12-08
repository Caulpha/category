from __future__ import annotations

import gi

gi.require_version("GtkSource", "5")

from gi.repository import GtkSource  # noqa: E402

from category_app.special_tokens import (  # noqa: E402
    apply_token_tags,
    ensure_token_tags,
    scan_special_tokens,
)


def test_scanner_recognises_every_token_kind() -> None:
    text = (
        "{{multae:3|w=120}} {{file:4}} {{category:5}} "
        "{{pos:intro}{**重点**位置}} {{call pos: intro}}"
    )
    tokens = scan_special_tokens(text)

    assert [token.kind for token in tokens] == [
        "multae",
        "file",
        "category",
        "pos",
        "call",
    ]
    assert all(token.valid for token in tokens)
    assert tokens[0].number == 3
    assert tokens[0].options == "w=120"
    assert tokens[2].number == 5
    assert tokens[3].name == "intro"
    assert tokens[3].sentences == "**重点**位置"
    assert tokens[4].name == "intro"


def test_scanner_marks_malformed_braces_without_hiding_the_next_token() -> None:
    text = "{{bad}} {{file:x}} {{pos:a}} {{call pos: }} {{file:2}}"
    tokens = scan_special_tokens(text)

    assert [token.valid for token in tokens] == [
        False,
        False,
        False,
        False,
        True,
    ]
    assert tokens[-1].kind == "file"
    assert tokens[-1].number == 2


def test_unclosed_token_is_limited_to_its_line() -> None:
    text = "before {{pos:a}{unclosed\n{{file:2}}"
    tokens = scan_special_tokens(text)

    assert tokens[0].valid is False
    assert tokens[0].raw == "{{pos:a}{unclosed"
    assert tokens[1].valid is True
    assert tokens[1].kind == "file"


def _tags_at(buffer: GtkSource.Buffer, offset: int) -> set[str]:
    iterator = buffer.get_iter_at_offset(offset)
    return {tag.get_property("name") for tag in iterator.get_tags()}


def test_editor_applies_one_valid_style_and_one_invalid_style() -> None:
    buffer = GtkSource.Buffer()
    buffer.set_text(
        "{{multae:1}} {{file:2}} {{pos:x}{ok}} {{call pos: x}} {{file:bad}}"
    )
    apply_token_tags(
        buffer,
        buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True),
    )

    assert _tags_at(buffer, 2) == {"special-token"}
    assert _tags_at(buffer, 17) == {"special-token"}
    assert _tags_at(buffer, buffer.get_end_iter().get_offset() - 2) == {
        "special-token-invalid"
    }


def test_editor_replaces_old_token_tags_when_text_changes() -> None:
    buffer = GtkSource.Buffer()
    buffer.set_text("{{file:1}}")
    ensure_token_tags(buffer)
    apply_token_tags(buffer, "{{file:1}}")
    buffer.set_text("plain")
    apply_token_tags(buffer, "plain")

    assert _tags_at(buffer, 0) == set()


def test_position_token_accepts_nested_katex_braces() -> None:
    text = (
        r"$Attn(\mathbf{Z}_\ell)=\sigma(\frac{\mathbf{Q}_\ell "
        r"\mathbf{K}_\ell^T}{\sqrt{d+K}+\mathbf M})\mathbf{V}_\ell "
        r"{{pos: Transformer中的W}{\mathbf{W}_{P,\ell}}}$"
    )
    tokens = scan_special_tokens(text)

    assert len(tokens) == 1
    assert tokens[0].kind == "pos"
    assert tokens[0].valid is True
    assert tokens[0].name == "Transformer中的W"
    assert tokens[0].sentences == r"\mathbf{W}_{P,\ell}"


def test_position_token_ignores_escaped_braces() -> None:
    tokens = scan_special_tokens(r"{{pos:escaped}{a\{b\}}}")
    assert len(tokens) == 1
    assert tokens[0].sentences == r"a\{b\}"


def test_call_token_sentence_form_is_valid_and_multiline() -> None:
    text = "{{call pos: name}{第一行\n第二行}}"
    tokens = scan_special_tokens(text)
    assert len(tokens) == 1
    assert tokens[0].kind == "call"
    assert tokens[0].valid is True
    assert tokens[0].name == "name"
    assert tokens[0].sentences == "第一行\n第二行"


def test_call_token_sentence_must_not_be_empty() -> None:
    for text in ("{{call pos: name}{}}", "{{call pos: name}{\n  }}"):
        tokens = scan_special_tokens(text)
        assert len(tokens) == 1
        assert tokens[0].kind == "invalid"
        assert tokens[0].valid is False


def test_legacy_call_token_has_no_sentences() -> None:
    tokens = scan_special_tokens("{{call pos: name}}")
    assert len(tokens) == 1
    assert tokens[0].valid is True
    assert tokens[0].sentences is None


def test_editor_highlights_a_multiline_call_sentence() -> None:
    text = "{{call pos: name}{第一行\n第二行}}"
    buffer = GtkSource.Buffer()
    buffer.set_text(text)
    apply_token_tags(buffer, text)

    assert _tags_at(buffer, 0) == {"special-token"}
    assert _tags_at(buffer, len(text) - 1) == {"special-token"}
