"""Markdown 预览渲染：markdown-it + Pygments + 本地 KaTeX。"""

from __future__ import annotations

import base64
import html
import re
from pathlib import Path
from string import Template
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

from . import theme as _theme
from .config import FONT_SIZE_MAX, FONT_SIZE_MIN
from .special_tokens import EMBED_RE as _EMBED_RE
from .special_tokens import FILE_REF_RE as _FILE_REF_RE
from .special_tokens import scan_special_tokens

Embed = tuple[str, bytes | None]
FileRef = tuple[str, str, int]  # title, mime, size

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


_MATH_TOKEN_RE = re.compile(r"KATEXMATH(\d+)TOKEN")


def _restore_math(body: str, maths: list[tuple[str, bool]]) -> str:
    if not maths:
        return body

    def repl(match: re.Match[str]) -> str:
        index = int(match.group(1))
        if index >= len(maths):
            return match.group(0)
        tex, display = maths[index]
        cls = "math-display" if display else "math-inline"
        return (
            f'<span class="{cls}" data-tex="{html.escape(tex, quote=True)}"></span>'
        )

    return _MATH_TOKEN_RE.sub(repl, body)


def _pygments_css(mode: str = _theme.THEME_LIGHT) -> str:
    if HtmlFormatter is None:
        return ""
    style = "monokai" if mode == _theme.THEME_DARK else "default"
    return HtmlFormatter(style=style).get_style_defs(".code-block")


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


def _strong_open(
    renderer: Any, tokens: list[Any], idx: int, options: dict[str, Any], env: Any
) -> str:
    """Render strong text blue and bold.

    The class is intentionally weak: special tokens and KaTeX inside it keep
    their own colors and weight, so ``**…**`` only styles plain text.
    """
    return '<strong class="category-strong">'


def _strong_close(
    renderer: Any, tokens: list[Any], idx: int, options: dict[str, Any], env: Any
) -> str:
    return "</strong>"


def _make_parser() -> MarkdownIt:
    md = MarkdownIt("default", {"html": False, "linkify": False, "typographer": True})
    md.enable("table")
    md.enable("strikethrough")
    md.renderer.rules["fence"] = _fence
    md.add_render_rule("strong_open", _strong_open)
    md.add_render_rule("strong_close", _strong_close)
    return md


_MD = _make_parser()


def _parse_embed_options(raw: str | None) -> dict[str, str]:
    options: dict[str, str] = {}
    for part in (raw or "").split("|"):
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        key = key.strip().lower()
        if key:
            options[key] = value.strip()
    return options


def _restore_embeds(
    body: str,
    embeds: Mapping[int, Embed] | None,
    options_by_id: Mapping[int, Mapping[str, str]] | None = None,
    media_url: Callable[[int, str], str] | None = None,
    pending_media: set[int] | None = None,
) -> str:
    def repl(match: re.Match[str]) -> str:
        packet_id = int(match.group(1))
        options = dict((options_by_id or {}).get(packet_id) or {})
        options.update(_parse_embed_options(match.group(2)))
        embed = (embeds or {}).get(packet_id)
        if embed is None:
            return (
                '<span class="multae-embed-missing">'
                "缺少媒体</span>"
            )
        mime, data = embed
        # Video/audio and large images are streamed by the viewer through a
        # local HTTP range server or a custom URI scheme.  Never build a
        # base64 string for them: a 750 MB video would become ~1 GB of HTML.
        use_media_url = media_url is not None and (
            mime.startswith(("image/", "video/", "audio/"))
        )
        if not use_media_url and data is None:
            return (
                '<span class="multae-embed-missing">'
                "缺少媒体</span>"
            )
        encoded = (
            ""
            if use_media_url or data is None
            else base64.b64encode(data).decode("ascii")
        )
        safe_mime = html.escape(mime, quote=True)
        align = options.get("align", "left")
        if align not in ("left", "center", "right"):
            align = "left"
        width = 0
        try:
            width = int(options.get("w", "0"))
        except ValueError:
            width = 0
        width = max(80, min(1600, width)) if width else 0
        style = f' style="width:{width}px"' if width else ""
        figure_attrs = (
            f'class="multae-embed-figure align-{align}" '
            f'data-multae-id="{packet_id}" draggable="true" '
            f'title="拖动调整媒体顺序"'
        )
        delete_tool = (
            f'<button type="button" class="multae-delete" data-delete="{packet_id}" '
            'title="从正文移除">×</button>'
        )
        align_tools = (
            f'<button type="button" data-align="left" data-multae-id="{packet_id}" title="左对齐">左</button>'
            f'<button type="button" data-align="center" data-multae-id="{packet_id}" title="居中">中</button>'
            f'<button type="button" data-align="right" data-multae-id="{packet_id}" title="右对齐">右</button>'
        )
        drag_tool = (
            '<span class="multae-drag-handle" title="拖动调整顺序">⠿</span>'
        )
        image_tools = (
            '<span class="multae-media-tools">'
            + drag_tool
            + align_tools
            + delete_tool
            + "</span>"
        )
        media_tools = '<span class="multae-media-tools">' + drag_tool + delete_tool + "</span>"
        if mime.startswith("image/"):
            uri = (
                media_url(packet_id, mime)
                if media_url is not None
                else f"data:{safe_mime};base64,{encoded}"
            )
            return (
                f'<span {figure_attrs} data-kind="image">'
                '<span class="multae-image-frame">'
                f'<img class="multae-embed-image" src="{uri}" alt="媒体" draggable="false" '
                f'loading="lazy" decoding="async"{style}>'
                f'<span class="multae-resize-handle" data-resize="{packet_id}" title="拖动调整大小"></span>'
                "</span>"
                f"{image_tools}</span>"
            )
        if mime.startswith("video/") and pending_media and packet_id in pending_media:
            return (
                f'<span {figure_attrs} data-kind="video">'
                '<span class="multae-video-shell multae-video-pending">'
                '<span class="multae-video-poster">'
                '<span class="multae-pending-spinner"></span>'
                '<span>流畅预览生成中…</span>'
                '<span class="multae-pending-hint">首次打开需要一段时间，请稍候</span>'
                "</span></span>"
                f"{media_tools}</span>"
            )
        if mime.startswith("video/"):
            if use_media_url:
                video_attrs = (
                    f'src="{html.escape(media_url(packet_id, mime), quote=True)}" '
                    'data-multae-stream="1"'
                )
            else:
                video_attrs = (
                    f'data-multae-b64="{encoded}" data-multae-mime="{safe_mime}"'
                )
            return (
                f'<span {figure_attrs} data-kind="video">'
                '<span class="multae-video-shell">'
                f'<video class="multae-embed-video" preload="metadata" muted playsinline draggable="false" '
                f'{video_attrs}></video>'
                '<span class="multae-video-poster"><span class="multae-play">▶</span>'
                '<span>双击播放</span></span>'
                "</span>"
                f"{media_tools}</span>"
            )
        if mime.startswith("audio/"):
            if use_media_url:
                audio_attrs = (
                    f'src="{html.escape(media_url(packet_id, mime), quote=True)}" '
                    'data-multae-stream="1"'
                )
            else:
                audio_attrs = (
                    f'data-multae-b64="{encoded}" data-multae-mime="{safe_mime}"'
                )
            return (
                f'<span {figure_attrs} data-kind="audio">'
                f'<audio class="multae-embed-audio" controls preload="metadata" draggable="false" '
                f'{audio_attrs}></audio>'
                f"{media_tools}</span>"
            )
        label = html.escape(f"媒体文件 · {mime}")
        return (
            f'<span {figure_attrs} data-kind="file">'
            f'<a class="multae-embed-file" href="multae-external:{packet_id}" draggable="false">'
            f"📎 {label}</a>"
            f"{media_tools}</span>"
        )

    return _EMBED_RE.sub(repl, body)

