"""Markdown 预览渲染：markdown-it + Pygments + 本地 KaTeX。"""

from __future__ import annotations

import base64
import html
import re
from pathlib import Path
from typing import Any, Mapping

from markdown_it import MarkdownIt

try:
    from pygments import highlight
    from pygments.formatters import HtmlFormatter
    from pygments.lexers import get_lexer_by_name
    from pygments.util import ClassNotFound
except Exception:  # pragma: no cover - Pygments 缺失时退化为纯文本
    highlight = None
    HtmlFormatter = None
    get_lexer_by_name = None
    ClassNotFound = Exception

VENDOR = Path(__file__).resolve().parent / "vendor" / "katex"
_ASSET_CACHE: dict[str, str] = {}

_EMBED_RE = re.compile(r"\{\{multae:(\d+)\}\}")
Embed = tuple[str, bytes]

_MATH_RE = re.compile(
    r"(?<!\\)\$\$(?P<display>.+?)(?<!\\)\$\$"
    r"|(?<!\\)\\\[(?P<bracket>.+?)(?<!\\)\\\]"
    r"|(?<!\\)\\\((?P<paren>.+?)(?<!\\)\\\)"
    r"|(?<!\\)\$(?!\$)(?P<inline>[^$\n]+?)(?<!\\)\$(?!\$)",
    re.S,
)


def _extract_math(text: str) -> tuple[str, list[tuple[str, bool]]]:
    maths: list[tuple[str, bool]] = []

    def repl(match: re.Match[str]) -> str:
        if match.group("display") is not None:
            tex, display = match.group("display"), True
        elif match.group("bracket") is not None:
            tex, display = match.group("bracket"), True
        elif match.group("paren") is not None:
            tex, display = match.group("paren"), False
        else:
            tex, display = match.group("inline"), False
        token = f"KATEXMATH{len(maths)}TOKEN"
        maths.append((tex.strip(), display))
        return token

    return _MATH_RE.sub(repl, text), maths


def _restore_math(body: str, maths: list[tuple[str, bool]]) -> str:
    for index, (tex, display) in enumerate(maths):
        token = f"KATEXMATH{index}TOKEN"
        if display:
            replacement = (
                '<span class="math-display" data-tex="'
                + html.escape(tex, quote=True)
                + '"></span>'
            )
        else:
            replacement = (
                '<span class="math-inline" data-tex="'
                + html.escape(tex, quote=True)
                + '"></span>'
            )
        body = body.replace(token, replacement)
    return body


def _pygments_css() -> str:
    if HtmlFormatter is None:
        return ""
    return HtmlFormatter(style="default").get_style_defs(".code-block")


def _fence(tokens: list[Any], idx: int, options: dict[str, Any], env: Any) -> str:
    token = tokens[idx]
    info = (token.info or "").strip()
    lang = info.split()[0] if info else ""
    code = token.content
    if lang and highlight is not None and get_lexer_by_name is not None:
        try:
            lexer = get_lexer_by_name(lang)
        except ClassNotFound:
            lexer = None
        if lexer is not None:
            rendered = highlight(code, lexer, HtmlFormatter(nowrap=True))
        else:
            rendered = html.escape(code)
    else:
        rendered = html.escape(code)
    badge = f'<span class="code-lang">{html.escape(lang)}</span>' if lang else ""
    return (
        '<div class="code-block">'
        '<button class="copy-code" type="button" title="复制代码" aria-label="复制代码">'
        '<svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><rect x="5" y="5" width="8" height="9" rx="1.5"/><path d="M3 11V3.5A1.5 1.5 0 0 1 4.5 2H10"/></svg>'
        "</button>"
        f"{badge}<pre><code>{rendered}</code></pre></div>"
    )


def _make_parser() -> MarkdownIt:
    md = MarkdownIt("default", {"html": False, "linkify": False, "typographer": True})
    md.enable("table")
    md.enable("strikethrough")
    md.renderer.rules["fence"] = _fence
    return md


_MD = _make_parser()


def _restore_embeds(body: str, embeds: Mapping[int, Embed] | None) -> str:
    if not embeds:
        return body

    def repl(match: re.Match[str]) -> str:
        packet_id = int(match.group(1))
        embed = embeds.get(packet_id)
        if embed is None:
            return (
                '<span class="multae-embed-missing">'
                f"缺少 packet #{packet_id}</span>"
            )
        mime, data = embed
        encoded = base64.b64encode(data).decode("ascii")
        uri = f"data:{html.escape(mime, quote=True)};base64,{encoded}"
        if mime.startswith("image/"):
            return (
                f'<img class="multae-embed-image" src="{uri}" '
                f'alt="packet #{packet_id}">'
            )
        if mime.startswith("video/"):
            return (
                f'<video class="multae-embed-video" controls preload="metadata" '
                f'data-multae-b64="{encoded}" data-multae-mime="{html.escape(mime, quote=True)}"></video>'
            )
        if mime.startswith("audio/"):
            return (
                f'<audio class="multae-embed-audio" controls preload="metadata" '
                f'data-multae-b64="{encoded}" data-multae-mime="{html.escape(mime, quote=True)}"></audio>'
            )
        label = html.escape(f"packet #{packet_id} · {mime}")
        return (
            f'<a class="multae-embed-file" href="multae-external:{packet_id}">'
            f"📎 {label}</a>"
        )

    return _EMBED_RE.sub(repl, body)


def render_body(text: str, embeds: Mapping[int, Embed] | None = None) -> str:
    protected, maths = _extract_math(text)
    body = _MD.render(protected)
    return _restore_embeds(_restore_math(body, maths), embeds)


