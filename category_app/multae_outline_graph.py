"""Graph projection of the in-memory Multae outline.

This view is intentionally different from the tag/file relation graph: its
edges only mean "this heading is a child of that heading".  They therefore
carry no relation label, tooltip, or hover target.  Nodes are clickable and
jump to the corresponding heading, just like the tree rows beside them.
"""

from __future__ import annotations

import json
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
_NODE_WIDTH = 104.0
_NODE_HEIGHT = 22.0
_NODE_RADIUS = 6.5
_LABEL_GAP = 6.0
_H_GAP = 14.0
_V_GAP = 40.0
_MARGIN = 10.0


@dataclass(frozen=True)
class GraphNode:
    """One heading placed in the graph: a small ball plus a title label."""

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
    max_nodes: int = MAX_GRAPH_NODES,
) -> OutlineLayout:
    """Lay out the heading tree top-down, one row per depth.

    The document itself is an implicit root and is never drawn; top-level
    headings are the graph's top row.  Children are ordered left-to-right; a
    parent sits above the centre of its children.  Layout is deterministic and
    does not depend on GTK state, which makes it cheap to test.
    """

    if max_nodes < 1:
        raise ValueError("max_nodes must be positive")

    placed: list[GraphNode] = []
    edges: list[OutlineEdge] = []
    cursor = _MARGIN
    slots = 0
    max_depth = -1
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
        item = GraphNode(
            node=node,
            label=node.title or "未命名标题",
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

    for top in outline.root.children:
        visit(top, 0)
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


class _GraphWebView(WebKit.WebView):
    """A WebView that routes its native context menu to the graph owner."""

    def __init__(self) -> None:
        super().__init__()
        self.outline_graph: OutlineGraph | None = None

    def do_context_menu(self, menu, hit_test_result) -> bool:
        graph = self.outline_graph
        if graph is None:
            return False
        return graph._on_webview_context_menu(self, menu, hit_test_result)


class OutlineGraph(Gtk.Box):
    """Heading graph; edges have no labels or hit areas, nodes are clickable."""

    def __init__(
        self,
        *,
        on_jump: Callable[[OutlineNode], None] | None = None,
        on_action: Callable[[OutlineNode, str], None] | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add_css_class("multae-outline-graph")
        self._on_jump = on_jump
        self._on_action = on_action
        self._outline: Outline | None = None
        self._layout: OutlineLayout | None = None
        self._active = False
        self._context_enabled = False
        self._hover_index: int | None = None
        self._hover_point = (0, 0)
        self._current_path: tuple[int, ...] = ()

        self._webview = _GraphWebView()
        self._webview.outline_graph = self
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
        self._hint.set_text("标题层级图；小球节点，点击定位；连线只表示父子关系")
        self.append(self._hint)

    def _install_node_bridge(self) -> None:
        manager = self._webview.get_user_content_manager()
        manager.register_script_message_handler("outlineNode")
        manager.connect("script-message-received::outlineNode", self._on_node_message)
        manager.register_script_message_handler("outlineHover")
        manager.connect(
            "script-message-received::outlineHover",
            self._on_hover_message,
        )
        manager.register_script_message_handler("outlineAction")
        manager.connect(
            "script-message-received::outlineAction",
            self._on_action_message,
        )
        script = WebKit.UserScript.new(
            "document.addEventListener('click', function (event) {"
            " const target = event.target;"
            " if (!target || !target.closest) { return; }"
            " const node = target.closest('.node[data-index]');"
            " if (!node) { return; }"
            " window.webkit.messageHandlers.outlineNode.postMessage("
            " parseInt(node.getAttribute('data-index'), 10));"
            " });"
            "document.addEventListener('mousemove', function (event) {"
            " const target = event.target;"
            " const node = (target && target.closest)"
            " ? target.closest('.node[data-index]') : null;"
            " window.webkit.messageHandlers.outlineHover.postMessage("
            " JSON.stringify({index: node"
            " ? parseInt(node.getAttribute('data-index'), 10) : -1,"
            " x: event.clientX, y: event.clientY}));"
            " });"
            "window.__outlineMenu = function (index, x, y) {"
            " const menu = document.getElementById('outline-menu');"
            " if (!menu) { return; }"
            " menu.dataset.index = String(index);"
            " menu.style.left = Math.max(4, Math.min(x, window.innerWidth - 110)) + 'px';"
            " menu.style.top = Math.max(4, Math.min(y, window.innerHeight - 44)) + 'px';"
            " menu.hidden = false;"
            "};"
            "window.__outlineMenuHide = function () {"
            " const menu = document.getElementById('outline-menu');"
            " if (menu) { menu.hidden = true; }"
            "};"
            "document.addEventListener('click', function (event) {"
            " const menu = document.getElementById('outline-menu');"
            " if (!menu || menu.hidden) { return; }"
            " const target = event.target;"
            " const button = (target && target.closest)"
            " ? target.closest('#outline-menu button') : null;"
            " if (button) {"
            " window.webkit.messageHandlers.outlineAction.postMessage("
            " JSON.stringify({index: parseInt(menu.dataset.index, 10),"
            " action: button.getAttribute('data-action')}));"
            " menu.hidden = true; event.preventDefault(); return;"
            " }"
            " if (!target || !target.closest || !target.closest('#outline-menu')) {"
            " menu.hidden = true;"
            " }"
            "});",
            WebKit.UserContentInjectedFrames.TOP_FRAME,
            WebKit.UserScriptInjectionTime.END,
            None,
            None,
        )
        manager.add_script(script)

    def set_context_enabled(self, enabled: bool) -> None:
        self._context_enabled = enabled

    def _on_webview_context_menu(self, _webview, _menu, _hit_test) -> bool:
        if (
            not self._context_enabled
            or self._layout is None
            or self._hover_index is None
            or self._hover_index < 0
            or self._hover_index >= len(self._layout.nodes)
        ):
            return False
        x, y = self._hover_point
        script = f"window.__outlineMenu({self._hover_index}, {x}, {y});"
        self._webview.evaluate_javascript(script, -1, None, None, None, None, None)
        return True

    def activate_action(self, index: int, action: str) -> bool:
        if action not in {"add", "remove", "delete"}:
            return False
        if self._layout is None or index < 0 or index >= len(self._layout.nodes):
            return False
        if self._on_action is None:
            return False
        self._on_action(self._layout.nodes[index].node, action)
        return True

    def _on_node_message(self, _manager, value) -> None:
        try:
            index = int(value.to_string())
        except (AttributeError, TypeError, ValueError):
            return
        self.activate_node(index)

    def _on_hover_message(self, _manager, value) -> None:
        try:
            payload = json.loads(value.to_string())
            index = int(payload["index"])
            x = int(payload["x"])
            y = int(payload["y"])
        except (AttributeError, KeyError, TypeError, ValueError):
            return
        self._hover_index = index
        self._hover_point = (x, y)

    def _on_action_message(self, _manager, value) -> None:
        try:
            payload = json.loads(value.to_string())
            index = int(payload["index"])
            action = str(payload["action"])
        except (AttributeError, KeyError, TypeError, ValueError):
            return
        self.activate_action(index, action)

    # -- public API ----------------------------------------------------
    def set_outline(self, outline: Outline | None) -> None:
        self._outline = outline
        if outline is None or outline.find_by_path(self._current_path) is None:
            self._current_path = ()
        if self._active:
            self._render()

    def set_active(self, active: bool) -> None:
        self._active = active
        if active:
            self._render()

    def set_current(self, node: OutlineNode | None) -> None:
        path = node.path if node is not None else ()
        if path == self._current_path:
            return
        self._current_path = path
        if self._active:
            self._render()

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
            self._hint.set_text("标题层级图；小球节点，点击定位；连线只表示父子关系")
            return
        layout = build_outline_layout(self._outline)
        self._layout = layout
        if layout.truncated:
            self._hint.set_text(
                f"标题层级图；仅显示前 {MAX_GRAPH_NODES} 个节点。"
                "小球节点，点击定位；连线只表示父子关系"
            )
        else:
            self._hint.set_text("标题层级图；小球节点，点击定位；连线只表示父子关系")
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
            x1 = source.x + _NODE_RADIUS
            y1 = source.y + source.height / 2.0 + _NODE_RADIUS
            x2 = target.x + _NODE_RADIUS
            y2 = target.y + target.height / 2.0 - _NODE_RADIUS
            mid = (y1 + y2) / 2.0
            # No <title>, data-* or pointer events on these lines: they are
            # merely heading parentage, not tag relations.
            parts.append(
                f'<polyline class="edge" points="{x1:.1f},{y1:.1f} '
                f'{x1:.1f},{mid:.1f} {x2:.1f},{mid:.1f} {x2:.1f},{y2:.1f}"/>'
            )
        for index, item in enumerate(layout.nodes):
            cls = "node current" if item.node.path == self._current_path else "node"
            label = _truncate(item.label, 12)
            full = escape(item.label, quote=True)
            cy = item.y + item.height / 2.0
            parts.append(
                f'<g class="{cls}" data-index="{index}"><title>{full}</title>'
                f'<circle class="dot" cx="{item.x + _NODE_RADIUS:.1f}" '
                f'cy="{cy:.1f}" r="{_NODE_RADIUS:.1f}"/>'
                f'<text class="label" x="{item.x + _NODE_RADIUS * 2 + _LABEL_GAP:.1f}" '
                f'y="{cy:.1f}" dominant-baseline="middle">'
                f'{escape(label)}</text></g>'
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
            ".dot{fill:#f5f5f5;stroke:#8d8d8d;stroke-width:1;}"
            ".node:hover .dot{fill:#eef5fc;stroke:#3584e4;}"
            ".node.current .dot{fill:#2170c9;stroke:#14528f;stroke-width:1.4;}"
            ".label{font-size:13px;fill:#333;text-anchor:start;pointer-events:none;}"
            ".node.current .label{fill:#1b1b1b;font-weight:600;}"
            ".empty{padding:12px;color:#666;font-size:12px;}"
            "@media (prefers-color-scheme: dark){"
            "html,body{color:#ddd;}"
            ".edge{stroke:#aaa;}"
            ".dot{fill:#333;stroke:#aaa;}"
            ".node:hover .dot{fill:#2b4661;stroke:#6aa9e6;}"
            ".node.current .dot{fill:#6aa9e6;stroke:#cfe6ff;}"
            ".label{fill:#ddd;}"
            ".node.current .label{fill:#fff;}"
            ".empty{color:#aaa;}"
            "}"
            ".ctxmenu{position:fixed;z-index:9;display:flex;gap:2px;padding:3px;"
            "background:#fff;border:1px solid #bbb;border-radius:6px;"
            "box-shadow:0 2px 8px rgba(0,0,0,.2);}"
            ".ctxmenu[hidden]{display:none;}"
            ".ctxmenu button{width:26px;height:24px;border:0;background:transparent;"
            "font-size:16px;line-height:1;cursor:pointer;color:#222;border-radius:4px;}"
            ".ctxmenu button:hover{background:#e8f0fb;}"
            ".ctxmenu button[data-action='delete']{color:#c01c28;}"
            "@media (prefers-color-scheme: dark){.ctxmenu{background:#333;border-color:#666;}"
            ".ctxmenu button{color:#eee;}.ctxmenu button:hover{background:#3d5a78;}"
            ".ctxmenu button[data-action='delete']{color:#ff7b72;}}"
            "</style></head><body>" + body
            + '<div id="outline-menu" class="ctxmenu" hidden>'
            '<button type="button" data-action="add" title="添加到对比栏">＋</button>'
            '<button type="button" data-action="remove" title="从对比栏移除">−</button>'
            '<button type="button" data-action="delete" title="删除块及其子块…">×</button>'
            "</div></body></html>"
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
