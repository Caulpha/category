"""Small, deterministic one-hop relation graph for the right pane.

The graph answers one question: "what is directly around this file or tag?"
It is rendered as SVG in a WebView, which keeps the right pane lightweight and
gives us the same hover/tooltip behaviour as the rest of the app.  Nodes are
small circles with full labels, laid out on one or two rings; the SVG is
pannable and can be zoomed over a wide range.  Clicking a node opens its file
or tag through the host callback; no force-directed movement and no general
graph editor.
"""

from __future__ import annotations

import html
import json
import math
import os
import unicodedata
from dataclasses import dataclass
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("WebKit", "6.0")
from gi.repository import Gdk, Gtk, Pango, WebKit  # noqa: E402

from . import db, service  # noqa: E402

_MAX_NODES = 24
_MAX_EDGES = 60
_NODE_RADIUS = 6.0
_CENTER_RADIUS = 6.0
_RING_SINGLE = 96.0
_RING_OUTER = 104.0
_RING_INNER = 66.0
_VIEW_WIDTH = 320
_VIEW_HEIGHT = 280
_LABEL_FONT_SIZE = 14.0
_CHAR_EM = 0.5625
_WIDE_CHAR_EM = 1.025


@dataclass(frozen=True)
class _Node:
    key: str
    label: str
    kind: str
    center: bool = False


@dataclass(frozen=True)
class _Edge:
    src: str
    dst: str
    label: str
    info: str


#: Keep the first WebView alive so later graph tabs can share its web process.
#: Creating a related view is typically 5-7x faster than a cold WebKit process.
_PRIMARY_WEBVIEW: WebKit.WebView | None = None


def _new_webview() -> WebKit.WebView:
    global _PRIMARY_WEBVIEW
    if _PRIMARY_WEBVIEW is None:
        _PRIMARY_WEBVIEW = WebKit.WebView()
        return _PRIMARY_WEBVIEW
    try:
        return WebKit.WebView(related_view=_PRIMARY_WEBVIEW)
    except TypeError:
        return WebKit.WebView()