def _restore_file_refs(
    body: str, file_refs: Mapping[int, FileRef] | None
) -> str:
    def repl(match: re.Match[str]) -> str:
        file_id = int(match.group(1))
        ref = (file_refs or {}).get(file_id)
        if ref is None:
            return (
                '<span class="category-file-missing">'
                "缺少文件</span>"
            )
        title, mime, size = ref
        title = html.escape(title or f"文件 #{file_id}", quote=False)
        mime = html.escape(mime or "application/octet-stream", quote=False)
        if size >= 1024 * 1024:
            size_text = f"{size / (1024 * 1024):.1f} MB"
        elif size >= 1024:
            size_text = f"{size / 1024:.1f} KB"
        else:
            size_text = f"{size} B"
        return (
            f'<span class="category-file-card" data-file-id="{file_id}" '
            f'role="link" tabindex="0" title="打开 {title}">'
            '<span class="category-file-icon">📄</span>'
            '<span class="category-file-main">'
            f'<span class="category-file-title">{title}</span>'
            f'<span class="category-file-meta">{mime} · {size_text}</span>'
            "</span></span>"
        )
    return _FILE_REF_RE.sub(repl, body)


_POSITION_MARKER = "CATEGORYPOSITION{}TOKEN"
_POSITION_CLOSE_MARKER = "CATEGORYPOSITIONEND{}TOKEN"
_CALL_MARKER = "CATEGORYCALL{}TOKEN"
_CALL_CLOSE_MARKER = "CATEGORYCALLEND{}TOKEN"
_POSITION_BLOCK_MARKER = "CATEGORYPOSITIONBLOCK{}TOKEN"


def _math_ranges(text: str) -> list[tuple[int, int]]:
    return [(match.start(), match.end()) for match in _MATH_RE.finditer(text)]


def _inside_ranges(start: int, end: int, ranges: list[tuple[int, int]]) -> bool:
    return any(start >= left and end <= right for left, right in ranges)


def _tex_data_name(value: str) -> str:
    r"""Keep a position/call name safe inside a KaTeX ``\htmlData`` key."""
    return (
        value.replace("\\", "")
        .replace("=", "")
        .replace("{", "")
        .replace("}", "")
    )


def _tex_text(value: str) -> str:
    """Escape plain call text before putting it in a KaTeX ``\text`` group."""
    special = "\\{}%&#_$^~"
    return "".join("\\" + char if char in special else char for char in value)


def _position_macro(token: Any) -> str:
    name = _tex_data_name(token.name or "")
    # KaTeX has no source line breaks; outside math the original newline is
    # kept, while a target inside a formula is flattened to spaces.
    sentences = re.sub(r"\s*\n\s*", " ", token.sentences or "")
    return r"\htmlData{pos-target=" + name + "}{" + sentences + "}"


def _call_macro(token: Any) -> str:
    name = _tex_data_name(token.name or "")
    visible = token.sentences if token.sentences is not None else token.name
    text = _tex_text(re.sub(r"\s*\n\s*", " ", visible or ""))
    return r"\htmlData{pos-call=" + name + r"}{\text{" + text + "}}"


def _position_is_block(sentences: str) -> bool:
    """Return True when a target's sentence contains block-level Markdown."""
    if "\n\n" in sentences:
        return True
    return bool(
        re.search(
            r"(?m)^\s*(?:#{1,6}\s|[-*+]\s|\d+\.\s|>\s|```|~~~|\$\$)",
            sentences,
        )
    )


def _position_is_standalone(text: str, start: int, end: int) -> bool:
    """Return True when a token occupies whole source lines by itself."""
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    if line_end < 0:
        line_end = len(text)
    return not text[line_start:start].strip() and not text[end:line_end].strip()


