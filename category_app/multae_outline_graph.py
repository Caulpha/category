"""Graph projection of the in-memory Multae outline.

This view is intentionally different from the tag/file relation graph: its
edges only mean "this heading is a child of that heading".  They therefore
carry no relation label, tooltip, or hover target.  Nodes are clickable and
jump to the corresponding heading, just like the tree rows beside them.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from html import escape

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
gi.require_version("WebKit", "6.0")
from gi.repository import Gdk, Gtk, WebKit  # noqa: E402

from .multae_outline import Outline, OutlineNode  # noqa: E402

MAX_GRAPH_NODES = 240
_NODE_WIDTH = 158.0
_NODE_HEIGHT = 34.0
_H_GAP = 18.0
_V_GAP = 52.0
_MARGIN = 12.0


@dataclass(frozen=True)
class GraphNode:
    """One heading placed in the graph."""

    node: OutlineNode
    label: str
    x: float
    y: float
    width: float
    height: float
    depth: int


@dataclass(frozen=True)
class OutlineEdge:
    """A parent/child edge; deliberately no label or hover payload."""

    source: OutlineNode
    target: OutlineNode


@dataclass(frozen=True)
class OutlineLayout:
    nodes: tuple[GraphNode, ...]
    edges: tuple[OutlineEdge, ...]
    width: int
    height: int
    truncated: bool


def build_outline_layout(
    outline: Outline,
    *,
    root_title: str = "文档",
    max_nodes: int = MAX_GRAPH_NODES,
) -> OutlineLayout:
    """Lay out the heading tree top-down, one row per depth.

    Children are ordered left-to-right; a parent sits above the centre of its
    children.  Layout is deterministic and does not depend on GTK state, which
    makes it cheap to test and keeps the drawing callback simple.
    """

    if max_nodes < 1:
        raise ValueError("max_nodes must be positive")

    placed: list[GraphNode] = []
    edges: list[OutlineEdge] = []
    cursor = _MARGIN
    slots = 0
    max_depth = 0
    truncated = False

    def visit(node: OutlineNode, depth: int) -> GraphNode | None:
        nonlocal cursor, slots, max_depth, truncated
        if slots >= max_nodes:
            truncated = True
            return None
        slots += 1
        children: list[GraphNode] = []
        for child in node.children:
            child_item = visit(child, depth + 1)
            if child_item is not None:
                children.append(child_item)

        if children:
            x = (children[0].x + children[-1].x) / 2.0
        else:
            x = cursor
            cursor += _NODE_WIDTH + _H_GAP
        label = root_title if node.synthetic else (node.title or "未命名标题")
        item = GraphNode(
            node=node,
            label=label or "文档",
            x=x,
            y=_MARGIN + depth * (_NODE_HEIGHT + _V_GAP),
            width=_NODE_WIDTH,
            height=_NODE_HEIGHT,
            depth=depth,
        )
        placed.append(item)
        edges.extend(OutlineEdge(node, child.node) for child in children)
        max_depth = max(max_depth, depth)
        return item

    root = visit(outline.root, 0)
    if root is None:  # pragma: no cover - max_nodes >= 1 guarantees a root
        placed = []
    placed.sort(key=lambda item: (item.y, item.x))
    width = int(max(240.0, cursor - _H_GAP + _MARGIN))
    height = int(
        max(
            180.0,
            _MARGIN * 2 + (max_depth + 1) * _NODE_HEIGHT + max_depth * _V_GAP,
        )
    )
    return OutlineLayout(
        nodes=tuple(placed),
        edges=tuple(edges),
        width=width,
        height=height,
        truncated=truncated,
    )


class OutlineGraph(Gtk.Box):
    """Heading graph; edges have no labels or hit areas, nodes are clickable."""

    def __init__(
        self,
        *,
        root_title: str = "文档",
        on_jump: Callable[[OutlineNode], None] | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add_css_class("multae-outline-graph")
        self._root_title = root_title or "文档"
        self._on_jump = on_jump
        self._outline: Outline | None = None
        self._layout: OutlineLayout | None = None
        self._active = False

        self._webview = WebKit.WebView()
        self._webview.set_hexpand(True)
        self._webview.set_vexpand(True)
        self._webview.set_size_request(-1, 180)
        self._webview.set_background_color(Gdk.RGBA(0, 0, 0, 0))
        self._install_node_bridge()
        self.append(self._webview)

        self._hint = Gtk.Label(xalign=0)
        self._hint.add_css_class("multae-sub")
        self._hint.add_css_class("multae-outline-graph-hint")
        self._hint.set_wrap(True)
        self._hint.set_text("标题层级图；点击节点定位；连线只表示父子关系")
        self.append(self._hint)

    def _install_node_bridge(self) -> None:
        manager = self._webview.get_user_content_manager()
        manager.register_script_message_handler("outlineNode")
        manager.connect("script-message-received::outlineNode", self._on_node_message)
        script = WebKit.UserScript.new(
            "document.addEventListener('click', function (event) {"
            " const target = event.target;"
            " if (!target || !target.closest) { return; }"
            " const node = target.closest('.node[data-index]');"
            " if (!node) { return; }"
            " window.webkit.messageHandlers.outlineNode.postMessage("
            " parseInt(node.getAttribute('data-index'), 10));"
            " });",
            WebKit.UserContentInjectedFrames.TOP_FRAME,
            WebKit.UserScriptInjectionTime.END,
            None,
            None,
        )
        manager.add_script(script)

    def _on_node_message(self, _manager, value) -> None:
        try:
            index = int(value.to_string())
        except (AttributeError, TypeError, ValueError):
            return
        self.activate_node(index)

    # -- public API ----------------------------------------------------
    def set_root_title(self, title: str) -> None:
        self._root_title = title or "文档"
        if self._active:
            self._render()

    def set_outline(self, outline: Outline | None) -> None:
        self._outline = outline
        if self._active:
            self._render()

    def set_active(self, active: bool) -> None:
        self._active = active
        if active:
            self._render()

    def set_current(self, node: OutlineNode | None) -> None:
        # The graph is a structural overview, not a second selection surface.
        # Keep the API for the panel, but do not reload the page on cursor moves.
        del node

    def activate_node(self, index: int) -> bool:
        """Invoke the graph's jump callback for the node at *index*."""

        if self._layout is None or index < 0 or index >= len(self._layout.nodes):
            return False
        node = self._layout.nodes[index].node
        if self._on_jump is None:
            return False
        self._on_jump(node)
        return True

    @property
    def layout(self) -> OutlineLayout | None:
        return self._layout

    # -- rendering -----------------------------------------------------
    def _render(self) -> None:
        if self._outline is None:
            self._layout = None
            self._webview.load_html(
                self._page('<div class="empty">还没有标题</div>'),
                "about:blank",
            )
            self._hint.set_text("标题层级图；点击节点定位；连线只表示父子关系")
            return
        layout = build_outline_layout(self._outline, root_title=self._root_title)
        self._layout = layout
        if layout.truncated:
            self._hint.set_text(
                f"标题层级图；仅显示前 {MAX_GRAPH_NODES} 个节点（含文档根）。"
                "点击节点定位；连线只表示父子关系"
            )
        else:
            self._hint.set_text("标题层级图；点击节点定位；连线只表示父子关系")
        self._webview.load_html(
            self._page(self._svg(layout)),
            "about:blank",
        )

    def _svg(self, layout: OutlineLayout) -> str:
        by_node = {id(item.node): item for item in layout.nodes}
        parts = [
            f'<svg class="outline-graph" viewBox="0 0 {layout.width} {layout.height}" '
            'preserveAspectRatio="xMidYMin meet" '
            'style="width:100%;height:auto;display:block" '
            'xmlns="http://www.w3.org/2000/svg">'
        ]
        for edge in layout.edges:
            source = by_node.get(id(edge.source))
            target = by_node.get(id(edge.target))
            if source is None or target is None:
                continue
            x1 = source.x + source.width / 2.0
            y1 = source.y + source.height
            x2 = target.x + target.width / 2.0
            y2 = target.y
            mid = (y1 + y2) / 2.0
            # No <title>, data-* or pointer events on these lines: they are
            # merely heading parentage, not tag relations.
            parts.append(
                f'<polyline class="edge" points="{x1:.1f},{y1:.1f} '
                f'{x1:.1f},{mid:.1f} {x2:.1f},{mid:.1f} {x2:.1f},{y2:.1f}"/>'
            )
        for index, item in enumerate(layout.nodes):
            cls = "node root" if item.node.synthetic else "node"
            label = _truncate(item.label)
            full = escape(item.label, quote=True)
            parts.append(
                f'<g class="{cls}" data-index="{index}"><title>{full}</title>'
                f'<rect class="box" x="{item.x:.1f}" y="{item.y:.1f}" '
                f'width="{item.width:.1f}" height="{item.height:.1f}" rx="7"/>'
                f'<text class="label" x="{item.x + item.width / 2:.1f}" '
                f'y="{item.y + item.height / 2:.1f}" '
                f'dominant-baseline="middle">{escape(label)}</text></g>'
            )
        parts.append("</svg>")
        return "".join(parts)

    @staticmethod
    def _page(body: str) -> str:
        return (
            "<!doctype html><html><head><meta charset='utf-8'><style>"
            "html,body{margin:0;padding:0;background:transparent;color:#1d1d1d;"
            "font-family:sans-serif;}"
            "html,body{width:100%;max-width:100%;box-sizing:border-box;overflow-x:hidden;}"
            "body{padding:8px;}"
            "svg.outline-graph{display:block;width:100% !important;height:auto !important;max-width:100%;overflow:visible;}"
            ".edge{fill:none;stroke:#8d8d8d;stroke-width:1.3;pointer-events:none;}"
            ".node{cursor:pointer;}"
            ".node:hover .box{fill:#eef5fc;stroke:#3584e4;}"
            ".box{fill:#f5f5f5;stroke:#8d8d8d;stroke-width:1;}"
            ".node.root .box{fill:#e6f0fb;stroke:#2170c9;stroke-width:1.6;}"
            ".label{font-size:11px;fill:#333;text-anchor:middle;pointer-events:none;}"
            ".node.root .label{font-weight:600;fill:#1b1b1b;}"
            ".empty{padding:12px;color:#666;font-size:12px;}"
            "@media (prefers-color-scheme: dark){"
            "html,body{color:#ddd;}"
            ".edge{stroke:#aaa;}"
            ".node:hover .box{fill:#2b4661;stroke:#6aa9e6;}"
            ".box{fill:#333;stroke:#aaa;}"
            ".node.root .box{fill:#21384e;stroke:#6aa9e6;}"
            ".label{fill:#ddd;}"
            ".node.root .label{fill:#fff;}"
            ".empty{color:#aaa;}"
            "}"
            "</style></head><body>" + body + "</body></html>"
        )


def _truncate(text: str, budget: int = 22) -> str:
    """Trim a label to a rough display width; CJK glyphs count double."""

    out: list[str] = []
    used = 0
    for char in text:
        width = 2 if ord(char) > 127 else 1
        if used + width > budget:
            return "".join(out) + "…"
        out.append(char)
        used += width
    return text