def _inline_katex_css() -> str:
    if "css" in _ASSET_CACHE:
        return _ASSET_CACHE["css"]
    css = (VENDOR / "katex.min.css").read_text(encoding="utf-8")
    for font in sorted((VENDOR / "fonts").glob("*.woff2")):
        data = base64.b64encode(font.read_bytes()).decode("ascii")
        css = css.replace(
            f"url(fonts/{font.name})",
            f"url(data:font/woff2;base64,{data})",
        )
    _ASSET_CACHE["css"] = css
    return css


def _inline_katex_js() -> str:
    if "js" not in _ASSET_CACHE:
        _ASSET_CACHE["js"] = (VENDOR / "katex.min.js").read_text(encoding="utf-8")
    return _ASSET_CACHE["js"]


def render_document(text: str, embeds: Mapping[int, Embed] | None = None) -> str:
    body = render_body(text, embeds)
    return f"""<!doctype html>
<html><head><meta charset="utf-8">
<style>{_inline_katex_css()}</style>
<style>
:root {{ color-scheme: light; }}
body {{ margin: 0; padding: 22px 28px; font-family: system-ui, "Noto Sans CJK SC", sans-serif;
        font-size: 15px; line-height: 1.65; color: #1d1d1d; background: #ffffff; }}
article {{ max-width: 860px; margin: 0 auto; }}
h1, h2, h3, h4 {{ line-height: 1.25; margin: 1.2em 0 0.55em; }}
h1 {{ font-size: 1.75em; border-bottom: 1px solid #dcdcdc; padding-bottom: .25em; }}
h2 {{ font-size: 1.4em; }}
p, ul, ol, blockquote, table {{ margin: 0.65em 0; }}
blockquote {{ margin-left: 0; padding: 0.2em 1em; color: #555; border-left: 4px solid #d0d0d0; }}
code {{ font-family: "JetBrains Mono", "DejaVu Sans Mono", monospace; font-size: 0.9em;
        background: #f2f2f2; padding: .12em .3em; border-radius: 3px; }}
pre {{ margin: 0; padding: 12px 14px; overflow-x: auto; background: #f7f7f7; }}
pre code {{ background: transparent; padding: 0; }}
.code-block pre {{ padding-top: 30px; padding-right: 44px; }}
.code-block {{ position: relative; margin: 0.8em 0; border: 1px solid #e2e2e2;
               border-radius: 7px; overflow: hidden; background: #f7f7f7; }}
.copy-code {{ position: absolute; top: 7px; right: 8px; z-index: 2; border: 1px solid #c9c9c9;
              border-radius: 5px; background: #ffffffcc; width: 26px; height: 24px; padding: 0;
              display: flex; align-items: center; justify-content: center; color: #555;
              cursor: pointer; }}
.copy-code:hover {{ background: #fff; }}
.code-lang {{ position: absolute; top: 7px; left: 10px; z-index: 2; font-size: 12px;
              color: #737373; }}
table {{ border-collapse: collapse; }}
th, td {{ border: 1px solid #d5d5d5; padding: 4px 9px; }}
img {{ max-width: 100%; }}
.multae-embed-image {{ display: block; max-width: 100%; margin: 1em 0; border-radius: 6px; }}
.multae-embed-video {{ display: block; max-width: 100%; margin: 1em 0; border-radius: 6px; }}
.multae-embed-audio {{ display: block; margin: 1em 0; }}
.multae-embed-file {{ display: inline-block; padding: 0.35em 0.6em; margin: 0.2em 0;
                    background: #f2f2f2; border-radius: 5px; text-decoration: none; }}
.multae-embed-missing {{ color: #b03030; background: #fff0f0; padding: 0.1em 0.3em; }}
a {{ color: #2767b1; }}
.math-display {{ display: block; margin: 0.7em 0; overflow-x: auto; }}
.math-inline {{ display: inline-block; }}
{_pygments_css()}
</style></head>
<body><article>{body}</article>
<script>{_inline_katex_js()}</script>
<script>
(function () {{
  document.querySelectorAll('[data-tex]').forEach(function (el) {{
    var display = el.classList.contains('math-display');
    try {{
      katex.render(el.getAttribute('data-tex'), el, {{displayMode: display, throwOnError: false}});
    }} catch (e) {{ el.textContent = el.getAttribute('data-tex'); }}
  }});
  document.querySelectorAll('.copy-code').forEach(function (btn) {{
    btn.addEventListener('click', function () {{
      var code = btn.parentElement.querySelector('code').innerText;
      try {{
        if (window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.copyCode) {{
          window.webkit.messageHandlers.copyCode.postMessage(code);
        }} else if (navigator.clipboard) {{
          navigator.clipboard.writeText(code);
        }}
        btn.textContent = '已复制';
        setTimeout(function () {{ btn.textContent = '复制'; }}, 1200);
      }} catch (e) {{}}
    }});
  }});
  document.querySelectorAll('[data-multae-b64]').forEach(function (el) {{
    try {{
      var raw = atob(el.getAttribute('data-multae-b64'));
      var bytes = new Uint8Array(raw.length);
      for (var i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
      var blob = new Blob([bytes], {{type: el.getAttribute('data-multae-mime') || 'application/octet-stream'}});
      el.src = URL.createObjectURL(blob);
    }} catch (e) {{}}
  }});
  document.querySelectorAll('a[href]').forEach(function (a) {{
    a.addEventListener('click', function (event) {{
      var href = a.getAttribute('href');
      if (!href) return;
      event.preventDefault();
      try {{
        if (window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.openLink) {{
          window.webkit.messageHandlers.openLink.postMessage(href);
        }}
      }} catch (e) {{}}
    }});
  }});
}})();
</script></body></html>"""