def _extract_position_tokens(
    text: str,
) -> tuple[
    str, list[str], list[tuple[str, str | None]], list[tuple[str, str]]
]:
    r"""Replace position/call tokens with plain markers before Markdown/KaTeX.

    Tokens are deliberately handled before math: a position target may itself
    be a KaTeX fragment, and its inner ``{...}`` groups must not be mistaken
    for the token's closing brace.  A token inside ``$...$`` becomes a KaTeX
    ``\htmlData`` wrapper so the formula still renders as one expression.
    """
    positions: list[str] = []
    calls: list[tuple[str, str | None]] = []
    blocks: list[tuple[str, str]] = []
    maths = _math_ranges(text)
    parts: list[str] = []
    cursor = 0

    for token in scan_special_tokens(text):
        if not token.valid or token.kind not in ("pos", "call"):
            continue
        parts.append(text[cursor:token.start])
        in_math = _inside_ranges(token.start, token.end, maths)
        if token.kind == "pos":
            if in_math:
                parts.append(_position_macro(token))
            elif _position_is_block(token.sentences or "") and _position_is_standalone(
                text, token.start, token.end
            ):
                index = len(blocks)
                blocks.append((token.name or "", token.sentences or ""))
                parts.append("\n\n" + _POSITION_BLOCK_MARKER.format(index) + "\n\n")
            else:
                index = len(positions)
                positions.append(token.name or "")
                parts.append(
                    _POSITION_MARKER.format(index)
                    + (token.sentences or "")
                    + _POSITION_CLOSE_MARKER.format(index)
                )
        elif in_math:
            parts.append(_call_macro(token))
        else:
            index = len(calls)
            calls.append((token.name or "", token.sentences))
            parts.append(_CALL_MARKER.format(index))
            if token.sentences is not None:
                parts.append(token.sentences)
                parts.append(_CALL_CLOSE_MARKER.format(index))
        cursor = token.end
    parts.append(text[cursor:])
    return "".join(parts), positions, calls, blocks


def _restore_position_tokens(
    body: str,
    positions: list[str],
    calls: list[tuple[str, str | None]],
    blocks: list[tuple[str, str]],
) -> str:
    for index, name in enumerate(positions):
        safe_name = html.escape(name, quote=True)
        body = body.replace(
            _POSITION_MARKER.format(index),
            f'<span class="category-pos-target" data-pos-target="{safe_name}">',
        )
        body = body.replace(_POSITION_CLOSE_MARKER.format(index), "</span>")
    for index, (name, inner) in enumerate(blocks):
        safe_name = html.escape(name, quote=True)
        wrapper = (
            f'<div class="category-pos-target" data-pos-target="{safe_name}">'
            f"{inner}</div>"
        )
        marker = _POSITION_BLOCK_MARKER.format(index)
        body, replaced = re.subn(
            r"<p>\s*" + re.escape(marker) + r"\s*</p>",
            lambda _match: wrapper,
            body,
        )
        if replaced == 0:
            body = body.replace(marker, wrapper)
    for index, (name, sentences) in enumerate(calls):
        safe_name = html.escape(name, quote=True)
        opening = (
            '<span class="category-pos-call" role="link" tabindex="0" '
            f'data-pos-call="{safe_name}">'
        )
        if sentences is None:
            body = body.replace(
                _CALL_MARKER.format(index), opening + safe_name + "</span>"
            )
        else:
            body = body.replace(_CALL_MARKER.format(index), opening)
            body = body.replace(_CALL_CLOSE_MARKER.format(index), "</span>")
    return body


def has_math(text: str) -> bool:
    return bool(_MATH_RE.search(text))


def render_body(
    text: str,
    embeds: Mapping[int, Embed] | None = None,
    options_by_id: Mapping[int, Mapping[str, str]] | None = None,
    file_refs: Mapping[int, FileRef] | None = None,
    media_url: Callable[[int, str], str] | None = None,
    pending_media: set[int] | None = None,
) -> str:
    protected, positions, calls, blocks = _extract_position_tokens(text)
    protected, maths = _extract_math(protected)
    body = _MD.render(protected)
    body = _restore_embeds(
        _restore_math(body, maths), embeds, options_by_id, media_url, pending_media
    )
    body = _restore_file_refs(body, file_refs)
    rendered_blocks = [
        (
            name,
            render_body(
                sentences,
                embeds,
                options_by_id,
                file_refs,
                media_url,
                pending_media,
            ),
        )
        for name, sentences in blocks
    ]
    return _restore_position_tokens(body, positions, calls, rendered_blocks)


def split_blocks(text: str) -> list[str] | None:
    """Split a document into safe, top-level blocks.

    The splitter is deliberately conservative: blocks that may depend on
    neighbouring lines (lists, block quotes, indented code, HTML, reference
    definitions or an unbalanced display-math fence) disable incremental
    rendering for the whole document.
    """
    lines = text.splitlines()
    blocks: list[str] = []
    current: list[str] = []
    fence: str | None = None
    for line in lines:
        stripped = line.strip()
        if fence is not None:
            current.append(line)
            if stripped.startswith(fence):
                fence = None
            continue
        if stripped.startswith("```") or stripped.startswith("~~~"):
            current.append(line)
            fence = stripped[:3]
            continue
        if not stripped:
            if current:
                blocks.append("\n".join(current))
                current = []
            continue
        current.append(line)
    if fence is not None:
        return None
    if current:
        blocks.append("\n".join(current))

    for block in blocks:
        first = next((line for line in block.splitlines() if line.strip()), "")
        stripped = first.lstrip()
        if not stripped:
            continue
        if stripped.startswith("<") or stripped.startswith(">"):
            return None
        if re.match(r"^[-+*]\s+", stripped) or re.match(r"^\d+[.)]\s+", stripped):
            return None
        if first.startswith((" ", "\t")):
            return None
        if block.count("$$") % 2:
            return None
        # Link reference definitions are document-scoped in markdown-it, so a
        # definition anywhere in the document makes block-local rendering
        # unsafe (an earlier block may depend on a definition in a later one).
        if any(re.match(r"^ {0,3}\[[^\]]+\]:", line) for line in block.splitlines()):
            return None
    return blocks


def _body_context_key(
    embeds, options_by_id, file_refs, media_url, context, pending_media=None
):
    options_key = tuple(
        sorted(
            (
                key,
                tuple(sorted((str(name), str(value)) for name, value in (value or {}).items())),
            )
            for key, value in (options_by_id or {}).items()
        )
    )
    return (
        tuple(sorted(
            (
                key,
                value[0],
                len(value[1]) if value[1] is not None else -1,
                id(value[1]),
            )
            for key, value in (embeds or {}).items()
        )),
        options_key,
        tuple(sorted(
            (key, tuple(value))
            for key, value in (file_refs or {}).items()
        )),
        bool(media_url),
        tuple(sorted(pending_media or ())),
        context,
    )


