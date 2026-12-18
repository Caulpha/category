"""Static world-coordinate relation graph for the right pane.

The graph answers one question: "what is directly around this file or tag?"
It renders every returned node and edge as SVG in an infinite world canvas:
the viewport only changes a camera transform, so edge lengths no longer depend
on how many nodes fit on screen.  Positions come from a deterministic force
layout that is cached and updated incrementally when small changes arrive.
Labels are never truncated: long names wrap onto multiple lines, and the
collision pass places them on a free side of their node.  A label that must
move farther away gets a thin leader line.  Virtual-directory root graphs show
tag counts at low zoom and reveal files when zoomed in; clicking a node opens
its file or tag through the host callback.
"""

from __future__ import annotations

import html
import json
import math
import os
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("WebKit", "6.0")
from gi.repository import Gdk, GLib, Gtk, Pango, WebKit  # noqa: E402

from . import db, service  # noqa: E402
from . import diagnostics, graph_layout, theme  # noqa: E402
from .webview_lifecycle import dispose_webview  # noqa: E402

_NODE_RADIUS = 6.0
_CENTER_RADIUS = 6.0
_NODE_HALF = 7.0
_LABEL_FONT_SIZE = 12.0
_LABEL_LINE_HEIGHT = 16.0
_LABEL_ASCENT = 13.0
_LABEL_GAP = 6.0
_LABEL_WRAP_WIDTH = 120.0
_CHAR_EM = 0.5625
_WIDE_CHAR_EM = 1.025
_ARROW_MARKER_SIZE = 7.0
_EDGE_GAP = 2.0
_DEFAULT_HIGHLIGHT_COLOR = "#8b5cf6"
_NODE_MENU_ITEMS = (
    ("open", "进入内容页"),
    ("out", "高亮出边"),
    ("in", "高亮入边"),
    ("connected", "高亮相连边"),
    ("unhighlight-out", "取消出边高亮"),
    ("unhighlight-in", "取消入边高亮"),
    ("clear", "清除全部高亮"),
)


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


@dataclass(frozen=True)
class _Highlight:
    color: str
    edges: tuple[int, ...]


@dataclass(frozen=True)
class _LabelPlacement:
    """A label position, its wrapped lines, and its SVG-coordinate box."""

    x: float
    y: float
    anchor: str
    box: tuple[float, float, float, float]
    lines: tuple[str, ...] = ()
    line_height: float = _LABEL_LINE_HEIGHT


#: Keep the first WebView alive so later graph tabs can share its web process.
#: Creating a related view is typically 5-7x faster than a cold WebKit process.
_PRIMARY_WEBVIEW: WebKit.WebView | None = None
_RENDER_CACHE: "OrderedDict[tuple[Any, ...], str]" = OrderedDict()
_RENDER_CACHE_LIMIT = 8


