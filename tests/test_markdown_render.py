from category_app import markdown_render
from category_app.special_tokens import scan_special_tokens


def test_preview_font_px_matches_default_setting():
    assert markdown_render.preview_font_px() == 15.0
    assert markdown_render.preview_font_px(13) == 15.0
    assert markdown_render.preview_font_px(20) == 23.08
    assert markdown_render.preview_font_px(8) == 9.23
    assert markdown_render.preview_font_px(24) == 27.69
    assert markdown_render.preview_font_px(30) == 34.62
    assert markdown_render.preview_font_px(48) == 55.38
    assert markdown_render.preview_font_px(999) == 55.38


def test_render_document_applies_font_size_and_exposes_live_setter():
    html = markdown_render.render_document("# 标题\n\n正文", font_size=20)
    assert "font-size: 23.08px" in html
    assert "window.__categorySetFontSize" in html
    # Untouched callers keep the historical default rendering size.
    default_html = markdown_render.render_document("正文")
    assert "font-size: 15px" in default_html
    assert "article { max-width: 1200px;" in default_html


def test_render_document_includes_shared_image_lightbox():
    html = markdown_render.render_document("![示例](data:image/png;base64,AAAA)")
    assert '<div class="multae-lightbox" id="multae-lightbox"' in html
    assert 'id="multae-lightbox-image"' in html
    assert 'id="multae-lightbox-close"' in html
    assert "window.__multaeInitImageZoom = function ()" in html
    assert "window.__multaeInitImageZoom();" in html
    assert "window.__multaeCloseImageZoom();" in html
    assert "closest('article img')" in html
    assert "multae-lightbox-open" in html


def test_position_token_keeps_sentences_and_renders_inline_markdown():
    body = markdown_render.render_body("{{pos:intro}{**重点**位置}}")
    assert '<strong class="category-strong">重点</strong>位置' in body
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

def test_strong_text_is_blue_and_bold():
    body = markdown_render.render_body("**重点** 普通文字")
    assert '<strong class="category-strong">重点</strong>' in body
    html = markdown_render.render_document("**重点**")
    assert "strong.category-strong { color: #2767b1; font-weight: 700; }" in html


def test_strong_wrapping_math_does_not_tint_the_formula():
    body = markdown_render.render_body("**前面 $x^2$ 后面**")
    assert '<strong class="category-strong">' in body
    assert 'data-tex="x^2"' in body
    html = markdown_render.render_document("**$x^2$**")
    assert "strong.category-strong .math-inline" in html


def test_position_sentence_can_span_multiple_lines():
    body = markdown_render.render_body("{{pos:multi}{第一行\n第二行}}")
    assert 'data-pos-target="multi"' in body
    assert "第一行" in body and "第二行" in body


def test_position_sentence_inside_math_flattens_newlines():
    body = markdown_render.render_body("$$x={{pos:p}{a\nb}}$$")
    assert r"\htmlData{pos-target=p}{a b}" in body


def test_call_token_can_span_lines():
    tokens = scan_special_tokens("{{call\npos:\nname}}")
    assert len(tokens) == 1
    assert tokens[0].kind == "call" and tokens[0].valid
    assert tokens[0].name == "name"


def test_strong_inside_inline_code_and_math_is_untouched():
    body = markdown_render.render_body("`**代码**` 和 $a **b** c$")
    assert "**代码**" in body
    assert "data-tex=\"a **b** c\"" in body
    assert "<strong" not in body


def test_history_keeps_the_position_before_the_first_jump():
    html = markdown_render.render_document(
        "{{pos:a}{A}} {{pos:b}{B}} {{call pos: b}}"
    )
    assert "originScroll" in html
    assert "names = [null]" in html


def test_call_sentence_hides_the_name_and_keeps_markdown():
    body = markdown_render.render_body(
        "{{call pos: explain}{见 **这里**\n第二行}}"
    )
    assert 'data-pos-call="explain"' in body
    assert ">explain<" not in body
    assert '<strong class="category-strong">这里</strong>' in body
    assert "第二行" in body


def test_legacy_call_without_sentence_still_shows_the_name():
    body = markdown_render.render_body("{{call pos: legacy}}")
    assert 'data-pos-call="legacy"' in body
    assert ">legacy</span>" in body


def test_call_sentence_inside_math_uses_the_sentence():
    body = markdown_render.render_body("${{call pos: m}{x+y}}$")
    assert r"\htmlData{pos-call=m}{\text{x+y}}" in body


def test_multiline_block_target_wraps_all_paragraphs():
    text = r"""{{pos: 特征与标签的更新规则}{
$\tilde{\mathbf{X}}_{\ell+1} = \tilde{\mathbf{X}}_{\ell} + \alpha_\ell^{'}\mathbf{A}_{\ell} \mathbf{X}_{\ell+1}$

$\tilde{\mathbf{Y}}_{\ell+1}=\tilde{\mathbf{Y}}_\ell+\gamma_\ell^{'}\mathbf{A}_\ell \mathbf{Y}_\ell^c$
}}"""
    body = markdown_render.render_body(text)

    assert '<div class="category-pos-target" data-pos-target="特征与标签的更新规则">' in body
    assert body.count("data-pos-target") == 1
    assert body.count("math-inline") == 2
    assert body.index("</div>") > body.rindex("math-inline")


def test_single_line_target_stays_inline():
    body = markdown_render.render_body("{{pos:x}{一行}}")
    assert '<span class="category-pos-target" data-pos-target="x">一行</span>' in body
    assert "<div class=\"category-pos-target\"" not in body


def test_block_target_shrinks_to_its_content_width():
    text = r"{{pos: block}{one\n\ntwo}}"
    html = markdown_render.render_document(text)
    assert "div.category-pos-target { display: inline-block;" in html


def test_strong_position_and_call_sentences_inherit_bold_blue():
    body = markdown_render.render_body("**前 {{pos:p}{句子}} 后 {{call pos: p}{另一句}}**")
    assert "category-pos-target" in body
    assert "category-pos-call" in body
    html = markdown_render.render_document(
        "**前 {{pos:p}{句子}} 后 {{call pos: p}{另一句}}**"
    )
    assert (
        "strong.category-strong [data-pos-target],\n"
        "strong.category-strong .category-pos-call,\n"
        "strong.category-strong [data-pos-call] { color: inherit; font-weight: inherit; }"
    ) in html