class BodyCache:
    """Cached top-level block rendering for interactive previews.

    A single changed block only re-renders that block.  Block count or
    boundary changes fall back to a full render before rebuilding the cache,
    so the cache never has to guess at Markdown's cross-block rules.
    """

    def __init__(self) -> None:
        self._context = None
        self._text: str | None = None
        self._blocks: list[str] | None = None
        self._html: list[str] | None = None
        self._body: str | None = None

    def reset(self) -> None:
        self._context = None
        self._text = None
        self._blocks = None
        self._html = None
        self._body = None

    def render(
        self,
        text: str,
        embeds=None,
        options_by_id=None,
        file_refs=None,
        media_url=None,
        context=None,
        pending_media=None,
    ) -> str:
        key = _body_context_key(
            embeds, options_by_id, file_refs, media_url, context, pending_media
        )
        if key != self._context:
            self.reset()
            self._context = key
        if text == self._text and self._body is not None:
            return self._body

        blocks = split_blocks(text)
        if blocks is None:
            body = render_body(
                text, embeds, options_by_id, file_refs, media_url, pending_media
            )
            self._text = text
            self._blocks = None
            self._html = None
            self._body = body
            return body

        if self._blocks is not None and self._html is not None and len(self._blocks) == len(blocks):
            prefix = 0
            limit = len(blocks)
            while prefix < limit and self._blocks[prefix] == blocks[prefix]:
                prefix += 1
            suffix = 0
            while (
                suffix < limit - prefix
                and self._blocks[limit - 1 - suffix] == blocks[limit - 1 - suffix]
            ):
                suffix += 1
            if prefix + suffix == limit - 1:
                html = list(self._html)
                html[prefix] = render_body(
                    blocks[prefix], embeds, options_by_id, file_refs, media_url,
                    pending_media,
                )
                body = "".join(html)
                self._text = text
                self._blocks = blocks
                self._html = html
                self._body = body
                return body

        html = [
            render_body(
                block, embeds, options_by_id, file_refs, media_url, pending_media
            )
            for block in blocks
        ]
        body = "".join(html)
        self._text = text
        self._blocks = blocks
        self._html = html
        self._body = body
        return body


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



_EMBED_SCRIPT = r"""
window.__multaeInitEmbeds = function () {
  function post(message) {
    try {
      if (window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.multae) {
        window.webkit.messageHandlers.multae.postMessage(JSON.stringify(message));
      }
    } catch (e) {}
  }
  function stopDrag(el) {
    el.addEventListener('pointerdown', function (event) { event.stopPropagation(); });
    el.addEventListener('dragstart', function (event) { event.preventDefault(); event.stopPropagation(); });
  }
  document.querySelectorAll('.multae-media-tools button').forEach(stopDrag);
  document.querySelectorAll('.multae-resize-handle').forEach(function (handle) {
    handle.addEventListener('pointerdown', function (event) {
      event.preventDefault();
      event.stopPropagation();
      var figure = handle.closest('.multae-embed-figure');
      var img = figure ? figure.querySelector('img') : null;
      if (!img) return;
      var startX = event.clientX;
      var startW = img.getBoundingClientRect().width;
      if (figure) figure.setAttribute('draggable', 'false');
      function move(ev) {
        var width = Math.max(80, Math.round(startW + ev.clientX - startX));
        img.style.width = width + 'px';
      }
      function up() {
        document.removeEventListener('pointermove', move);
        document.removeEventListener('pointerup', up);
        document.removeEventListener('pointercancel', up);
        if (figure) figure.setAttribute('draggable', 'true');
        var width = Math.round(img.getBoundingClientRect().width);
        post({type: 'resize', id: Number(handle.dataset.resize), width: width});
      }
      document.addEventListener('pointermove', move);
      document.addEventListener('pointerup', up);
      document.addEventListener('pointercancel', up);
    });
  });
  document.querySelectorAll('[data-align]').forEach(function (button) {
    button.addEventListener('click', function (event) {
      event.preventDefault();
      post({type: 'align', id: Number(button.dataset.multaeId), align: button.dataset.align});
    });
  });
  document.querySelectorAll('[data-delete]').forEach(function (button) {
    button.addEventListener('click', function (event) {
      event.preventDefault();
      post({type: 'delete', id: Number(button.dataset.delete)});
    });
  });
  var dragId = 0;
  document.querySelectorAll('.multae-embed-figure').forEach(function (figure) {
    figure.addEventListener('dragstart', function (event) {
      dragId = Number(figure.dataset.multaeId);
      event.dataTransfer.effectAllowed = 'move';
      try { event.dataTransfer.setData('text/plain', String(dragId)); } catch (e) {}
    });
    figure.addEventListener('dragover', function (event) {
      event.preventDefault();
      event.dataTransfer.dropEffect = 'move';
    });
    figure.addEventListener('drop', function (event) {
      event.preventDefault();
      var target = Number(figure.dataset.multaeId);
      if (dragId && target && dragId !== target) {
        post({type: 'reorder', from: dragId, to: target});
      }
      dragId = 0;
    });
    figure.addEventListener('dragend', function () { dragId = 0; });
  });
  document.querySelectorAll('.multae-drag-handle').forEach(function (handle) {
    handle.addEventListener('pointerdown', function (event) {
      event.preventDefault();
      event.stopPropagation();
      var figure = handle.closest('.multae-embed-figure');
      if (!figure) return;
      var from = Number(figure.dataset.multaeId);
      var target = null;
      figure.classList.add('dragging');
      function clearOver() {
        document.querySelectorAll('.multae-embed-figure.over').forEach(function (el) {
          el.classList.remove('over');
        });
      }
      function move(ev) {
        var el = document.elementFromPoint(ev.clientX, ev.clientY);
        var over = el && el.closest ? el.closest('.multae-embed-figure') : null;
        clearOver();
        if (over && Number(over.dataset.multaeId) !== from) {
          over.classList.add('over');
          target = over;
        } else {
          target = null;
        }
      }
      function up() {
        document.removeEventListener('pointermove', move);
        document.removeEventListener('pointerup', up);
        document.removeEventListener('pointercancel', up);
        figure.classList.remove('dragging');
        clearOver();
        if (target) {
          post({type: 'reorder', from: from, to: Number(target.dataset.multaeId)});
        }
        target = null;
      }
      document.addEventListener('pointermove', move);
      document.addEventListener('pointerup', up);
      document.addEventListener('pointercancel', up);
    });
  });
  document.querySelectorAll('.multae-video-shell').forEach(function (shell) {
    var video = shell.querySelector('video');
    shell.addEventListener('dblclick', function (event) {
      event.preventDefault();
      if (!video) return;
      video.controls = true;
      shell.classList.add('playing');
      var promise = video.play();
      if (promise && promise.catch) promise.catch(function () {});
    });
  });
};
"""

