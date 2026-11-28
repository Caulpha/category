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
