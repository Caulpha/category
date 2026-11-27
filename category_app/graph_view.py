"""Small, deterministic one-hop relation graph for the right pane.

The graph answers one question: "what is directly around this file or tag?"
It is rendered as SVG in a WebView, which keeps the right pane lightweight and
gives us the same hover/tooltip behaviour as the rest of the app.  Nodes are
laid out on a single ring; no force-directed movement and no general graph
editor.
"""

from __future__ import annotations

import html
import math
from dataclasses import dataclass
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("WebKit", "6.0")
from gi.repository import Gdk, Gtk, Pango, WebKit  # noqa: E402

from . import db, service  # noqa: E402

_MAX_NODES = 24
_MAX_EDGES = 60
_NODE_WIDTH = 112
_NODE_HEIGHT = 28
_CENTER_WIDTH = 124
_CENTER_HEIGHT = 32
_VIEW_WIDTH = 320
_VIEW_HEIGHT = 280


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


class GraphView(Gtk.Box):
    """Render a tag/file graph for the current page."""

    def __init__(self) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self._kind: str | None = None
        self._entity_id: int | None = None
        self._tag_mode = "both"
        self._nodes: list[_Node] = []
        self._edges: list[_Edge] = []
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
        labels = (("out", "出边"), ("in", "入边"), ("both", "融合"), ("relation", "关系"))
        first: Gtk.ToggleButton | None = None
        for index, (mode, label) in enumerate(labels):
            button = Gtk.ToggleButton(label=label)
            button.add_css_class("flat")
            button.add_css_class("graph-mode")
            button.set_tooltip_text(
                {
                    "out": "只显示从当前标签出发的关系",
                    "in": "只显示指向当前标签的关系",
                    "both": "同时显示出边和入边",
                    "relation": "把当前标签作为关系，显示它的实例",
                }[mode]
            )
            if first is not None:
                button.set_group(first)
            else:
                first = button
            button.connect("toggled", lambda b, m=mode: self._on_mode_toggled(b, m))
            self._mode_buttons[mode] = button
            self._mode_grid.attach(button, index % 2, index // 2, 1, 1)
        self.append(self._mode_grid)

        self._webview = WebKit.WebView()
        self._webview.set_hexpand(True)
        self._webview.set_vexpand(True)
        self._webview.set_size_request(-1, 190)
        self._webview.set_background_color(Gdk.RGBA(0, 0, 0, 0))
        self._webview.set_tooltip_text("悬停连线查看关系标签和备注")
        self.append(self._webview)

        self._hint = Gtk.Label(xalign=0)
        self._hint.add_css_class("dim-label")
        self._hint.set_wrap(True)
        self._hint.set_text("悬停连线查看关系标签和备注")
        self.append(self._hint)

        self._show_empty("当前页面没有关系图")

    # -- public API ----------------------------------------------------
    def set_context(self, kind: str, entity_id: int) -> None:
        """Point the graph at a file or tag page."""
        if kind not in {"file", "tag"}:
            self.clear()
            return
        entity_id = int(entity_id)
        same = self._kind == kind and self._entity_id == entity_id
        self._kind = kind
        self._entity_id = entity_id
        if not same:
            self._tag_mode = "both"
        self._load()

    def clear(self, message: str = "当前页面没有关系图") -> None:
        """Show a neutral empty state."""
        self._kind = None
        self._entity_id = None
        self._nodes = []
        self._edges = []
        self._center = None
        self._is_relation = False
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
                if self._kind == "file":
                    raw = service.file_graph(conn, self._entity_id)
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
        self._center = str(raw["center"]) if raw.get("center") else None
        self._empty = str(raw.get("empty") or "没有可显示的关系")
        self._is_relation = bool(raw.get("is_relation"))
        self._title.set_text(str(raw.get("title") or "关系图"))

        is_tag = self._kind == "tag"
        self._mode_grid.set_visible(is_tag)
        self._sync_modes()
        if is_tag:
            self._hint.set_text("悬停连线查看关系标签和备注；可切换出边、入边、融合或关系视图")
        else:
            self._hint.set_text("箭头方向表示关系方向；悬停连线查看关系标签和备注")
        self._render()

    def _sync_modes(self) -> None:
        self._syncing_modes = True
        try:
            for mode, button in self._mode_buttons.items():
                button.set_sensitive(mode != "relation" or self._is_relation)
                button.set_active(mode == self._tag_mode)
        finally:
            self._syncing_modes = False

    def _on_mode_toggled(self, button: Gtk.ToggleButton, mode: str) -> None:
        if self._syncing_modes or not button.get_active():
            return
        self._tag_mode = mode
        self._load()

    def _show_empty(self, message: str) -> None:
        self._empty = message
        self._nodes = []
        self._edges = []
        self._center = None
        body = f'<div class="empty">{html.escape(message)}</div>'
        self._webview.load_html(self._page(body), "about:blank")

    # -- HTML/SVG rendering -------------------------------------------
    def _render(self) -> None:
        if not self._nodes or not self._edges:
            body = f'<div class="empty">{html.escape(self._empty)}</div>'
            self._webview.load_html(self._page(body), "about:blank")
            return

        rects = self._layout()
        parts = [
            f'<svg viewBox="0 0 {_VIEW_WIDTH} {_VIEW_HEIGHT}" '
            'preserveAspectRatio="xMidYMid meet" xmlns="http://www.w3.org/2000/svg">',
            "<defs><marker id=\"arrow\" viewBox=\"0 0 10 10\" refX=\"9\" refY=\"5\" "
            "markerWidth=\"6\" markerHeight=\"6\" orient=\"auto-start-reverse\">"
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
            offset = (index - (pair_count[pair] - 1) / 2) * 5.0
            geometry = self._edge_geometry(edge, rects, offset)
            if geometry is None:
                continue
            x1, y1, x2, y2 = geometry
            label = html.escape(edge.label, quote=True)
            info = html.escape(edge.info, quote=True)
            parts.append(
                f'<g class="edge" data-label="{label}" data-info="{info}">'
                f'<line class="edge-hit" x1="{x1:.1f}" y1="{y1:.1f}" '
                f'x2="{x2:.1f}" y2="{y2:.1f}"/>'
                f'<line class="edge-line" x1="{x1:.1f}" y1="{y1:.1f}" '
                f'x2="{x2:.1f}" y2="{y2:.1f}"/>'
                "</g>"
            )
        for node in self._nodes:
            rect = rects.get(node.key)
            if rect is None:
                continue
            x, y, w, h = rect
            cls = "node center" if node.center else f"node {node.kind}"
            label = self._shorten_label(node.label)
            full = html.escape(node.label, quote=True)
            parts.append(
                f'<g class="{cls}"><title>{full}</title>'
                f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="7"/>'
                f'<text x="{x + w / 2:.1f}" y="{y + h / 2 + 4:.1f}">{html.escape(label)}</text>'
                "</g>"
            )
        parts.append("</svg>")
        parts.append(
            '<div id="tip" class="tip"></div>'
            "<script>"
            "const tip=document.getElementById('tip');"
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
            "</script>"
        )
        self._webview.load_html(self._page("".join(parts)), "about:blank")

    def _page(self, body: str) -> str:
        return (
            "<!doctype html><html><head><meta charset='utf-8'>"
            "<style>"
            "html,body{margin:0;padding:0;background:transparent;overflow:hidden;"
            "font-family:sans-serif;color:#1b1b1b;}"
            "svg{display:block;width:100vw;height:100vh;}"
            ".edge-line{stroke:#8a8a8a;stroke-width:1.4;fill:none;"
            "marker-end:url(#arrow);}"
            ".edge-hit{stroke:transparent;stroke-width:14;fill:none;cursor:pointer;}"
            ".edge.hover .edge-line{stroke:#2170c9;stroke-width:2.6;}"
            ".node rect{fill:#f3f3f3;stroke:#9a9a9a;stroke-width:1.2;}"
            ".node.tag rect{fill:#edf7f0;stroke:#5a9a72;}"
            ".node.center rect{fill:#e6f0fb;stroke:#2170c9;stroke-width:1.8;}"
            ".node text{font-size:10.5px;fill:#1b1b1b;text-anchor:middle;}"
            ".node.center text{font-size:11.5px;font-weight:600;}"
            ".empty{display:flex;align-items:center;justify-content:center;"
            "height:100vh;color:#6b6b6b;font-size:12px;padding:8px;box-sizing:border-box;"
            "text-align:center;}"
            ".tip{display:none;position:fixed;z-index:9;max-width:220px;"
            "padding:6px 8px;border-radius:6px;background:rgba(24,24,24,.92);"
            "color:#fff;font-size:11px;line-height:1.35;white-space:pre-line;"
            "pointer-events:none;}"
            "</style></head><body>" + body + "</body></html>"
        )

    def _layout(self) -> dict[str, tuple[float, float, float, float]]:
        center_node = next((node for node in self._nodes if node.key == self._center), None)
        others = [node for node in self._nodes if center_node is None or node.key != center_node.key]
        rects: dict[str, tuple[float, float, float, float]] = {}
        if center_node is not None:
            w = _CENTER_WIDTH
            h = _CENTER_HEIGHT
            cx, cy = _VIEW_WIDTH / 2, _VIEW_HEIGHT / 2
            rects[center_node.key] = (cx - w / 2, cy - h / 2, w, h)
            rx = _VIEW_WIDTH / 2 - _NODE_WIDTH / 2 - 6
            ry = _VIEW_HEIGHT / 2 - _NODE_HEIGHT / 2 - 6
            count = len(others)
            for index, node in enumerate(others):
                angle = -math.pi / 2 + 2 * math.pi * index / max(1, count)
                px = cx + rx * math.cos(angle)
                py = cy + ry * math.sin(angle)
                rects[node.key] = self._clamped_rect(px, py, _NODE_WIDTH, _NODE_HEIGHT)
        else:
            count = len(others)
            cx, cy = _VIEW_WIDTH / 2, _VIEW_HEIGHT / 2
            rx = _VIEW_WIDTH / 2 - _NODE_WIDTH / 2 - 6
            ry = _VIEW_HEIGHT / 2 - _NODE_HEIGHT / 2 - 6
            for index, node in enumerate(others):
                angle = -math.pi / 2 + 2 * math.pi * index / max(1, count)
                px = cx + rx * math.cos(angle)
                py = cy + ry * math.sin(angle)
                rects[node.key] = self._clamped_rect(px, py, _NODE_WIDTH, _NODE_HEIGHT)
        return rects

    @staticmethod
    def _clamped_rect(px: float, py: float, w: float, h: float) -> tuple[float, float, float, float]:
        x = min(max(4.0, px - w / 2), max(4.0, _VIEW_WIDTH - w - 4))
        y = min(max(4.0, py - h / 2), max(4.0, _VIEW_HEIGHT - h - 4))
        return x, y, w, h

    def _edge_geometry(
        self,
        edge: _Edge,
        rects: dict[str, tuple[float, float, float, float]],
        offset: float,
    ) -> tuple[float, float, float, float] | None:
        src = rects.get(edge.src)
        dst = rects.get(edge.dst)
        if src is None or dst is None:
            return None
        sx, sy = src[0] + src[2] / 2, src[1] + src[3] / 2
        dx, dy = dst[0] + dst[2] / 2, dst[1] + dst[3] / 2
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
        rect: tuple[float, float, float, float], tx: float, ty: float
    ) -> tuple[float, float]:
        x, y, w, h = rect
        cx, cy = x + w / 2, y + h / 2
        dx, dy = tx - cx, ty - cy
        if abs(dx) < 0.001 and abs(dy) < 0.001:
            return cx, cy
        scale = min((w / 2) / max(abs(dx), 0.001), (h / 2) / max(abs(dy), 0.001))
        return cx + dx * scale, cy + dy * scale

    @staticmethod
    def _shorten_label(label: str, limit: int = 11) -> str:
        if len(label) <= limit:
            return label
        return label[: limit - 1] + "…"