PREVIEW_FONT_BASE_PX = 15.0
PREVIEW_FONT_SETTING_DEFAULT = 13


def preview_font_px(font_size: int | None = None) -> float:
    """Map the UI point size to the preview's CSS pixel size.

    The old preview was fixed at 15px while the default UI setting is 13pt;
    keeping that ratio preserves the default look and makes the setting scale
    proportionally.  Callers that do not pass a size keep the legacy 15px.
    """
    if font_size is None:
        return PREVIEW_FONT_BASE_PX
    try:
        size = int(font_size)
    except (TypeError, ValueError):
        size = PREVIEW_FONT_SETTING_DEFAULT
    size = max(FONT_SIZE_MIN, min(FONT_SIZE_MAX, size))
    return round(PREVIEW_FONT_BASE_PX * size / PREVIEW_FONT_SETTING_DEFAULT, 2)


_POSITION_STYLES = """
.category-pos-call, [data-pos-call] { color: #7b3fa0; cursor: pointer;
                     border-bottom: 1px dashed #b58acb; padding: 0 1px; }
.category-pos-call:hover, [data-pos-call]:hover { background: #f4e9fa; }
.category-pos-call:focus { outline: 2px solid #b58acb; outline-offset: 1px; }
div.category-pos-target { display: inline-block; max-width: 100%; }
.category-pos-target.is-highlighted { background: #fff0a8; border-radius: 2px;
    box-shadow: 0 0 0 2px #f2dc72; transition: background .18s, box-shadow .18s; }
.category-pos-nav { position: fixed; top: 10px; right: 14px; z-index: 30;
    display: inline-flex; gap: 4px; padding: 4px; border: 1px solid #d8d8d8;
    border-radius: 7px; background: #ffffffdd; box-shadow: 0 2px 7px #0001; }
.category-pos-nav[hidden] { display: none; }
.category-pos-nav button { border: 1px solid #c9c9c9; border-radius: 4px; min-width: 26px;
    height: 24px; padding: 0 5px; background: #fff; color: #555; cursor: pointer;
    font-size: 14px; line-height: 1; }
.category-pos-nav button:hover:not(:disabled) { background: #f1f1f1; }
.category-pos-nav button:disabled { opacity: .35; cursor: default; }
"""

# In-preview lightbox shared by every rendered Markdown page, including
# Carpe, Multae and note previews.  Keeping the image in the page reuses its
# original src (multae-media:// or data:) without a new GTK-side loader.
_IMAGE_ZOOM_STYLES = """
article img { cursor: zoom-in; }
.multae-lightbox { position: fixed; inset: 0; z-index: 1000; display: flex;
    align-items: center; justify-content: center; padding: 24px;
    background: rgba(8, 8, 10, .92); cursor: zoom-out; }
.multae-lightbox[hidden] { display: none; }
.multae-lightbox-image { display: block; width: auto; height: auto;
    max-width: calc(100vw - 48px); max-height: calc(100vh - 48px);
    border-radius: 6px; background: #fff; content-visibility: visible;
    box-shadow: 0 14px 48px rgba(0, 0, 0, .55); cursor: default; }
.multae-lightbox-close { position: absolute; top: 12px; right: 16px; width: 34px; height: 34px;
    display: flex; align-items: center; justify-content: center; padding: 0;
    border: 1px solid rgba(255, 255, 255, .28); border-radius: 50%;
    background: rgba(20, 20, 24, .58); color: #fff; font-size: 22px; line-height: 1;
    cursor: pointer; }
.multae-lightbox-close:hover, .multae-lightbox-close:focus-visible {
    background: rgba(255, 255, 255, .22); outline: none; }
.multae-lightbox-open { overflow: hidden; }
"""