def _new_webview() -> WebKit.WebView:
    global _PRIMARY_WEBVIEW
    if _PRIMARY_WEBVIEW is None:
        _PRIMARY_WEBVIEW = WebKit.WebView()
        _PRIMARY_WEBVIEW._category_keep_webview = True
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
        config: Any | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.set_hexpand(True)
        self.set_vexpand(True)
        self._on_activate = on_activate
        self._config = config
        self._theme_mode = theme.resolve_mode(
            getattr(config, "theme", theme.THEME_DEFAULT)
        )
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
        self._highlight_groups: list[_Highlight] = []
        self._highlight_serial = 0
        self._graph_generation = 0
        self._layout_positions: dict[str, tuple[float, float]] = {}
        self._layout_scope: tuple[Any, ...] | None = None
        self._layout_previous: dict[str, tuple[float, float]] | None = None
        self._layout_signature: tuple[Any, ...] | None = None
        self._node_counts: dict[str, int] = {}
        self._is_virtual_root = False
        self._camera: tuple[float, float, float] | None = None
        self._rendered_key: tuple[Any, ...] | None = None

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
    def cleanup_webviews(self) -> None:
        dispose_webview(self._webview)

    def apply_theme(self) -> None:
        """Re-render the graph page after the light/dark palette changed."""
        config = getattr(self, "_config", None)
        mode = theme.resolve_mode(getattr(config, "theme", theme.THEME_DEFAULT))
        if mode == getattr(self, "_theme_mode", None):
            return
        self._theme_mode = mode
        self._rendered_key = None
        self._render()

    def _camera_scope_key(self) -> str:
        return "|".join(
            str(value)
            for value in (
                self._kind,
                self._entity_id,
                self._root_source,
                self._file_mode,
                self._tag_mode,
            )
        )

    def _install_node_bridge(self) -> None:
        manager = self._webview.get_user_content_manager()
        manager.register_script_message_handler("graphNode")
        manager.connect("script-message-received::graphNode", self._on_node_message)
        manager.register_script_message_handler("graphHighlight")
        manager.connect("script-message-received::graphHighlight", self._on_highlight_message)
        manager.register_script_message_handler("graphCamera")
        manager.connect("script-message-received::graphCamera", self._on_camera_message)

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

    def _on_highlight_message(self, _manager: Any, result: Any) -> None:
        try:
            value = result.get_js_value() if hasattr(result, "get_js_value") else result
            payload = json.loads(value.to_string())
        except Exception:
            return
        key = str(payload.get("key") or "")
        action = str(payload.get("action") or "")
        self._highlight_node(key, action)

    def _on_camera_message(self, _manager: Any, result: Any) -> None:
        try:
            value = result.get_js_value() if hasattr(result, "get_js_value") else result
            payload = json.loads(value.to_string())
            if str(payload.get("scope") or "") != self._camera_scope_key():
                return
            scale = float(payload["scale"])
            cx = float(payload["cx"])
            cy = float(payload["cy"])
        except Exception:
            return
        if not all(math.isfinite(value) for value in (scale, cx, cy)):
            return
        self._camera = (max(0.01, min(8.0, scale)), cx, cy)

    def _highlight_node(self, key: str, action: str) -> None:
        if action == "clear":
            self._clear_highlights()
            return
        if action in {"unhighlight-out", "unhighlight-in"}:
            direction = "out" if action == "unhighlight-out" else "in"
            label = "出边" if direction == "out" else "入边"
            indexes = self._edge_indexes(key, direction)
            if not indexes:
                self._hint.set_text(f"该节点没有可取消高亮的{label}")
                return
            if self._remove_highlight_edges(indexes):
                self._hint.set_text(f"已取消该节点的{label}高亮")
            else:
                self._hint.set_text(f"该节点的{label}没有高亮")
            return
        indexes = self._edge_indexes(key, action)
        if not indexes:
            self._hint.set_text("该节点没有可高亮的边")
            return
        highlighted = self._highlighted_edge_indexes()
        indexes = [index for index in indexes if index not in highlighted]
        if not indexes:
            label = {"out": "出边", "in": "入边", "connected": "相连边"}.get(
                action, "边"
            )
            self._hint.set_text(f"该节点的{label}已经全部高亮")
            return
        colors = self._highlight_colors()
        if self._highlight_serial < len(colors):
            color = colors[self._highlight_serial]
            self._add_highlight(indexes, color)
            return
        self._choose_highlight_color(indexes, colors)

    def _highlighted_edge_indexes(self) -> set[int]:
        return {index for group in self._highlight_groups for index in group.edges}

    def _remove_highlight_edges(self, indexes: list[int]) -> bool:
        """Remove edges from every highlight group, preserving the rest."""
        target = set(indexes)
        if not target or not self._highlight_groups:
            return False
        groups: list[_Highlight] = []
        changed = False
        for group in self._highlight_groups:
            kept = tuple(index for index in group.edges if index not in target)
            if len(kept) == len(group.edges):
                groups.append(group)
                continue
            changed = True
            if kept:
                groups.append(_Highlight(color=group.color, edges=kept))
        if not changed:
            return False
        self._highlight_groups = groups
        if not groups:
            self._highlight_serial = 0
        self._apply_highlights()
        return True

    def _edge_indexes(self, key: str, action: str) -> list[int]:
        result: list[int] = []
        for index, edge in enumerate(self._edges):
            if action == "out" and edge.src == key:
                result.append(index)
            elif action == "in" and edge.dst == key:
                result.append(index)
            elif action == "connected" and (edge.src == key or edge.dst == key):
                result.append(index)
        return result

    def _highlight_colors(self) -> list[str]:
        if self._config is None:
            return [_DEFAULT_HIGHLIGHT_COLOR]
        try:
            colors = self._config.graph_highlight_colors
        except Exception:
            colors = []
        return list(colors) if colors else []

    @staticmethod
    def _rgba_color(rgba: Gdk.RGBA) -> str:
        return "#{:02x}{:02x}{:02x}".format(
            round(max(0.0, min(1.0, rgba.red)) * 255),
            round(max(0.0, min(1.0, rgba.green)) * 255),
            round(max(0.0, min(1.0, rgba.blue)) * 255),
        )

    def _color_rgba(self, color: str) -> Gdk.RGBA:
        rgba = Gdk.RGBA()
        if not rgba.parse(color or _DEFAULT_HIGHLIGHT_COLOR):
            rgba.parse(_DEFAULT_HIGHLIGHT_COLOR)
        return rgba

    def _choose_highlight_color(self, indexes: list[int], colors: list[str]) -> None:
        if not hasattr(Gtk, "ColorDialog"):
            self._add_highlight(indexes, _DEFAULT_HIGHLIGHT_COLOR)
            return
        dialog = Gtk.ColorDialog(title="选择高亮颜色", with_alpha=False)
        initial = self._color_rgba(colors[0] if colors else _DEFAULT_HIGHLIGHT_COLOR)
        parent = self.get_root()
        if parent is None:
            self._add_highlight(indexes, _DEFAULT_HIGHLIGHT_COLOR)
            return
        dialog.choose_rgba(
            parent,
            initial,
            None,
            self._on_highlight_color_chosen,
            (self._graph_generation, list(indexes)),
        )

    def _on_highlight_color_chosen(self, dialog: Gtk.ColorDialog, result: Any, payload: Any) -> None:
        try:
            rgba = dialog.choose_rgba_finish(result)
        except GLib.Error:
            return
        except Exception:
            return
        try:
            generation, indexes = payload
        except (TypeError, ValueError):
            return
        if generation != self._graph_generation:
            return
        self._add_highlight(list(indexes), self._rgba_color(rgba))

    def _add_highlight(self, indexes: list[int], color: str) -> None:
        highlighted = self._highlighted_edge_indexes()
        edges = tuple(index for index in indexes if index not in highlighted)
        if not edges:
            return
        self._highlight_groups.append(_Highlight(color=color, edges=edges))
        self._highlight_serial += 1
        self._apply_highlights()

    def _clear_highlights(self) -> None:
        if not self._highlight_groups:
            return
        self._highlight_groups = []
        self._highlight_serial = 0
        self._apply_highlights()

    def _apply_highlights(self) -> None:
        groups = [
            {"color": group.color, "edges": list(group.edges)}
            for group in self._highlight_groups
        ]
        script = (
            "if(window.applyGraphHighlights){window.applyGraphHighlights("
            + json.dumps(groups)
            + ");}"
        )
        try:
            self._webview.evaluate_javascript(script, -1, None, None, None, None, None)
        except Exception as exc:
            diagnostics.report_exception("GraphView._apply_highlights", exc, level="debug")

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
        self._graph_generation += 1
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
        self._highlight_groups = []
        self._highlight_serial = 0
        self._reset_layout_state()
        self._title.set_text("关系图")
        self._mode_grid.set_visible(False)
        self._hint.set_text("")
        self._show_empty(message)

    def _reset_layout_state(self) -> None:
        self._layout_positions = {}
        self._layout_scope = None
        self._layout_previous = None
        self._layout_signature = None
        self._node_counts = {}
        self._is_virtual_root = False
        self._camera = None
        self._rendered_key = None

    def refresh(self) -> None:
        self._load()

    # -- data ----------------------------------------------------------
    def _load(self) -> None:
        if self._kind is None or self._entity_id is None:
            return
        self._graph_generation += 1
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

        scope = (
            self._kind,
            self._entity_id,
            self._root_source,
            self._file_mode,
            self._tag_mode,
        )
        if self._layout_scope is not None and self._layout_scope != scope:
            self._camera = None
            self._rendered_key = None
        previous = None
        if self._layout_scope == scope and self._layout_positions:
            previous = dict(self._layout_positions)

        nodes = [
            _Node(
                key=str(node["key"]),
                label=str(node["label"]),
                kind=str(node.get("kind", "file")),
                center=bool(node.get("center")),
            )
            for node in raw.get("nodes", [])
        ]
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
        ]
        self._nodes = nodes
        self._edges = edges
        self._node_data = {
            str(node.get("key")): dict(node) for node in raw.get("nodes", [])
        }
        self._is_virtual_root = (
            self._kind == "root" and (self._root_source or "virtual") == "virtual"
        )
        if self._is_virtual_root:
            self._nodes, self._edges, self._node_counts = self._virtual_root_layers(
                nodes, edges
            )
        else:
            self._node_counts = {}
        self._center = str(raw["center"]) if raw.get("center") else None
        self._empty = str(raw.get("empty") or "没有可显示的关系")
        self._is_relation = bool(raw.get("is_relation"))
        self._show_edge_info = bool(raw.get("edge_info", True))
        self._highlight_groups = []
        self._highlight_serial = 0
        self._layout_scope = scope
        self._layout_previous = previous
        self._layout_signature = None
        self._title.set_text(str(raw.get("title") or "关系图"))

        if self._kind == "root":
            self._mode_grid.set_visible(False)
            if self._is_virtual_root:
                self._hint.set_text(
                    "滚轮缩放、拖动平移；低缩放显示 tag 计数，放大显示文件；点击节点打开内容页，右键进入内容页"
                )
            else:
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

    @staticmethod
    def _virtual_root_layers(
        nodes: list[_Node], edges: list[_Edge]
    ) -> tuple[list[_Node], list[_Edge], dict[str, int]]:
        """Add a synthetic ungrouped bucket and count files per tag."""
        by_key = {node.key: node for node in nodes}
        adjacency: dict[str, set[str]] = {node.key: set() for node in nodes}
        for edge in edges:
            if edge.src in adjacency and edge.dst in adjacency:
                adjacency[edge.src].add(edge.dst)
                adjacency[edge.dst].add(edge.src)
        counts: dict[str, int] = {}
        tagged_files: set[str] = set()
        for node in nodes:
            if node.kind != "tag":
                continue
            children = {
                neighbor
                for neighbor in adjacency[node.key]
                if by_key.get(neighbor, node).kind == "file"
            }
            tagged_files.update(children)
            if children:
                counts[node.key] = len(children)
        ungrouped = sorted(
            node.key
            for node in nodes
            if node.kind == "file" and node.key not in tagged_files
        )
        if not ungrouped:
            return nodes, edges, counts
        group_key = "g_ungrouped"
        extra_nodes = list(nodes) + [_Node(group_key, "未分组", "group")]
        extra_edges = list(edges) + [
            _Edge(group_key, key, "", "") for key in ungrouped
        ]
        counts[group_key] = len(ungrouped)
        return extra_nodes, extra_edges, counts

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
        self._reset_layout_state()
        body = f'<div class="empty">{html.escape(message)}</div>'
        self._webview.load_html(self._page(body), "about:blank")

    # -- HTML/SVG rendering -------------------------------------------
    def _render_key(self) -> tuple[Any, ...]:
        """Identity of the static graph; highlights are part of the page."""
        return (
            self._kind,
            self._entity_id,
            self._root_source,
            self._file_mode,
            self._tag_mode,
            tuple((node.key, node.label, node.kind, node.center) for node in self._nodes),
            tuple((edge.src, edge.dst, edge.label, edge.info) for edge in self._edges),
            self._show_edge_info,
            tuple((group.color, group.edges) for group in self._highlight_groups),
            getattr(self, "_theme_mode", theme.THEME_LIGHT),
        )

    def _render(self) -> None:
        data_key = self._render_key()
        if self._rendered_key == data_key:
            return
        if not self._nodes or (not self._edges and self._kind != "root"):
            self._rendered_key = None
            body = f'<div class="empty">{html.escape(self._empty)}</div>'
            self._webview.load_html(self._page(body), "about:blank")
            return

        camera = self._camera
        cache_key = data_key + (camera,)
        cached = _RENDER_CACHE.get(cache_key)
        if cached is not None:
            _RENDER_CACHE.move_to_end(cache_key)
            self._webview.load_html(cached, "about:blank")
            self._rendered_key = data_key
            return

        circles = self._layout()
        labels = self._label_layout(circles)
        view_left, view_top, view_width, view_height = self._view_bounds(circles, labels)
        node_kinds = {node.key: node.kind for node in self._nodes}
        parts = [
            '<div id="viewport">',
            '<svg id="scene" xmlns="http://www.w3.org/2000/svg">',
            "<defs><marker id=\"arrow\" viewBox=\"0 0 10 10\" refX=\"10\" refY=\"5\" "
            f"markerWidth=\"{_ARROW_MARKER_SIZE:g}\" markerHeight=\"{_ARROW_MARKER_SIZE:g}\" "
            "markerUnits=\"userSpaceOnUse\" orient=\"auto-start-reverse\">"
            '<path d="M 0 0 L 10 5 L 0 10 z" fill="var(--cat-line-strong)"/></marker></defs>',
            '<g id="world">',
        ]
        pair_count: dict[tuple[str, str], int] = {}
        pair_index: dict[tuple[str, str], int] = {}
        for edge in self._edges:
            pair = tuple(sorted((edge.src, edge.dst)))
            pair_count[pair] = pair_count.get(pair, 0) + 1
        for edge_index, edge in enumerate(self._edges):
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
            file_edge = " file-edge" if "file" in {
                node_kinds.get(edge.src),
                node_kinds.get(edge.dst),
            } else ""
            if self._show_edge_info:
                parts.append(
                    f'<g class="edge{file_edge}" data-index="{edge_index}" '
                    f'data-src="{html.escape(edge.src, quote=True)}" '
                    f'data-dst="{html.escape(edge.dst, quote=True)}" '
                    f'data-label="{label}" data-info="{info}">'
                    f'<line class="edge-hit" x1="{x1:.1f}" y1="{y1:.1f}" '
                    f'x2="{x2:.1f}" y2="{y2:.1f}"/>'
                    f'<line class="edge-line" x1="{x1:.1f}" y1="{y1:.1f}" '
                    f'x2="{x2:.1f}" y2="{y2:.1f}"/>'
                    "</g>"
                )
            else:
                parts.append(
                    f'<g class="edge plain{file_edge}" data-index="{edge_index}" '
                    f'data-src="{html.escape(edge.src, quote=True)}" '
                    f'data-dst="{html.escape(edge.dst, quote=True)}">'
                    f'<line class="edge-line" x1="{x1:.1f}" y1="{y1:.1f}" '
                    f'x2="{x2:.1f}" y2="{y2:.1f}"/>'
                    "</g>"
                )
        for node in self._nodes:
            circle = circles.get(node.key)
            placement = labels.get(node.key)
            if circle is None or placement is None:
                continue
            x, y, radius, square = circle
            cls = "node center" if node.center else f"node {node.kind}"
            lines = placement.lines or (self._label_text(node),)
            count = self._node_counts.get(node.key)
            title = node.label
            if node.kind == "group":
                title = f"{node.label}（{count or 0} 个文件）"
            full = html.escape(title, quote=True)
            if square:
                hit_half = max(15.0, _NODE_HALF + 8.0)
                ball = (
                    f'<rect class="ball" x="{x - _NODE_HALF:.1f}" y="{y - _NODE_HALF:.1f}" '
                    f'width="{2 * _NODE_HALF:.1f}" height="{2 * _NODE_HALF:.1f}" rx="1.5"/>'
                )
                hit = (
                    f'<rect class="hit" x="{x - hit_half:.1f}" y="{y - hit_half:.1f}" '
                    f'width="{2 * hit_half:.1f}" height="{2 * hit_half:.1f}" rx="3"/>'
                )
            else:
                ball = f'<circle class="ball" cx="{x:.1f}" cy="{y:.1f}" r="{radius:.1f}"/>'
                hit = f'<circle class="hit" cx="{x:.1f}" cy="{y:.1f}" r="{max(14.0, radius + 8):.1f}"/>'
            leader = self._label_leader(circle, placement)
            leader_svg = ""
            if leader is not None:
                sx, sy, ex, ey = leader
                leader_svg = (
                    f'<line class="label-leader" x1="{sx:.1f}" y1="{sy:.1f}" '
                    f'x2="{ex:.1f}" y2="{ey:.1f}"/>'
                )
            parts.append(
                f'<g class="{cls}" data-key="{html.escape(node.key, quote=True)}" '
                f'data-kind="{html.escape(node.kind, quote=True)}">'
                f"<title>{full}</title>"
                f"{leader_svg}{hit}{ball}"
                + "".join(
                    f'<text class="label" x="{placement.x:.1f}" '
                    f'y="{placement.y + index * placement.line_height:.1f}" '
                    f'text-anchor="{placement.anchor}" '
                    f'style="text-anchor:{placement.anchor}">{html.escape(line)}</text>'
                    for index, line in enumerate(lines)
                )
                + "</g>"
            )
        if self._is_virtual_root:
            for node in self._nodes:
                count = self._node_counts.get(node.key)
                circle = circles.get(node.key)
                if not count or circle is None:
                    continue
                x, y = circle[0], circle[1]
                text = str(count)
                width = 12.0 + 6.2 * len(text)
                parts.append(
                    f'<g class="count" data-key="{html.escape(node.key, quote=True)}" '
                    f'data-x="{x:.1f}" data-y="{y:.1f}" '
                    f'transform="translate({x:.1f},{y:.1f})">'
                    f'<rect x="5" y="-19" width="{width:.1f}" height="16" rx="8"/>'
                    f'<text x="{5 + width / 2:.1f}" y="-7" '
                    f'text-anchor="middle">{text}</text></g>'
                )
        parts.append("</g></svg></div>")
        parts.append(
            '<div id="tip" class="tip"></div>'
            '<div id="node-menu" class="node-menu">'
            + "".join(
                f'<button type="button" data-action="{action}">{label}</button>'
                for action, label in _NODE_MENU_ITEMS
            )
            + "</div>"
            '<div class="zoom-controls" aria-label="图谱缩放">'
            '<button type="button" data-zoom="fit" title="适应全图">适配</button>'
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
            "function sendHighlight(key,action){"
            "  if(window.webkit&&window.webkit.messageHandlers.graphHighlight){"
            "    window.webkit.messageHandlers.graphHighlight.postMessage(JSON.stringify({key:key,action:action}));"
            "  }"
            "}"
            "function hideNodeMenu(){nodeMenu.style.display='none';nodeMenuKey='';}"
            "function showNodeMenu(x,y,key){"
            "  nodeMenuKey=key;nodeMenu.style.display='block';"
            "  const w=nodeMenu.offsetWidth,h=nodeMenu.offsetHeight;"
            "  nodeMenu.style.left=Math.max(4,Math.min(x,window.innerWidth-w-4))+'px';"
            "  nodeMenu.style.top=Math.max(4,Math.min(y,window.innerHeight-h-4))+'px';"
            "}"
            "nodeMenu.querySelectorAll('button').forEach(function(btn){"
            "  btn.addEventListener('click',function(e){"
            "    e.stopPropagation();const key=nodeMenuKey;const action=btn.dataset.action;"
            "    hideNodeMenu();"
            "    if(action==='open')sendNode(key);else sendHighlight(key,action);"
            "  });"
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
            "  if(g.dataset.kind==='group')return;"
            "  e.preventDefault();e.stopPropagation();"
            "  hideNodeMenu();sendNode(g.dataset.key);"
            "},true);"
            "document.addEventListener('contextmenu',function(e){"
            "  const g=nodeAt(e);"
            "  if(!g)return;"
            "  e.preventDefault();e.stopPropagation();"
            "  if(g.dataset.kind==='group')return;"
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
            "const world=document.getElementById('world');"
            "const zoomValue=document.getElementById('zoom-value');"
            "let scale=1,tx=0,ty=0;"
            "const LOD_THRESHOLD=0.7;"
            f"const graphScope={json.dumps(self._camera_scope_key())};"
            f"const initialCamera={json.dumps(list(self._camera) if self._camera else None)};"
            f"const bounds={{left:{view_left:.2f},top:{view_top:.2f},"
            f"width:{max(view_width, 1.0):.2f},height:{max(view_height, 1.0):.2f}}};"
            "function clampScale(v){return Math.min(8,Math.max(0.01,v));}"
            "let cameraPending=null;"
            "function reportCamera(){"
            "  if(cameraPending)return;"
            "  cameraPending=setTimeout(function(){"
            "    cameraPending=null;"
            "    if(!window.webkit||!window.webkit.messageHandlers||!window.webkit.messageHandlers.graphCamera)return;"
            "    const vw=vp.clientWidth||window.innerWidth||1;"
            "    const vh=vp.clientHeight||window.innerHeight||1;"
            "    window.webkit.messageHandlers.graphCamera.postMessage(JSON.stringify({"
            "      scope:graphScope,scale:scale,"
            "      cx:(vw/2-tx)/scale,cy:(vh/2-ty)/scale"
            "    }));"
            "  },120);"
            "}"
            "function apply(){"
            "  world.setAttribute('transform','translate('+tx+','+ty+') scale('+scale+')');"
            "  zoomValue.textContent=Math.round(scale*100)+'%';"
            "  document.body.classList.toggle('lod',scale<LOD_THRESHOLD);"
            "  document.querySelectorAll('.count').forEach(function(g){"
            "    g.setAttribute('transform','translate('+g.dataset.x+','+g.dataset.y+') scale('+(1/scale)+')');"
            "  });"
            "  reportCamera();"
            "}"
            "function fit(initial){"
            "  const vw=vp.clientWidth||window.innerWidth||1;"
            "  const vh=vp.clientHeight||window.innerHeight||1;"
            "  let next=Math.min(vw/bounds.width,vh/bounds.height)*0.92;"
            "  next=clampScale(next);"
            "  if(initial)next=Math.min(1,next);"
            "  scale=next;"
            "  tx=vw/2-(bounds.left+bounds.width/2)*scale;"
            "  ty=vh/2-(bounds.top+bounds.height/2)*scale;"
            "  apply();"
            "}"
            "function resetView(){"
            "  const vw=vp.clientWidth||window.innerWidth||1;"
            "  const vh=vp.clientHeight||window.innerHeight||1;"
            "  scale=1;"
            "  tx=vw/2-(bounds.left+bounds.width/2);"
            "  ty=vh/2-(bounds.top+bounds.height/2);"
            "  apply();"
            "}"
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
            "scale=1;tx=0;ty=0;"
            "if(initialCamera){"
            "  const vw=vp.clientWidth||window.innerWidth||1;"
            "  const vh=vp.clientHeight||window.innerHeight||1;"
            "  scale=clampScale(initialCamera[0]);"
            "  tx=vw/2-initialCamera[1]*scale;"
            "  ty=vh/2-initialCamera[2]*scale;"
            "  apply();"
            "}else{"
            "  fit(true);"
            "}"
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
            "  resetView();"
            "});"
            "document.querySelectorAll('[data-zoom]').forEach(function(btn){"
            "  btn.addEventListener('click',function(e){"
            "    e.stopPropagation();"
            "    const r=vp.getBoundingClientRect();"
            "    const x=r.left+r.width/2,y=r.top+r.height/2;"
            "    const action=btn.dataset.zoom;"
            "    if(action==='in')zoomAt(x,y,1.6);"
            "    else if(action==='out')zoomAt(x,y,1/1.6);"
            "    else if(action==='fit')fit(false);"
            "    else resetView();"
            "  });"
            "});"
            "function markerFor(color){"
            "  const id='hl-arrow-'+String(color).replace(/[^0-9a-zA-Z]/g,'');"
            "  if(!document.getElementById(id)){"
            "    const defs=document.querySelector('svg defs');"
            "    const m=document.createElementNS('http://www.w3.org/2000/svg','marker');"
            "    m.setAttribute('id',id);m.setAttribute('viewBox','0 0 10 10');"
            "    m.setAttribute('refX','10');m.setAttribute('refY','5');"
            f"    m.setAttribute('markerWidth','{_ARROW_MARKER_SIZE:g}');"
            f"    m.setAttribute('markerHeight','{_ARROW_MARKER_SIZE:g}');"
            "    m.setAttribute('markerUnits','userSpaceOnUse');"
            "    m.setAttribute('orient','auto-start-reverse');"
            "    const path=document.createElementNS('http://www.w3.org/2000/svg','path');"
            "    path.setAttribute('d','M 0 0 L 10 5 L 0 10 z');path.setAttribute('fill',color);"
            "    m.appendChild(path);defs.appendChild(m);"
            "  }"
            "  return 'url(#'+id+')';"
            "}"
            "function applyGraphHighlights(groups){"
            "  groups=groups||[];"
            "  const colors=new Map();const lit=new Set();"
            "  groups.forEach(function(g){"
            "    (g.edges||[]).forEach(function(i){colors.set(Number(i),g.color);});"
            "  });"
            "  document.querySelectorAll('.edge').forEach(function(g){"
            "    const idx=Number(g.dataset.index);const color=colors.get(idx);"
            "    const line=g.querySelector('.edge-line');"
            "    if(color){"
            "      g.classList.add('hl');lit.add(g.dataset.src);lit.add(g.dataset.dst);"
            "      if(line){line.style.stroke=color;line.style.strokeWidth='2.4';"
            "        line.style.markerEnd=markerFor(color);}"
            "    }else{"
            "      g.classList.remove('hl');"
            "      if(line){line.style.removeProperty('stroke');"
            "        line.style.removeProperty('stroke-width');"
            "        line.style.removeProperty('marker-end');}"
            "    }"
            "  });"
            "  document.body.classList.toggle('has-highlight',groups.length>0);"
            "  document.querySelectorAll('.node').forEach(function(g){"
            "    const on=lit.has(g.dataset.key);"
            "    g.classList.toggle('lit',on);"
            "    g.classList.toggle('dim',groups.length>0&&!on);"
            "  });"
            "}"
            "apply();"
            "applyGraphHighlights(" + json.dumps([{"color": h.color, "edges": list(h.edges)} for h in self._highlight_groups]) + ");"
            "</script>"
        )
        page = self._page(
            "".join(parts),
            show_zoom=True,
            body_class="virtual-root" if self._is_virtual_root else "",
        )
        _RENDER_CACHE[cache_key] = page
        _RENDER_CACHE.move_to_end(cache_key)
        while len(_RENDER_CACHE) > _RENDER_CACHE_LIMIT:
            _RENDER_CACHE.popitem(last=False)
        self._webview.load_html(page, "about:blank")
        self._rendered_key = data_key

    def _page(
        self,
        body: str,
        *,
        show_zoom: bool = False,
        body_class: str = "",
    ) -> str:
        mode = getattr(self, "_theme_mode", None) or theme.THEME_LIGHT
        tokens = theme.web_tokens(mode)
        zoom = (
            "#viewport{position:relative;width:100vw;height:100vh;overflow:hidden;cursor:grab;"
            "touch-action:none;user-select:none;}"
            "#viewport.dragging{cursor:grabbing;}"
            "svg{display:block;width:100%;height:100%;text-rendering:geometricPrecision;}"
            ".zoom-controls{position:fixed;right:6px;top:6px;display:flex;align-items:center;"
            "gap:2px;z-index:10;background:rgba(var(--cat-paper-rgb),.92);border-radius:6px;"
            "padding:2px;box-shadow:0 1px 3px var(--cat-shadow);}"
            ".zoom-controls button{border:0;background:transparent;color:var(--cat-ink-soft);"
            "font-size:13px;line-height:1;padding:4px 6px;border-radius:4px;cursor:pointer;}"
            ".zoom-controls button:hover{background:rgba(var(--cat-ink-rgb),.08);}"
            "#zoom-value{font-size:9px;color:var(--cat-muted);min-width:30px;text-align:center;}"
            if show_zoom
            else ""
        )
        return (
            "<!doctype html><html><head><meta charset='utf-8'>"
            f"<style>:root{{color-scheme:{mode};}}</style>"
            f"<style>{tokens}</style>"
            "<style>"
            "html,body{margin:0;padding:0;height:100%;background:transparent;overflow:hidden;"
            "font-family:sans-serif;color:var(--cat-ink);}"
            "svg{display:block;width:100vw;height:100vh;"
            "text-rendering:geometricPrecision;shape-rendering:geometricPrecision;}"
            ".edge-line{stroke:var(--cat-line-strong);stroke-width:1.3;fill:none;"
            "marker-end:url(#arrow);transition:opacity .12s;}"
            ".edge-hit{stroke:transparent;stroke-width:14;fill:none;cursor:pointer;}"
            ".label-leader{stroke:rgba(var(--cat-ink-rgb),.35);stroke-width:.9;"
            "stroke-dasharray:2 3;fill:none;pointer-events:none;}"
            ".edge.hover .edge-line{stroke:var(--cat-accent);stroke-width:2.4;}"
            ".node .ball{fill:var(--cat-surface-muted);stroke:var(--cat-line-strong);stroke-width:1.1;}"
            ".node{cursor:pointer;transition:opacity .12s;}"
            ".node .hit{fill:transparent;stroke:none;}"
            ".node:hover .ball{stroke:var(--cat-accent);stroke-width:2.0;}"
            ".node.tag .ball{fill:var(--cat-accent-soft);stroke:var(--cat-accent);}"
            ".node.center .ball{fill:var(--cat-accent-soft);stroke:var(--cat-accent);stroke-width:1.6;}"
            ".node.center .hit{fill:transparent;stroke:none;}"
            ".node.dim{opacity:.26;}"
            ".node.dim text{fill:var(--cat-muted);}"
            ".edge{transition:opacity .12s;}"
            ".edge.hl{opacity:1;}"
            "body.has-highlight .edge:not(.hl){opacity:.14;}"
            "body.has-highlight .edge:not(.hl) .edge-line{stroke:var(--cat-line);}"
            f".node text{{font-size:{_LABEL_FONT_SIZE:g}px;fill:var(--cat-ink);"
            "font-family:'Noto Sans','Noto Sans CJK SC',sans-serif;font-weight:500;"
            "letter-spacing:0;pointer-events:auto;}"
            f".node.center text{{font-size:{_LABEL_FONT_SIZE:g}px;font-weight:700;"
            "fill:var(--cat-accent-strong);text-rendering:geometricPrecision;}"
            ".node.group .ball{fill:var(--cat-surface);stroke:var(--cat-gold);stroke-width:1.2;"
            "stroke-dasharray:3 2;}"
            ".node.group text{fill:var(--cat-gold);font-weight:600;}"
            ".count{display:none;pointer-events:none;}"
            ".count rect{fill:var(--cat-surface);stroke:var(--cat-accent);stroke-width:1;}"
            ".count text{fill:var(--cat-accent-strong);font-size:10px;font-weight:600;"
            "font-family:'Noto Sans','Noto Sans CJK SC',sans-serif;}"
            "body.virtual-root.lod .count{display:inline;}"
            "body.virtual-root.lod #world .node.file,"
            "body.virtual-root.lod #world .edge.file-edge{display:none;}"
            ".empty{display:flex;align-items:center;justify-content:center;"
            "height:100vh;color:var(--cat-muted);font-size:12px;padding:8px;box-sizing:border-box;"
            "text-align:center;}"
            ".tip{display:none;position:fixed;z-index:9;max-width:220px;"
            "padding:6px 8px;border-radius:6px;background:var(--cat-tip-bg);"
            "color:var(--cat-tip-ink);font-size:11px;line-height:1.35;white-space:pre-line;"
            "pointer-events:none;}"
            ".node-menu{display:none;position:fixed;z-index:11;background:var(--cat-surface);"
            "border:1px solid var(--cat-line-strong);border-radius:6px;padding:3px;"
            "box-shadow:0 3px 10px var(--cat-shadow);}"
            ".node-menu button{display:block;width:100%;border:0;background:transparent;"
            "color:var(--cat-ink);font-size:12px;padding:6px 10px;border-radius:4px;"
            "cursor:pointer;white-space:nowrap;text-align:left;}"
            ".node-menu button:hover{background:rgba(var(--cat-ink-rgb),.08);}"
            ".node-menu button[data-action=clear],"
            ".node-menu button[data-action=unhighlight-out]{"
            "border-top:1px solid rgba(var(--cat-ink-rgb),.12);margin-top:2px;}"
            + zoom
            + "</style></head><body"
            + (f" class='{body_class}'" if body_class else "")
            + ">"
            + body
            + "</body></html>"
        )

    def _layout(self) -> dict[str, tuple[float, float, float, bool]]:
        """Compute a static layout in world coordinates, reusing old positions."""
        nodes = list(getattr(self, "_nodes", ()))
        edges = list(getattr(self, "_edges", ()))
        signature = (
            tuple((node.key, node.label, node.kind, node.center) for node in nodes),
            tuple((edge.src, edge.dst, edge.label, edge.info) for edge in edges),
            getattr(self, "_center", None),
        )
        positions = getattr(self, "_layout_positions", {})
        if getattr(self, "_layout_signature", None) != signature or set(positions) != {
            node.key for node in nodes
        }:
            positions = graph_layout.layout_graph(
                [node.key for node in nodes],
                [(edge.src, edge.dst) for edge in edges],
                span=self._layout_span(),
                center_key=getattr(self, "_center", None),
                previous=getattr(self, "_layout_previous", None),
            )
            self._layout_positions = dict(positions)
            self._layout_signature = signature
            self._layout_previous = None
        return {
            node.key: (
                positions[node.key][0],
                positions[node.key][1],
                _CENTER_RADIUS if node.center else _NODE_RADIUS,
                node.kind in {"tag", "group"},
            )
            for node in nodes
            if node.key in positions
        }

    def _layout_span(self) -> float:
        """Derive the canvas scale from the labels and the number of nodes."""
        widths = sorted(
            max(self._text_width(line) for line in self._label_lines(node))
            for node in self._nodes
        )
        median = widths[len(widths) // 2] if widths else _LABEL_WRAP_WIDTH
        return max(4.8 * median, 3.0 * median * math.sqrt(len(widths)))

    def _label_layout(
        self, circles: dict[str, tuple[float, float, float, bool]]
    ) -> dict[str, _LabelPlacement]:
        """Place every label next to its node without overlapping other labels."""
        if not self._nodes:
            return {}
        xs = [circle[0] for circle in circles.values()]
        ys = [circle[1] for circle in circles.values()]
        cx = (min(xs) + max(xs)) / 2.0 if xs else 0.0
        cy = (min(ys) + max(ys)) / 2.0 if ys else 0.0
        occupied: list[tuple[float, float, float, float]] = []
        for x, y, radius, _square in circles.values():
            occupied.append((x - radius - 2.0, y - radius - 2.0, x + radius + 2.0, y + radius + 2.0))
        ordered = sorted(
            self._nodes,
            key=lambda node: (
                not node.center,
                -self._text_width(self._label_text(node)),
            ),
        )
        placements: dict[str, _LabelPlacement] = {}
        for node in ordered:
            circle = circles.get(node.key)
            if circle is None:
                continue
            lines = self._label_lines(node)
            width = max(self._text_width(line) for line in lines)
            height = max(_LABEL_LINE_HEIGHT, len(lines) * _LABEL_LINE_HEIGHT)
            candidates = self._label_candidates(circle, width, height, cx, cy)
            chosen = next(
                (
                    candidate
                    for candidate in candidates
                    if not any(self._boxes_overlap(candidate.box, box) for box in occupied)
                ),
                None,
            )
            if chosen is None:
                chosen = min(
                    candidates,
                    key=lambda candidate: sum(
                        self._overlap_area(candidate.box, box) for box in occupied
                    ),
                )
            chosen = _LabelPlacement(
                chosen.x,
                chosen.y,
                chosen.anchor,
                chosen.box,
                tuple(lines),
                _LABEL_LINE_HEIGHT,
            )
            placements[node.key] = chosen
            occupied.append(chosen.box)
        return placements

    @staticmethod
    def _label_candidates(
        circle: tuple[float, float, float, bool],
        width: float,
        height: float,
        center_x: float,
        center_y: float,
    ) -> list[_LabelPlacement]:
        x, y, radius, _square = circle
        dx, dy = x - center_x, y - center_y
        if abs(dy) >= abs(dx) * 0.6:
            sides = ["above", "left", "right", "below"] if dy <= 0 else ["below", "left", "right", "above"]
        else:
            sides = ["right", "above", "below", "left"] if dx >= 0 else ["left", "above", "below", "right"]
        candidates: list[_LabelPlacement] = []
        for lane in range(12):
            for side in sides:
                if side in {"above", "below"}:
                    if lane >= 12:
                        continue
                    edge = y - radius - _LABEL_GAP - lane * (height + 6.0)
                    top = edge - height if side == "above" else edge
                    baseline = top + _LABEL_ASCENT
                    candidates.append(
                        GraphView._make_label_placement(
                            x, baseline, "middle", width, height
                        )
                    )
                else:
                    if lane >= 8:
                        continue
                    label_x = x + radius + _LABEL_GAP if side == "right" else x - radius - _LABEL_GAP
                    baseline = y - height / 2.0 + _LABEL_ASCENT + lane * (height + 6.0)
                    candidates.append(
                        GraphView._make_label_placement(
                            label_x,
                            baseline,
                            "start" if side == "right" else "end",
                            width,
                            height,
                        )
                    )
        return candidates

    @staticmethod
    def _make_label_placement(
        x: float,
        baseline: float,
        anchor: str,
        width: float,
        height: float = _LABEL_LINE_HEIGHT,
        lines: tuple[str, ...] = (),
    ) -> _LabelPlacement:
        if anchor == "middle":
            left, right = x - width / 2.0, x + width / 2.0
        elif anchor == "start":
            left, right = x, x + width
        else:
            left, right = x - width, x
        top = baseline - _LABEL_ASCENT
        return _LabelPlacement(
            x,
            baseline,
            anchor,
            (left, top, right, top + height),
            lines,
            _LABEL_LINE_HEIGHT,
        )

    @staticmethod
    def _label_leader(
        circle: tuple[float, float, float, bool],
        placement: _LabelPlacement,
    ) -> tuple[float, float, float, float] | None:
        """Return a thin leader from the node to a label that drifted away."""
        x, y, radius, _square = circle
        left, top, right, bottom = placement.box
        label_x = (left + right) / 2.0
        label_y = (top + bottom) / 2.0
        nearest_x = min(max(x, left), right)
        nearest_y = min(max(y, top), bottom)
        distance = math.hypot(nearest_x - x, nearest_y - y)
        if distance <= _LABEL_GAP * 2.5:
            return None
        dx, dy = label_x - x, label_y - y
        length = math.hypot(dx, dy) or 1.0
        start = (radius + 3.0) / length
        start_x, start_y = x + dx * start, y + dy * start
        if placement.anchor == "middle":
            end_x = label_x
            end_y = bottom + 2.0 if label_y < y else top - 2.0
        else:
            end_x = right + 2.0 if label_x < x else left - 2.0
            end_y = label_y
        return start_x, start_y, end_x, end_y

    @staticmethod
    def _boxes_overlap(
        first: tuple[float, float, float, float],
        second: tuple[float, float, float, float],
    ) -> bool:
        padding = 3.0
        return not (
            first[2] + padding <= second[0]
            or second[2] + padding <= first[0]
            or first[3] + padding <= second[1]
            or second[3] + padding <= first[1]
        )

    @staticmethod
    def _overlap_area(
        first: tuple[float, float, float, float],
        second: tuple[float, float, float, float],
    ) -> float:
        width = max(0.0, min(first[2], second[2]) - max(first[0], second[0]))
        height = max(0.0, min(first[3], second[3]) - max(first[1], second[1]))
        return width * height

    def _view_bounds(
        self,
        circles: dict[str, tuple[float, float, float, bool]],
        labels: dict[str, _LabelPlacement],
    ) -> tuple[float, float, float, float]:
        if not circles and not labels:
            return 0.0, 0.0, 0.0, 0.0
        left = top = float("inf")
        right = bottom = float("-inf")
        for x, y, radius, _square in circles.values():
            left = min(left, x - radius - 8.0)
            top = min(top, y - radius - 8.0)
            right = max(right, x + radius + 8.0)
            bottom = max(bottom, y + radius + 8.0)
        for placement in labels.values():
            label_left, label_top, label_right, label_bottom = placement.box
            left = min(left, label_left - 8.0)
            top = min(top, label_top - 8.0)
            right = max(right, label_right + 8.0)
            bottom = max(bottom, label_bottom + 8.0)
        return left, top, right - left, bottom - top

    @staticmethod
    def _display_label(node: "_Node") -> str:
        if node.kind != "file":
            return node.label
        return os.path.splitext(node.label)[0] or node.label

    @classmethod
    def _label_text(cls, node: "_Node") -> str:
        return cls._display_label(node)

    @classmethod
    def _label_lines(cls, node: "_Node") -> tuple[str, ...]:
        """Wrap the full display name; never truncate it."""
        label = cls._display_label(node)
        if cls._text_width(label) <= _LABEL_WRAP_WIDTH:
            return (label,)
        lines: list[str] = []
        current = ""
        for char in label:
            if current and cls._text_width(current + char) > _LABEL_WRAP_WIDTH:
                break_at = max(
                    current.rfind("_"), current.rfind("-"), current.rfind(" ")
                )
                if break_at >= 0 and break_at + 1 < len(current):
                    lines.append(current[: break_at + 1])
                    current = current[break_at + 1 :] + char
                else:
                    lines.append(current)
                    current = char
            else:
                current += char
        if current:
            lines.append(current)
        return tuple(lines)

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
        circles: dict[str, tuple[float, float, float, bool]],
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
        circle: tuple[float, float, float, bool], tx: float, ty: float
    ) -> tuple[float, float]:
        cx, cy, radius, square = circle
        dx, dy = tx - cx, ty - cy
        length = math.hypot(dx, dy)
        if length < 0.001:
            return cx, cy
        if square:
            half = _NODE_HALF + _EDGE_GAP
            scales = [half / abs(dx)] if abs(dx) > 0.001 else []
            if abs(dy) > 0.001:
                scales.append(half / abs(dy))
            if scales:
                scale = min(scales)
                return cx + dx * scale, cy + dy * scale
        return (
            cx + dx / length * (radius + _EDGE_GAP),
            cy + dy / length * (radius + _EDGE_GAP),
        )
