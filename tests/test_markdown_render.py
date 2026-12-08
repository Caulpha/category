from category_app import markdown_render


def test_preview_font_px_matches_default_setting():
    assert markdown_render.preview_font_px() == 15.0
    assert markdown_render.preview_font_px(13) == 15.0
    assert markdown_render.preview_font_px(20) == 23.08
    assert markdown_render.preview_font_px(8) == 9.23
    assert markdown_render.preview_font_px(24) == 27.69


def test_render_document_applies_font_size_and_exposes_live_setter():
    html = markdown_render.render_document("# 标题\n\n正文", font_size=20)
    assert "font-size: 23.08px" in html
    assert "window.__categorySetFontSize" in html
    # Untouched callers keep the historical default rendering size.
    default_html = markdown_render.render_document("正文")
    assert "font-size: 15px" in default_html
    assert "article { max-width: 1200px;" in default_html


def test_position_token_keeps_sentences_and_renders_inline_markdown():
    body = markdown_render.render_body("{{pos:intro}{**重点**位置}}")
    assert "<strong>重点</strong>位置" in body
    assert 'class="category-pos-target"' in body
    assert 'data-pos-target="intro"' in body
    assert body.count("intro") == 1


def test_call_token_renders_the_name_and_escapes_attributes():
    body = markdown_render.render_body('{{call pos: a"b}}')
    assert 'class="category-pos-call"' in body
    assert 'data-pos-call="a&quot;b"' in body
    assert ">a&quot;b</span>" in body


def test_render_document_exposes_position_navigation_history():
    html = markdown_render.render_document("{{pos:a}{x}} {{call pos: a}}")
    assert "category-pos-nav" in html
    assert "category-pos-back" in html
    assert "category-pos-forward" in html
    assert "Alt+←" in html
    assert "window.__categoryPosBack" in html
    assert "window.__categoryPosForward" in html
    assert "is-highlighted" in html


def test_malformed_position_tokens_are_left_alone():
    text = "{{pos:a}{unclosed"
    assert "{{pos:a}{unclosed" in markdown_render.render_body(text)


def test_position_target_inside_katex_uses_a_tex_wrapper():
    text = (
        r"$x={{pos:Transformer中的W}{\mathbf{W}_{P,\ell}}}$"
    )
    body = markdown_render.render_body(text)
    assert r"\htmlData{pos-target=Transformer中的W}{\mathbf{W}_{P,\ell}}" in body
    assert "trust: true" in markdown_render.render_document(text)


def test_katex_position_target_marks_article_as_having_targets():
    text = r"$x={{pos:p}{\mathbf{W}}}$"
    html = markdown_render.render_document(text)
    assert '<article class="has-pos-targets">' in html