# Appended after the legacy light rules above so the preview picks up the
# active palette without having to rewrite every historic declaration.  The
# ordering matters: Pygments' own colours are installed first, then this block
# recolours the code surface while preserving its token colours.
_PREVIEW_THEME_CSS = """
:root { color-scheme: $mode; }
$tokens
html { background: var(--cat-surface); }
body { color: var(--cat-ink); background: var(--cat-surface); }
::selection { background: var(--cat-selection); color: var(--cat-ink); }
h1 { border-bottom-color: var(--cat-line); }
strong.category-strong { color: var(--cat-accent-strong); }
strong.category-strong code { color: var(--cat-ink); background: var(--cat-code-bg); }
strong.category-strong .math-inline,
strong.category-strong .math-display { color: var(--cat-ink); }
blockquote { color: var(--cat-ink-soft); border-left-color: var(--cat-line-strong); }
code { background: var(--cat-code-bg); }
pre { background: var(--cat-code-bg); }
.code-block { background: var(--cat-code-bg); border-color: var(--cat-line); color: var(--cat-ink); }
.copy-code { border-color: var(--cat-line-strong); background: var(--cat-surface); color: var(--cat-ink-soft); }
.copy-code:hover { background: var(--cat-surface-muted); }
.code-lang { color: var(--cat-muted); }
th, td { border-color: var(--cat-line); }
.multae-resize-handle { background: linear-gradient(135deg, transparent 45%, var(--cat-muted) 46%, var(--cat-muted) 54%, transparent 55%); }
.multae-media-tools { background: var(--cat-surface); border: 1px solid var(--cat-line); }
.multae-media-tools button { background: var(--cat-surface-muted); color: var(--cat-ink-soft); }
.multae-media-tools button:hover { background: var(--cat-line); }
.multae-drag-handle { color: var(--cat-muted); }
.multae-embed-figure.over { outline-color: var(--cat-gold); }
.multae-media-tools .multae-delete { color: var(--cat-danger); }
.multae-video-shell.multae-video-pending { border-color: var(--cat-line-strong); background: var(--cat-code-bg); }
.multae-video-pending .multae-video-poster { color: var(--cat-ink-soft); }
.multae-pending-hint { color: var(--cat-muted); }
.multae-pending-spinner { border-color: var(--cat-line-strong); border-top-color: var(--cat-ink-soft); }
.multae-embed-file { background: var(--cat-code-bg); }
.multae-embed-missing { color: var(--cat-danger); background: var(--cat-danger-soft); }
a { color: var(--cat-accent-strong); }
.category-file-card { border-color: var(--cat-line); background: var(--cat-surface-muted); }
.category-file-card:hover { background: var(--cat-accent-soft); border-color: var(--cat-accent); }
.category-file-card:focus { outline-color: var(--cat-accent); }
.category-file-title { color: var(--cat-ink); }
.category-file-meta { color: var(--cat-muted); }
.category-file-missing { color: var(--cat-danger); background: var(--cat-danger-soft); }
.category-pos-call, [data-pos-call] { color: var(--cat-gold); border-bottom-color: var(--cat-gold); }
.category-pos-call:hover, [data-pos-call]:hover { background: var(--cat-gold-soft); }
.category-pos-call:focus { outline-color: var(--cat-gold); }
.category-pos-target.is-highlighted { background: var(--cat-gold-soft); box-shadow: 0 0 0 2px var(--cat-gold); }
.category-pos-nav { border-color: var(--cat-line); background: var(--cat-surface); box-shadow: 0 2px 7px var(--cat-shadow); }
.category-pos-nav button { border-color: var(--cat-line-strong); background: var(--cat-surface); color: var(--cat-ink-soft); }
.category-pos-nav button:hover:not(:disabled) { background: var(--cat-surface-muted); }
"""


def _preview_theme_css(mode: str) -> str:
    return Template(_PREVIEW_THEME_CSS).substitute(
        mode=mode, tokens=_theme.web_tokens(mode)
    )


_POSITION_SCRIPT = """
(function () {
  var names = [];
  var index = -1;
  var originScroll = 0;
  var nav = document.getElementById('category-pos-nav');
  var backButton = document.getElementById('category-pos-back');
  var forwardButton = document.getElementById('category-pos-forward');
  if (!nav || !backButton || !forwardButton) { return; }

  function targetFor(name) {
    var nodes = document.querySelectorAll('[data-pos-target]');
    for (var i = 0; i < nodes.length; i++) {
      if (nodes[i].getAttribute('data-pos-target') === name) { return nodes[i]; }
    }
    return null;
  }

  function ensureScrollRoom(target) {
    var current = window.pageYOffset || document.documentElement.scrollTop || 0;
    var top = target.getBoundingClientRect().top + current;
    var maxScroll = document.documentElement.scrollHeight - window.innerHeight;
    if (top > maxScroll) {
      var extra = top - maxScroll + 12;
      var padding = parseFloat(window.getComputedStyle(document.body).paddingBottom) || 0;
      document.body.style.paddingBottom = (padding + extra) + 'px';
    }
    return top;
  }

  function paint(name) {
    document.querySelectorAll('.category-pos-target.is-highlighted').forEach(function (old) {
      old.classList.remove('is-highlighted');
    });
    if (name === null) {
      window.scrollTo(0, Math.max(0, originScroll));
      return;
    }
    var target = targetFor(name);
    if (!target) { return; }
    var article = document.querySelector('article');
    if (article) { article.classList.add('has-pos-targets'); }
    target.classList.add('category-pos-target');
    target.classList.add('is-highlighted');
    var top = ensureScrollRoom(target) - 10;
    window.scrollTo(0, Math.max(0, top));
  }

  function updateButtons() {
    nav.hidden = names.length === 0;
    backButton.disabled = index <= 0;
    forwardButton.disabled = index < 0 || index >= names.length - 1;
  }

  function jump(name, remember) {
    var target = targetFor(name);
    if (!target) { return; }
    if (remember) {
      if (index < 0) {
        originScroll = window.pageYOffset || document.documentElement.scrollTop || 0;
        names = [null];
        index = 0;
      }
      if (names[index] !== name) {
        names = names.slice(0, index + 1);
        names.push(name);
        if (names.length > 100) { names.shift(); }
        index = names.length - 1;
      }
    }
    paint(name);
    updateButtons();
  }

  function go(delta) {
    var next = index + delta;
    if (next < 0 || next >= names.length) { return; }
    index = next;
    paint(names[index]);
    updateButtons();
  }

  window.__categoryPosBack = function () { go(-1); };
  window.__categoryPosForward = function () { go(1); };
  backButton.addEventListener('click', function () { go(-1); });
  forwardButton.addEventListener('click', function () { go(1); });

  document.addEventListener('click', function (event) {
    var node = event.target;
    var call = node && node.closest ? node.closest('[data-pos-call]') : null;
    if (!call) { return; }
    event.preventDefault();
    event.stopPropagation();
    jump(call.getAttribute('data-pos-call'), true);
  }, true);

  document.addEventListener('keydown', function (event) {
    if (event.altKey && event.key === 'ArrowLeft') {
      event.preventDefault();
      go(-1);
      return;
    }
    if (event.altKey && event.key === 'ArrowRight') {
      event.preventDefault();
      go(1);
      return;
    }
    var node = event.target;
    var call = node && node.closest ? node.closest('[data-pos-call]') : null;
    if (call && (event.key === 'Enter' || event.key === ' ')) {
      event.preventDefault();
      jump(call.getAttribute('data-pos-call'), true);
    }
  });

  updateButtons();
})();
"""