class GraphView(Gtk.Box):
    """Render a tag/file graph for the current page."""

    def __init__(
        self,
        *,
        on_activate: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.set_hexpand(True)
        self.set_vexpand(True)
        self._on_activate = on_activate
        self._kind: str | None = None
        self._entity_id: int | None = None
        self._root_source: str | None = None
        self._show_edge_info = True
        self._file_mode = "both"
        self._tag_mode = "both"
        self._nodes: list[_Node] = []
        self._edges: list[_Edge] = []
        self._node_data: dict[str, dict[str, Any]] = {}
        self._center: str | None = None
        self._empty = "当前页面没有关系图"
        self._is_relation = False
        self._syncing_modes = False

        self.set_margin_start(8)
        self.set_margin_end(8)
        self.set_margin_top(4)

        self._title = Gtk.Label(xalign=0)
        self._title.add_css_class("heading")
        self._title.set_ellipsize(Pango.EllipsizeMode.END)
        self._title.set_tooltip_text("当前页面的局部关系图")
        self.append(self._title)

        self._mode_grid = Gtk.Grid(column_spacing=4, row_spacing=4)
        self._mode_buttons: dict[str, Gtk.ToggleButton] = {}
        first: Gtk.ToggleButton | None = None
        for index, mode in enumerate(("out", "in", "both", "relation")):
            button = Gtk.ToggleButton(label=mode)
            button.add_css_class("flat")
            button.add_css_class("graph-mode")
            if first is not None:
                button.set_group(first)
            else:
                first = button
            button.connect("toggled", lambda b, m=mode: self._on_mode_toggled(b, m))
            self._mode_buttons[mode] = button
            self._mode_grid.attach(button, index % 2, index // 2, 1, 1)
        self._configure_mode_buttons("tag")
        self.append(self._mode_grid)

        self._webview = _new_webview()
        self._webview.set_hexpand(True)
        self._webview.set_vexpand(True)
        self._webview.set_size_request(-1, 190)
        self._webview.set_background_color(Gdk.RGBA(0, 0, 0, 0))
        self._webview.set_tooltip_text("滚轮缩放、拖动平移；点击节点打开内容页；悬停连线查看关系标签和备注")
        self._install_node_bridge()
        self.append(self._webview)

        self._hint = Gtk.Label(xalign=0)
        self._hint.add_css_class("dim-label")
        self._hint.set_wrap(True)
        self._hint.set_text("滚轮缩放、拖动平移；悬停连线查看关系标签和备注")
        self.append(self._hint)

        self._show_empty("当前页面没有关系图")

    # -- public API ----------------------------------------------------
    def _install_node_bridge(self) -> None:
        manager = self._webview.get_user_content_manager()
        manager.register_script_message_handler("graphNode")
        manager.connect("script-message-received::graphNode", self._on_node_message)

    def _on_node_message(self, _manager: Any, result: Any) -> None:
        try:
            value = result.get_js_value() if hasattr(result, "get_js_value") else result
            payload = json.loads(value.to_string())
        except Exception:
            return
        key = str(payload.get("key") or "")
        node = self._node_data.get(key)
        if node is not None and self._on_activate is not None:
            self._on_activate(dict(node))

    def set_context(self, kind: str, entity_id: int) -> None:
        """Point the graph at a file or tag page."""
        if kind not in {"file", "tag"}:
            self.clear()
            return
        entity_id = int(entity_id)
        same = self._kind == kind and self._entity_id == entity_id
        self._kind = kind
        self._entity_id = entity_id
        self._root_source = None
        self._show_edge_info = True
        if not same:
            if kind == "file":
                self._file_mode = "both"
            else:
                self._tag_mode = "both"
        self._load()

    def set_root_context(self, tag_id: int, source: str = "virtual") -> None:
        """Show the units below a virtual/graph directory root, without the root."""
        if source not in {"virtual", "graph"}:
            self.clear()
            return
        self._kind = "root"
        self._entity_id = int(tag_id)
        self._root_source = source
        self._show_edge_info = False
        self._load()

    def tab_title(self) -> str:
        """Title for a standalone tab hosting this graph."""
        return self._title.get_text() or "关系图"

    def clear(self, message: str = "当前页面没有关系图") -> None:
        """Show a neutral empty state."""
        self._kind = None
        self._entity_id = None
        self._root_source = None
        self._show_edge_info = True
        self._nodes = []
        self._edges = []
        self._node_data = {}
        self._center = None
        self._is_relation = False
        self._file_mode = "both"
        self._tag_mode = "both"
        self._title.set_text("关系图")
        self._mode_grid.set_visible(False)
        self._hint.set_text("")
        self._show_empty(message)

    def refresh(self) -> None:
        self._load()

    # -- data ----------------------------------------------------------
    def _load(self) -> None:
        if self._kind is None or self._entity_id is None:
            return
        try:
            with db.connect() as conn:
                if self._kind == "root":
                    raw = service.root_graph(
                        conn, self._entity_id, self._root_source or "virtual"
                    )
                elif self._kind == "file":
                    raw = service.file_graph(conn, self._entity_id, self._file_mode)
                else:
                    raw = service.tag_graph(conn, self._entity_id, self._tag_mode)
                    if self._tag_mode == "relation" and not raw.get("is_relation"):
                        self._tag_mode = "both"
                        raw = service.tag_graph(conn, self._entity_id, self._tag_mode)
                    elif (
                        self._tag_mode == "both"
                        and raw.get("is_relation")
                        and not raw.get("edges")
                    ):
                        # A relation tag usually has instances rather than
                        # tag-to-tag edges; show those instead of an empty ring.
                        self._tag_mode = "relation"
                        raw = service.tag_graph(conn, self._entity_id, "relation")
        except Exception as exc:
            self.clear(f"无法读取关系图：{exc}")
            return

        nodes = [
            _Node(
                key=str(node["key"]),
                label=str(node["label"]),
                kind=str(node.get("kind", "file")),
                center=bool(node.get("center")),
            )
            for node in raw.get("nodes", [])
        ][:_MAX_NODES]
        allowed = {node.key for node in nodes}
        edges = [
            _Edge(
                src=str(edge["src"]),
                dst=str(edge["dst"]),
                label=str(edge.get("label", "")),
                info=str(edge.get("info") or ""),
            )
            for edge in raw.get("edges", [])
            if str(edge.get("src")) in allowed and str(edge.get("dst")) in allowed
        ][:_MAX_EDGES]
        self._nodes = nodes
        self._edges = edges
        self._node_data = {
            str(node.get("key")): dict(node) for node in raw.get("nodes", [])
        }
        self._center = str(raw["center"]) if raw.get("center") else None
        self._empty = str(raw.get("empty") or "没有可显示的关系")
        self._is_relation = bool(raw.get("is_relation"))
        self._show_edge_info = bool(raw.get("edge_info", True))
        self._title.set_text(str(raw.get("title") or "关系图"))

        if self._kind == "root":
            self._mode_grid.set_visible(False)
            self._hint.set_text("滚轮缩放、拖动平移；点击节点打开内容页，右键进入内容页")
        else:
            is_tag = self._kind == "tag"
            self._configure_mode_buttons(self._kind)
            self._mode_grid.set_visible(True)
            self._sync_modes(self._tag_mode if is_tag else self._file_mode)
            if is_tag:
                self._hint.set_text(
                    "滚轮缩放、拖动平移；可切换出边、入边、融合或关系视图；悬停连线查看关系标签和备注"
                )
            else:
                self._hint.set_text(
                    "tag 作为连线；可切换作为源、作为靶或混合；滚轮缩放、拖动平移；悬停连线查看 tag 名称和备注"
                )
        self._render()

    def _configure_mode_buttons(self, kind: str | None) -> None:
        if kind == "file":
            labels = {"out": "作为源", "in": "作为靶", "both": "混合"}
            tips = {
                "out": "只显示当前文件作为源的关系",
                "in": "只显示指向当前文件的关系",
                "both": "同时显示作为源和作为靶的关系",
            }
        else:
            labels = {"out": "出边", "in": "入边", "both": "融合", "relation": "关系"}
            tips = {
                "out": "只显示从当前标签出发的关系",
                "in": "只显示指向当前标签的关系",
                "both": "同时显示出边和入边",
                "relation": "把当前标签作为关系，显示它的实例",
            }
        for mode, button in self._mode_buttons.items():
            if mode == "relation":
                button.set_visible(kind == "tag")
                if kind != "tag":
                    continue
            button.set_label(labels.get(mode, mode))
            button.set_tooltip_text(tips.get(mode, ""))

    def _sync_modes(self, active_mode: str) -> None:
        self._syncing_modes = True
        try:
            for mode, button in self._mode_buttons.items():
                button.set_sensitive(mode != "relation" or self._is_relation)
                button.set_active(mode == active_mode)
        finally:
            self._syncing_modes = False

    def _on_mode_toggled(self, button: Gtk.ToggleButton, mode: str) -> None:
        if self._syncing_modes or not button.get_active():
            return
        if self._kind == "file":
            if mode == "relation":
                return
            self._file_mode = mode
        else:
            self._tag_mode = mode
        self._load()

    def _show_empty(self, message: str) -> None:
        self._empty = message
        self._nodes = []
        self._edges = []
        self._node_data = {}
        self._center = None
        body = f'<div class="empty">{html.escape(message)}</div>'
        self._webview.load_html(self._page(body), "about:blank")

    # -- HTML/SVG rendering -------------------------------------------
    def _render(self) -> None:
        if not self._nodes or (not self._edges and self._kind != "root"):
            body = f'<div class="empty">{html.escape(self._empty)}</div>'
            self._webview.load_html(self._page(body), "about:blank")
            return

        circles = self._layout()
        max_label = max(
            (self._text_width(self._display_label(node)) for node in self._nodes),
            default=0.0,
        )
        extra = max(60.0, max_label / 2.0 - 48.0)
        view_width = _VIEW_WIDTH + 2 * extra
        view_left = -extra
        parts = [
            '<div id="viewport"><div id="canvas">',
            f'<svg viewBox="{view_left:.1f} 0 {view_width:.1f} {_VIEW_HEIGHT}" '
            'preserveAspectRatio="xMidYMid meet" xmlns="http://www.w3.org/2000/svg">',
            "<defs><marker id=\"arrow\" viewBox=\"0 0 10 10\" refX=\"9\" refY=\"5\" "
            "markerWidth=\"5\" markerHeight=\"5\" orient=\"auto-start-reverse\">"
            '<path d="M 0 0 L 10 5 L 0 10 z" fill="#8a8a8a"/></marker></defs>',
        ]
        pair_count: dict[tuple[str, str], int] = {}
        pair_index: dict[tuple[str, str], int] = {}
        for edge in self._edges:
            pair = tuple(sorted((edge.src, edge.dst)))
            pair_count[pair] = pair_count.get(pair, 0) + 1
        for edge in self._edges:
            pair = tuple(sorted((edge.src, edge.dst)))
            index = pair_index.get(pair, 0)
            pair_index[pair] = index + 1
            offset = (index - (pair_count[pair] - 1) / 2) * 4.0
            geometry = self._edge_geometry(edge, circles, offset)
            if geometry is None:
                continue
            x1, y1, x2, y2 = geometry
            label = html.escape(edge.label, quote=True)
            info = html.escape(edge.info, quote=True)
            if self._show_edge_info:
                parts.append(
                    f'<g class="edge" data-label="{label}" data-info="{info}">'
                    f'<line class="edge-hit" x1="{x1:.1f}" y1="{y1:.1f}" '
                    f'x2="{x2:.1f}" y2="{y2:.1f}"/>'
                    f'<line class="edge-line" x1="{x1:.1f}" y1="{y1:.1f}" '
                    f'x2="{x2:.1f}" y2="{y2:.1f}"/>'
                    "</g>"
                )
            else:
                parts.append(
                    f'<g class="edge plain">'
                    f'<line class="edge-line" x1="{x1:.1f}" y1="{y1:.1f}" '
                    f'x2="{x2:.1f}" y2="{y2:.1f}"/>'
                    "</g>"
                )
        center_y = _VIEW_HEIGHT / 2
        for node in self._nodes:
            circle = circles.get(node.key)
            if circle is None:
                continue
            x, y, radius = circle
            cls = "node center" if node.center else f"node {node.kind}"
            display_label = self._display_label(node)
            full = html.escape(node.label, quote=True)
            if y < center_y:
                label_y = max(10.0, y - radius - 5.0)
            else:
                label_y = min(_VIEW_HEIGHT - 3.0, y + radius + 11.0)
            parts.append(
                f'<g class="{cls}" data-key="{html.escape(node.key, quote=True)}">'
                f"<title>{full}</title>"
                f'<circle class="hit" cx="{x:.1f}" cy="{y:.1f}" r="{max(14.0, radius + 8):.1f}"/>'
                f'<circle class="ball" cx="{x:.1f}" cy="{y:.1f}" r="{radius:.1f}"/>'
                f'<text class="label" x="{x:.1f}" y="{label_y:.1f}">'
                f"{html.escape(display_label)}</text>"
                "</g>"
            )
        parts.append("</svg></div></div>")
        parts.append(
            '<div id="tip" class="tip"></div>'
            '<div id="node-menu" class="node-menu">'
            '<button type="button">进入内容页</button>'
            "</div>"
            '<div class="zoom-controls" aria-label="图谱缩放">'
            '<button type="button" data-zoom="out" title="缩小">−</button>'
            '<span id="zoom-value">100%</span>'
            '<button type="button" data-zoom="in" title="放大">+</button>'
            '<button type="button" data-zoom="reset" title="恢复 1:1">1:1</button>'
            "</div>"
            "<script>"
            "const tip=document.getElementById('tip');"
            "const nodeMenu=document.getElementById('node-menu');"
            "let nodeMenuKey='';"
            "function sendNode(key){"
            "  if(window.webkit&&window.webkit.messageHandlers.graphNode){"
            "    window.webkit.messageHandlers.graphNode.postMessage(JSON.stringify({key:key}));"
            "  }"
            "}"
            "function hideNodeMenu(){nodeMenu.style.display='none';nodeMenuKey='';}"
            "function showNodeMenu(x,y,key){"
            "  nodeMenuKey=key;nodeMenu.style.display='block';"
            "  const w=nodeMenu.offsetWidth,h=nodeMenu.offsetHeight;"
            "  nodeMenu.style.left=Math.max(4,Math.min(x,window.innerWidth-w-4))+'px';"
            "  nodeMenu.style.top=Math.max(4,Math.min(y,window.innerHeight-h-4))+'px';"
            "}"
            "nodeMenu.querySelector('button').addEventListener('click',function(e){"
            "  e.stopPropagation();const key=nodeMenuKey;hideNodeMenu();sendNode(key);"
            "});"
            "document.addEventListener('click',function(e){"
            "  if(!nodeMenu.contains(e.target))hideNodeMenu();"
            "});"
            "function nodeAt(e){"
            "  let t=e.target;"
            "  let g=t&&t.closest?t.closest('.node'):null;"
            "  if(!g){"
            "    const el=document.elementFromPoint(e.clientX,e.clientY);"
            "    g=el&&el.closest?el.closest('.node'):null;"
            "  }"
            "  return g;"
            "}"
            "document.addEventListener('click',function(e){"
            "  if(nodeMenu.contains(e.target))return;"
            "  const g=nodeAt(e);"
            "  if(!g){hideNodeMenu();return;}"
            "  e.preventDefault();e.stopPropagation();"
            "  hideNodeMenu();sendNode(g.dataset.key);"
            "},true);"
            "document.addEventListener('contextmenu',function(e){"
            "  const g=nodeAt(e);"
            "  if(!g)return;"
            "  e.preventDefault();e.stopPropagation();"
            "  showNodeMenu(e.clientX,e.clientY,g.dataset.key);"
            "},true);"
            "document.querySelectorAll('.edge').forEach(function(g){"
            "  const hit=g.querySelector('.edge-hit');"
            "  if(!hit)return;"
            "  function show(e){"
            "    const label=g.dataset.label||'';"
            "    const info=g.dataset.info||'（无备注）';"
            "    tip.textContent='名称：'+label+'\\n备注：'+info;"
            "    tip.style.display='block';"
            "    const w=Math.min(220,window.innerWidth-16);"
            "    let left=e.clientX+10; if(left+w>window.innerWidth){left=e.clientX-w-10;}"
            "    let top=e.clientY+12; if(top+70>window.innerHeight){top=e.clientY-70;}"
            "    tip.style.left=Math.max(4,left)+'px'; tip.style.top=Math.max(4,top)+'px';"
            "    document.querySelectorAll('.edge.hover').forEach(function(x){x.classList.remove('hover');});"
            "    g.classList.add('hover');"
            "  }"
            "  hit.addEventListener('mouseenter',show);"
            "  hit.addEventListener('mousemove',show);"
            "  hit.addEventListener('mouseleave',function(){"
            "    tip.style.display='none'; g.classList.remove('hover');"
            "  });"
            "});"
            "const vp=document.getElementById('viewport');"
            "const canvas=document.getElementById('canvas');"
            "const zoomValue=document.getElementById('zoom-value');"
            "let scale=1,tx=0,ty=0;"
            "function clampScale(v){return Math.min(8,Math.max(0.25,v));}"
            "function apply(){canvas.style.transform='translate('+tx+'px,'+ty+'px) scale('+scale+')';"
            "  zoomValue.textContent=Math.round(scale*100)+'%';}"
            "function zoomAt(clientX,clientY,factor){"
            "  const next=clampScale(scale*factor);"
            "  if(next===scale)return;"
            "  const r=vp.getBoundingClientRect();"
            "  const x=clientX-r.left,y=clientY-r.top,k=next/scale;"
            "  tx=x-(x-tx)*k; ty=y-(y-ty)*k; scale=next; apply();"
            "}"
            "vp.addEventListener('wheel',function(e){"
            "  e.preventDefault();"
            "  zoomAt(e.clientX,e.clientY,e.deltaY<0?1.18:1/1.18);"
            "},{passive:false});"
            "let drag=null;"
            "vp.addEventListener('pointerdown',function(e){"
            "  if(e.button!==0||e.target.closest('.edge')||e.target.closest('.node')||e.target.closest('.zoom-controls'))return;"
            "  drag={x:e.clientX,y:e.clientY,tx:tx,ty:ty};"
            "  vp.setPointerCapture(e.pointerId); vp.classList.add('dragging');"
            "});"
            "vp.addEventListener('pointermove',function(e){"
            "  if(!drag)return;"
            "  tx=drag.tx+(e.clientX-drag.x); ty=drag.ty+(e.clientY-drag.y); apply();"
            "});"
            "function endDrag(e){"
            "  if(!drag)return; drag=null; vp.classList.remove('dragging');"
            "  try{vp.releasePointerCapture(e.pointerId);}catch(_){ }"
            "}"
            "vp.addEventListener('pointerup',endDrag);"
            "vp.addEventListener('pointercancel',endDrag);"
            "vp.addEventListener('dblclick',function(e){"
            "  if(e.target.closest('.edge'))return;"
            "  scale=1;tx=0;ty=0;apply();"
            "});"
            "document.querySelectorAll('[data-zoom]').forEach(function(btn){"
            "  btn.addEventListener('click',function(e){"
            "    e.stopPropagation();"
            "    const r=vp.getBoundingClientRect();"
            "    const x=r.left+r.width/2,y=r.top+r.height/2;"
            "    const action=btn.dataset.zoom;"
            "    if(action==='in')zoomAt(x,y,1.6);"
            "    else if(action==='out')zoomAt(x,y,1/1.6);"
            "    else{scale=1;tx=0;ty=0;apply();}"
            "  });"
            "});"
            "apply();"
            "</script>"
        )
        self._webview.load_html(self._page("".join(parts), show_zoom=True), "about:blank")

    def _page(self, body: str, *, show_zoom: bool = False) -> str:
        zoom = (
            "#viewport{position:relative;width:100vw;height:100vh;overflow:hidden;cursor:grab;"
            "touch-action:none;user-select:none;}"
            "#viewport.dragging{cursor:grabbing;}"
            "#canvas{position:absolute;inset:0;transform-origin:0 0;will-change:transform;}"
            "svg{display:block;width:100%;height:100%;}"
            ".zoom-controls{position:fixed;right:6px;top:6px;display:flex;align-items:center;"
            "gap:2px;z-index:10;background:rgba(255,255,255,.86);border-radius:6px;"
            "padding:2px;box-shadow:0 1px 3px rgba(0,0,0,.18);}"
            ".zoom-controls button{border:0;background:transparent;color:#333;"
            "font-size:13px;line-height:1;padding:4px 6px;border-radius:4px;cursor:pointer;}"
            ".zoom-controls button:hover{background:rgba(0,0,0,.08);}"
            "#zoom-value{font-size:9px;color:#666;min-width:30px;text-align:center;}"
            if show_zoom
            else ""
        )
        return (
            "<!doctype html><html><head><meta charset='utf-8'>"
            "<style>"
            "html,body{margin:0;padding:0;height:100%;background:transparent;overflow:hidden;"
            "font-family:sans-serif;color:#1b1b1b;}"
            "svg{display:block;width:100vw;height:100vh;}"
            ".edge-line{stroke:#8a8a8a;stroke-width:1.3;fill:none;"
            "marker-end:url(#arrow);}"
            ".edge-hit{stroke:transparent;stroke-width:14;fill:none;cursor:pointer;}"
            ".edge.hover .edge-line{stroke:#2170c9;stroke-width:2.4;}"
            ".node circle{fill:#f5f5f5;stroke:#8d8d8d;stroke-width:1.1;}"
            ".node{cursor:pointer;}"
            ".node .hit{fill:transparent;stroke:none;}"
            ".node:hover .ball{stroke:#2170c9;stroke-width:2.0;}"
            ".node.tag circle{fill:#edf7f0;stroke:#5a9a72;}"
            ".node.center circle.ball{fill:#e4f6e8;stroke:#2f8f4e;stroke-width:1.6;}"
            ".node.center circle.hit{fill:transparent;stroke:none;}"
            f".node text{{font-size:{_LABEL_FONT_SIZE:g}px;fill:#444;"
            "text-anchor:middle;pointer-events:auto;}"
            f".node.center text{{font-size:{_LABEL_FONT_SIZE:g}px;font-weight:600;"
            "fill:#1f6b3a;}"
            ".empty{display:flex;align-items:center;justify-content:center;"
            "height:100vh;color:#6b6b6b;font-size:12px;padding:8px;box-sizing:border-box;"
            "text-align:center;}"
            ".tip{display:none;position:fixed;z-index:9;max-width:220px;"
            "padding:6px 8px;border-radius:6px;background:rgba(24,24,24,.92);"
            "color:#fff;font-size:11px;line-height:1.35;white-space:pre-line;"
            "pointer-events:none;}"
            ".node-menu{display:none;position:fixed;z-index:11;background:white;"
            "border:1px solid rgba(0,0,0,.22);border-radius:6px;padding:3px;"
            "box-shadow:0 3px 10px rgba(0,0,0,.22);}"
            ".node-menu button{border:0;background:transparent;color:#1b1b1b;"
            "font-size:12px;padding:6px 10px;border-radius:4px;cursor:pointer;"
            "white-space:nowrap;}"
            ".node-menu button:hover{background:rgba(0,0,0,.08);}"
            + zoom
            + "</style></head><body>"
            + body
            + "</body></html>"
        )

    def _layout(self) -> dict[str, tuple[float, float, float]]:
        center_node = next((node for node in self._nodes if node.key == self._center), None)
        others = [node for node in self._nodes if center_node is None or node.key != center_node.key]
        circles: dict[str, tuple[float, float, float]] = {}
        cx, cy = _VIEW_WIDTH / 2, _VIEW_HEIGHT / 2
        if center_node is not None:
            circles[center_node.key] = (cx, cy, _CENTER_RADIUS)
        if len(others) <= 10:
            rings = [(_RING_SINGLE if center_node is not None else _RING_OUTER, others)]
        else:
            rings = [
                (_RING_OUTER, others[0::2]),
                (_RING_INNER, others[1::2]),
            ]
        for radius, group in rings:
            count = max(1, len(group))
            for index, node in enumerate(group):
                angle = -math.pi / 2 + 2 * math.pi * index / count
                if radius == _RING_INNER and len(rings) > 1:
                    angle += 0.18
                x = cx + radius * math.cos(angle)
                y = cy + radius * math.sin(angle)
                circles[node.key] = (x, y, _NODE_RADIUS)
        return circles

    @staticmethod
    def _display_label(node: "_Node") -> str:
        if node.kind != "file":
            return node.label
        return os.path.splitext(node.label)[0] or node.label

    @staticmethod
    def _text_width(label: str) -> float:
        width = 0.0
        for char in label:
            em = _WIDE_CHAR_EM if unicodedata.east_asian_width(char) in {"W", "F"} else _CHAR_EM
            width += em * _LABEL_FONT_SIZE
        return width

    def _edge_geometry(
        self,
        edge: _Edge,
        circles: dict[str, tuple[float, float, float]],
        offset: float,
    ) -> tuple[float, float, float, float] | None:
        src = circles.get(edge.src)
        dst = circles.get(edge.dst)
        if src is None or dst is None:
            return None
        sx, sy = src[0], src[1]
        dx, dy = dst[0], dst[1]
        if abs(dx - sx) < 0.001 and abs(dy - sy) < 0.001:
            return None
        x1, y1 = self._border_point(src, dx, dy)
        x2, y2 = self._border_point(dst, sx, sy)
        length = math.hypot(x2 - x1, y2 - y1)
        if length > 0.001 and abs(offset) > 0.001:
            nx = -(y2 - y1) / length * offset
            ny = (x2 - x1) / length * offset
            x1 += nx
            y1 += ny
            x2 += nx
            y2 += ny
        return x1, y1, x2, y2

    @staticmethod
    def _border_point(
        circle: tuple[float, float, float], tx: float, ty: float
    ) -> tuple[float, float]:
        cx, cy, radius = circle
        dx, dy = tx - cx, ty - cy
        length = math.hypot(dx, dy)
        if length < 0.001:
            return cx, cy
        return cx + dx / length * (radius + 1.0), cy + dy / length * (radius + 1.0)