_IMAGE_ZOOM_SCRIPT = r"""
window.__multaeInitImageZoom = function () {
  if (window.__multaeImageZoomReady) { return; }
  var box = document.getElementById('multae-lightbox');
  var image = document.getElementById('multae-lightbox-image');
  var closeButton = document.getElementById('multae-lightbox-close');
  if (!box || !image) { return; }
  window.__multaeImageZoomReady = true;
  var opener = null;

  function close() {
    if (box.hidden) { return; }
    box.hidden = true;
    image.removeAttribute('src');
    image.alt = '';
    document.documentElement.classList.remove('multae-lightbox-open');
    if (opener && opener.focus) {
      try { opener.focus(); } catch (e) {}
    }
    if (closeButton && document.activeElement === closeButton && closeButton.blur) {
      closeButton.blur();
    }
    opener = null;
  }
  window.__multaeCloseImageZoom = close;

  function open(source) {
    opener = document.activeElement;
    image.src = source.currentSrc || source.src;
    image.alt = source.alt || '';
    box.hidden = false;
    document.documentElement.classList.add('multae-lightbox-open');
    if (closeButton && closeButton.focus) { closeButton.focus(); }
  }

  document.addEventListener('click', function (event) {
    var target = event.target;
    if (!box.hidden) {
      if (target === box || (target && target.closest && target.closest('#multae-lightbox-close'))) {
        event.preventDefault();
        event.stopPropagation();
        close();
        return;
      }
      if (target === image) { return; }
    }
    if (!target || !target.closest) { return; }
    var imageNode = target.closest('article img');
    if (!imageNode) { return; }
    event.preventDefault();
    event.stopPropagation();
    open(imageNode);
  }, true);

  document.addEventListener('keydown', function (event) {
    if (box.hidden) { return; }
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      close();
    } else if (event.key === 'Tab') {
      event.preventDefault();
      if (closeButton) { closeButton.focus(); }
    }
  }, true);
};
"""


def render_document(
    text: str,
    embeds: Mapping[int, Embed] | None = None,
    options_by_id: Mapping[int, Mapping[str, str]] | None = None,
    file_refs: Mapping[int, FileRef] | None = None,
    media_url: Callable[[int, str], str] | None = None,
    body_cache: BodyCache | None = None,
    cache_context: object = None,
    pending_media: set[int] | None = None,
    font_size: int | None = None,
    theme_mode: str | None = None,
) -> str:
    mode = _theme.resolve_mode(
        theme_mode if theme_mode is not None else _theme.THEME_LIGHT
    )
    if body_cache is not None:
        body = body_cache.render(
            text, embeds, options_by_id, file_refs, media_url,
            context=cache_context, pending_media=pending_media,
        )
    else:
        body = render_body(
            text, embeds, options_by_id, file_refs, media_url, pending_media
        )
    math = has_math(text)
    math_css = _inline_katex_css() if math else ""
    math_js = _inline_katex_js() if math else ""
    preview_px = preview_font_px(font_size)
    pos_class = (
        ' class="has-pos-targets"'
        if (
            'data-pos-target="' in body
            or "\\htmlData{pos-target=" in body
        )
        else ""
    )
    return f"""<!doctype html>
<html><head><meta charset="utf-8">
<style>{math_css}</style>
<style>
:root {{ color-scheme: light; }}
body {{ margin: 0; padding: 22px 28px; font-family: system-ui, "Noto Sans CJK SC", sans-serif;
        font-size: {preview_px:g}px; line-height: 1.65; color: #1d1d1d; background: #ffffff; }}
article {{ max-width: 1200px; margin: 0 auto; }}
article > * {{ content-visibility: auto; contain-intrinsic-size: auto 140px; }}
article.has-pos-targets > * {{ content-visibility: visible; }}
h1, h2, h3, h4 {{ line-height: 1.25; margin: 1.2em 0 0.55em; }}
h1 {{ font-size: 1.75em; border-bottom: 1px solid #dcdcdc; padding-bottom: .25em; }}
h2 {{ font-size: 1.4em; }}
p, ul, ol, blockquote, table {{ margin: 0.65em 0; }}
strong.category-strong {{ color: #2767b1; font-weight: 700; }}
strong.category-strong code {{ color: #1d1d1d; font-weight: 400; background: #f2f2f2; }}
strong.category-strong .math-inline,
strong.category-strong .math-display {{ color: #1d1d1d; font-weight: 400; }}
strong.category-strong [data-pos-target],
strong.category-strong .category-pos-call,
strong.category-strong [data-pos-call] {{ color: inherit; font-weight: inherit; }}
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
img {{ max-width: 100%; content-visibility: auto; }}
.multae-embed-figure {{ display: block; position: relative; margin: 0.9em 0; max-width: 100%; user-select: none; }}
.multae-embed-figure.align-left {{ text-align: left; }}
.multae-embed-figure.align-center {{ text-align: center; }}
.multae-embed-figure.align-right {{ text-align: right; }}
.multae-image-frame {{ display: inline-block; position: relative; max-width: 100%; line-height: 0; }}
.multae-embed-image {{ display: block; max-width: 100%; border-radius: 6px; }}
.multae-resize-handle {{ position: absolute; right: 0; bottom: 0; width: 18px; height: 18px;
                        cursor: nwse-resize; border-radius: 4px; background:
                        linear-gradient(135deg, transparent 45%, #888 46%, #888 54%, transparent 55%);
                        opacity: 0.45; }}
.multae-embed-figure:hover .multae-resize-handle {{ opacity: 1; }}
.multae-media-tools {{ position: absolute; top: 6px; right: 6px; display: flex; gap: 2px;
                      opacity: 0; transition: opacity .12s; background: #ffffffdd; border-radius: 5px;
                      padding: 2px; }}
.multae-embed-figure:hover .multae-media-tools, .multae-embed-figure:focus-within .multae-media-tools {{ opacity: 1; }}
.multae-media-tools button {{ border: 0; background: #f3f3f3; color: #333; border-radius: 3px;
                              min-width: 22px; height: 22px; padding: 0 4px; cursor: pointer; font-size: 12px; }}
.multae-media-tools button:hover {{ background: #e4e4e4; }}
.multae-drag-handle {{ display: flex; align-items: center; justify-content: center;
                      width: 18px; height: 22px; color: #777; cursor: grab; font-size: 15px; touch-action: none; }}
.multae-drag-handle:active {{ cursor: grabbing; }}
.multae-embed-figure.dragging {{ opacity: 0.55; }}
.multae-embed-figure.over {{ outline: 2px dashed #d9822b; outline-offset: 3px; }}
.multae-media-tools .multae-delete {{ color: #a33; }}
.multae-video-shell {{ position: relative; display: inline-block; max-width: 100%; line-height: 0; }}
.multae-embed-video {{ display: block; max-width: 100%; border-radius: 6px; background: #111; min-height: 180px; }}
.multae-video-poster {{ position: absolute; inset: 0; display: flex; flex-direction: column;
                        align-items: center; justify-content: center; gap: 4px; color: #fff;
                        background: #0008; border-radius: 6px; font-size: 13px; line-height: 1.2; }}
.multae-play {{ width: 42px; height: 42px; border-radius: 50%; background: #000a; display: flex;
                align-items: center; justify-content: center; font-size: 18px; padding-left: 3px; }}
.multae-video-shell.playing .multae-video-poster {{ display: none; }}
.multae-video-shell.multae-video-pending {{ display:flex; align-items:center; justify-content:center;
  min-height:180px; width:min(100%,480px); border:1px dashed #bbb; border-radius:6px;
  background:#f7f7f7; }}
.multae-video-pending .multae-video-poster {{ position:static; inset:auto; color:#555;
  gap:8px; font-size:14px; }}
.multae-pending-hint {{ font-size:12px; color:#888; }}
.multae-pending-spinner {{ width:22px; height:22px; border:3px solid #ccc;
  border-top-color:#555; border-radius:50%; animation:multae-spin 1s linear infinite; }}
@keyframes multae-spin {{ to {{ transform: rotate(360deg); }} }}
.multae-embed-audio {{ display: block; width: 100%; max-width: 520px; margin: 0; }}
.multae-embed-file {{ display: inline-block; padding: 0.35em 0.6em; margin: 0.2em 0;
                    background: #f2f2f2; border-radius: 5px; text-decoration: none; }}
.multae-embed-missing {{ color: #b03030; background: #fff0f0; padding: 0.1em 0.3em; }}
a {{ color: #2767b1; }}
.category-file-card {{ display: inline-flex; align-items: center; gap: 8px; max-width: 100%;
    margin: 0.25em 0; padding: 6px 9px; border: 1px solid #d8d8d8; border-radius: 7px;
    background: #fafafa; cursor: pointer; vertical-align: middle; }}
.category-file-card:hover {{ background: #f0f5fb; border-color: #a9c4e0; }}
.category-file-card:focus {{ outline: 2px solid #7aa7d8; outline-offset: 1px; }}
.category-file-icon {{ font-size: 18px; line-height: 1; }}
.category-file-main {{ display: flex; flex-direction: column; min-width: 0; }}
.category-file-title {{ font-weight: 600; color: #222; overflow: hidden; text-overflow: ellipsis;
    white-space: nowrap; max-width: 520px; }}
.category-file-meta {{ color: #777; font-size: 12px; line-height: 1.35; }}
.category-file-missing {{ color: #b03030; background: #fff0f0; padding: 0.1em 0.3em; }}
.math-display {{ display: block; margin: 0.7em 0; overflow-x: auto; }}
.math-inline {{ display: inline-block; }}
{_pygments_css(mode)}
{_POSITION_STYLES}
{_IMAGE_ZOOM_STYLES}
{_preview_theme_css(mode)}
</style></head>
<body><article{pos_class}>{body}</article>
<div class="category-pos-nav" id="category-pos-nav" hidden>
  <button type="button" id="category-pos-back" aria-label="上一个跳转" title="上一个跳转 (Alt+←)">←</button>
  <button type="button" id="category-pos-forward" aria-label="下一个跳转" title="下一个跳转 (Alt+→)">→</button>
</div>
<div class="multae-lightbox" id="multae-lightbox" role="dialog" aria-modal="true" aria-label="图片预览" hidden>
  <img class="multae-lightbox-image" id="multae-lightbox-image" alt="">
  <button type="button" class="multae-lightbox-close" id="multae-lightbox-close" aria-label="关闭" title="关闭 (Esc)">×</button>
</div>
<script>{math_js}</script>
<script>
window.__categorySetFontSize = function (px) {{
  if (typeof px === 'number' && isFinite(px) && px > 0) {{
    document.body.style.fontSize = px + 'px';
  }}
}};
window.__multaeInitPreview = function () {{
  document.querySelectorAll('[data-tex]').forEach(function (el) {{
    var display = el.classList.contains('math-display');
    try {{
      katex.render(el.getAttribute('data-tex'), el, {{displayMode: display, throwOnError: false, trust: true}});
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
}};
</script>
<script>{_EMBED_SCRIPT}</script>
<script>{_POSITION_SCRIPT}</script>
<script>{_IMAGE_ZOOM_SCRIPT}</script>
<script>
window.__multaeInitFileCards = function () {{
  document.querySelectorAll('.category-file-card').forEach(function (card) {{
    function open(event) {{
      event.preventDefault();
      var id = Number(card.getAttribute('data-file-id'));
      try {{
        if (window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.openFile) {{
          window.webkit.messageHandlers.openFile.postMessage(id);
        }}
      }} catch (e) {{}}
    }}
    card.addEventListener('click', open);
    card.addEventListener('keydown', function (event) {{
      if (event.key === 'Enter' || event.key === ' ') open(event);
    }});
  }});
}};
window.__multaeInitAll = function () {{
  window.__multaeInitPreview();
  window.__multaeInitEmbeds();
  window.__multaeInitFileCards();
  window.__multaeInitImageZoom();
}};
window.__multaeSetBody = function (html) {{
  var article = document.querySelector('article');
  if (!article) return;
  if (window.__multaeCloseImageZoom) {{ window.__multaeCloseImageZoom(); }}
  article.innerHTML = html;
  window.__multaeInitAll();
}};
window.__multaeInitAll();
</script></body></html>"""
