"""Search page: saved search trees, query builder and semantic results.

Search has its own state (saved trees, positions, semantic generations) and
its own background thread.  It is a self-contained page, so it should not
force the window module to import semantic-search machinery.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

from . import actions, db, semantic, service  # noqa: E402


class SearchPageMixin:
    """Build and operate the search page."""

    def _build_search_page(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        page.set_margin_start(8)
        page.set_margin_end(8)
        page.set_margin_top(4)
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.search_entry = Gtk.Entry()
        self.search_entry.set_placeholder_text("搜索…")
        self.search_entry.set_hexpand(True)
        self.search_entry.set_icon_from_icon_name(Gtk.EntryIconPosition.SECONDARY, "system-search-symbolic")
        self.search_entry.set_icon_activatable(Gtk.EntryIconPosition.SECONDARY, True)
        self.search_entry.connect(
            "icon-press",
            lambda *_: self._do_search(),
        )
        self.search_entry.connect("activate", lambda *_: self._do_search())
        row.append(self.search_entry)
        self.search_gear = Gtk.ToggleButton(icon_name="emblem-system-symbolic")
        self.search_gear.add_css_class("flat")
        self.search_gear.set_can_focus(False)
        self.search_gear.connect("toggled", lambda b: self.search_config.set_reveal_child(b.get_active()))
        row.append(self.search_gear)
        self._sem_pending = False
        self.semantic_star = self._semantic_star_toggle()
        self.semantic_star.connect("toggled", self._on_semantic_toggled)
        row.append(self.semantic_star)
        self.semantic_spinner = Gtk.Spinner()
        self.semantic_spinner.set_visible(False)
        self.semantic_spinner.set_tooltip_text("语义搜索进行中")
        row.append(self.semantic_spinner)
        page.append(row)
        self._refresh_semantic_state()

        self.search_config = Gtk.Revealer()
        self.search_config.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_margin_top(4)
        hint = Gtk.Label(label="关系类型", xalign=0)
        box.append(hint)
        sub = Gtk.Label(label="（可多选，结果取或）", xalign=0)
        sub.add_css_class("caption")
        sub.add_css_class("dim-label")
        box.append(sub)
        self.position_buttons: dict[str, Gtk.ToggleButton] = {}
        self._position_active: set[str] = set()

        box.append(
            self._build_position_selector(self.position_buttons, self._position_active)
        )
        self.search_config.set_child(box)
        page.append(self.search_config)

        self.search_nodes: list[dict[str, Any]] = self.config.data.setdefault("search_trees", [])
        ids = [int(n["id"][1:]) for n in self._walk_nodes(self.search_nodes) if str(n.get("id", "")).startswith("n") and n["id"][1:].isdigit()]
        self._node_seq = max(ids, default=0)
        self._assemble_parent_links()
        self.search_expanded: set[str] = set()
        self.current_search_node: dict[str, Any] | None = None
        self._tree_batch_mode = False
        self._tree_batch_selected: set[str] = set()
        self._tree_batch_order: list[str] = []
        self._tree_batch_buttons: dict[str, Gtk.ToggleButton] = {}
        self._result_batch_mode = False
        self._result_batch_selected: set[tuple[str, int]] = set()
        self._result_batch_order: list[tuple[str, int]] = []
        self._result_chip_buttons: dict[tuple[str, int], Gtk.Button] = {}
        self._result_batch_actions: dict[str, Gtk.Button] = {}
        self._batch_drag_kind: str | None = None
        self._batch_drag_host: Gtk.Widget | None = None
        self._batch_drag_start: tuple[float, float] = (0.0, 0.0)
        self._batch_drag_anchor: str | tuple[str, int] | None = None
        self._batch_drag_base: set[Any] = set()
        self._syncing_batch_selection = False
        self.tree_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        tree_head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.tree_title = Gtk.Label(label="搜索树", xalign=0)
        self.tree_title.add_css_class("dim-label")
        self.tree_title.set_hexpand(True)
        tree_head.append(self.tree_title)
        self.tree_bulk_button = Gtk.Button(label="批量删除")
        self.tree_bulk_button.add_css_class("flat")
        self.tree_bulk_button.set_tooltip_text("批量删除搜索树节点；进入后可点击或拖动范围选择")
        self.tree_bulk_button.connect("clicked", lambda _b: self._on_tree_bulk_clicked())
        tree_head.append(self.tree_bulk_button)
        self.tree_select_all = Gtk.Button(label="全选")
        self.tree_select_all.add_css_class("flat")
        self.tree_select_all.set_tooltip_text("全选搜索树节点；再次点击取消全选")
        self.tree_select_all.set_visible(False)
        self.tree_select_all.connect("clicked", lambda _b: self._toggle_tree_batch_all())
        tree_head.append(self.tree_select_all)
        self.tree_batch_exit = Gtk.Button(label="退出")
        self.tree_batch_exit.add_css_class("flat")
        self.tree_batch_exit.set_visible(False)
        self.tree_batch_exit.set_tooltip_text("退出批量删除（Esc）")
        self.tree_batch_exit.connect("clicked", lambda _b: self._exit_tree_batch_mode())
        tree_head.append(self.tree_batch_exit)
        page.append(tree_head)
        tree_scroll = Gtk.ScrolledWindow()
        tree_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        tree_scroll.set_vexpand(True)
        tree_scroll.set_child(self.tree_box)
        page.append(tree_scroll)
        self._tree_batch_drag = self._attach_batch_drag(self.tree_box, "tree")
        self._render_search_tree()
        self._search_root = page
        return page


    # -- 搜索树 -------------------------------------------------------
    def _new_node(self, query: str = "", positions: list[str] | None = None) -> dict[str, Any]:
        self._node_seq = getattr(self, "_node_seq", 0) + 1
        return {"id": f"n{self._node_seq}", "query": query, "positions": positions or [], "children": []}

    def _walk_nodes(self, nodes: list[dict[str, Any]]):
        for node in nodes:
            yield node
            yield from self._walk_nodes(node.get("children", []))

    def _find_parent_list(self, target: dict[str, Any], nodes: list[dict[str, Any]] | None = None) -> list[dict[str, Any]] | None:
        nodes = self.search_nodes if nodes is None else nodes
        if target in nodes:
            return nodes
        for node in nodes:
            found = self._find_parent_list(target, node.get("children", []))
            if found is not None:
                return found
        return None

    def _persistable_nodes(self, nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for node in nodes:
            item = {k: v for k, v in node.items() if not k.startswith("_") and k != "parent_node"}
            item["children"] = self._persistable_nodes(node.get("children", []))
            out.append(item)
        return out

    def _save_search_tree(self) -> None:
        live = self.config.data.get("search_trees", [])
        try:
            self.config.data["search_trees"] = self._persistable_nodes(live)
            self.config.save()
        except Exception as exc:
            self._error(f"搜索树保存失败：{exc}")
        finally:
            self.config.data["search_trees"] = live

    def _render_search_tree(self) -> None:
        child = self.tree_box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.tree_box.remove(child)
            child = nxt

        self._update_tree_batch_controls()
        self._tree_batch_order = []
        self._tree_batch_buttons = {}

        def walk(nodes: list[dict[str, Any]], depth: int) -> None:
            for node in nodes:
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
                row.set_margin_start(depth * 12)
                children = node.get("children") or []
                if self._tree_batch_mode:
                    text = node.get("query") or "（空）"
                    descendants = list(self._walk_nodes(children))
                    if descendants:
                        text += f"（含 {len(descendants)} 个子节点）"
                    toggle = Gtk.ToggleButton(label=text)
                    toggle.add_css_class("flat")
                    toggle.add_css_class("batch-row")
                    toggle.set_hexpand(True)
                    toggle.set_halign(Gtk.Align.FILL)
                    node_id = str(node.get("id", ""))
                    toggle.set_active(node_id in self._tree_batch_selected)
                    toggle.connect(
                        "toggled", lambda b, n=node: self._on_tree_batch_toggled(b, n)
                    )
                    self._tree_batch_order.append(node_id)
                    self._tree_batch_buttons[node_id] = toggle
                    row.append(toggle)
                    self.tree_box.append(row)
                    if children:
                        # In batch mode show every descendant so any node can be
                        # selected, even if its parent was collapsed before.
                        walk(children, depth + 1)
                    continue
                if children:
                    open_now = node["id"] in self.search_expanded
                    arrow = Gtk.Button(icon_name="pan-down-symbolic" if open_now else "pan-end-symbolic")
                    arrow.add_css_class("flat")
                    arrow.set_can_focus(False)
                    def toggle(_b, n=node):
                        if n["id"] in self.search_expanded:
                            self.search_expanded.discard(n["id"])
                        else:
                            self.search_expanded.add(n["id"])
                        self._render_search_tree()
                    arrow.connect("clicked", toggle)
                    row.append(arrow)
                else:
                    spacer = Gtk.Box()
                    spacer.set_size_request(26, -1)
                    row.append(spacer)
                label = Gtk.Button(label=node.get("query") or "（空）")
                label.add_css_class("flat")
                label.set_hexpand(True)
                label.set_halign(Gtk.Align.START)
                label.connect("clicked", lambda _b, n=node: self._load_node(n))
                if node is self.current_search_node:
                    label.add_css_class("accent")
                row.append(label)
                for icon, handler, tip in (
                    ("edit-copy-symbolic", lambda _b, n=node: self._fork_node(n), "fork 一份配置"),
                    ("list-add-symbolic", lambda _b, n=node: self._add_child_node(n), "增加子节点"),
                    ("emblem-system-symbolic", None, "配置"),
                ):
                    btn = Gtk.Button(icon_name=icon)
                    btn.add_css_class("flat")
                    btn.set_can_focus(False)
                    btn.set_tooltip_text(tip)
                    if handler is None:
                        btn.connect("clicked", lambda _b, n=node, a=btn: self._node_settings(n, a))
                    else:
                        btn.connect("clicked", handler)
                    row.append(btn)
                right_click = Gtk.GestureClick()
                right_click.set_button(3)
                right_click.connect("pressed", lambda _g, _n, _x, _y, row=row, node=node: self._search_node_menu(node, row))
                row.add_controller(right_click)
                self.tree_box.append(row)
                if children and node["id"] in self.search_expanded:
                    walk(children, depth + 1)

        walk(self.search_nodes, 0)

    def _selected_tree_nodes(self) -> list[dict[str, Any]]:
        return [
            node
            for node in self._walk_nodes(self.search_nodes)
            if str(node.get("id", "")) in self._tree_batch_selected
        ]

    def _on_tree_bulk_clicked(self) -> None:
        if self._tree_batch_mode:
            self._delete_tree_batch_selection()
        else:
            self._enter_tree_batch_mode()

    def _enter_tree_batch_mode(self) -> None:
        if not self.search_nodes:
            self.status.set_text("搜索树为空")
            return
        self._reset_batch_drag()
        self._tree_batch_mode = True
        self._tree_batch_selected.clear()
        self._render_search_tree()
        self.status.set_text("批量删除：点击或拖动节点选中，再点“删除所选”；Esc 退出")

    def _exit_tree_batch_mode(self, *, message: str | None = "已退出批量删除") -> None:
        if not self._tree_batch_mode:
            return
        self._tree_batch_mode = False
        self._tree_batch_selected.clear()
        self._reset_batch_drag()
        self._render_search_tree()
        if message is not None:
            self.status.set_text(message)

    def _update_tree_batch_controls(self) -> None:
        if not hasattr(self, "tree_bulk_button"):
            return
        if self._tree_batch_mode:
            count = len(self._tree_batch_selected)
            self.tree_bulk_button.set_label(
                "删除所选" if count == 0 else f"删除所选 ({count})"
            )
            self.tree_bulk_button.set_sensitive(count > 0)
            order = list(getattr(self, "_tree_batch_order", []))
            all_selected = bool(order) and all(
                node_id in self._tree_batch_selected for node_id in order
            )
            self.tree_select_all.set_visible(True)
            self.tree_select_all.set_sensitive(bool(order))
            self.tree_select_all.set_label("取消全选" if all_selected else "全选")
            self.tree_batch_exit.set_visible(True)
            self.tree_title.set_text("搜索树（批量删除）")
        else:
            self.tree_select_all.set_visible(False)
            self.tree_bulk_button.set_label("批量删除")
            self.tree_bulk_button.set_sensitive(bool(self.search_nodes))
            self.tree_batch_exit.set_visible(False)
            self.tree_title.set_text("搜索树")

    def _toggle_tree_batch_all(self) -> None:
        if not getattr(self, "_tree_batch_mode", False):
            return
        order = list(self._tree_batch_order)
        if not order:
            return
        if all(node_id in self._tree_batch_selected for node_id in order):
            selected: set[str] = set()
        else:
            selected = set(order)
        self._sync_tree_batch_selection(selected)

    def _on_tree_batch_toggled(self, button: Gtk.ToggleButton, node: dict[str, Any]) -> None:
        if getattr(self, "_syncing_batch_selection", False):
            return
        self._set_tree_batch_selected(node, button.get_active())

    def _set_tree_batch_selected(self, node: dict[str, Any], selected: bool) -> None:
        nid = str(node.get("id", ""))
        if selected:
            self._tree_batch_selected.add(nid)
        else:
            self._tree_batch_selected.discard(nid)
        self._update_tree_batch_controls()
        count = len(self._tree_batch_selected)
        if count:
            self.status.set_text(f"已选择 {count} 个搜索节点；再点“删除所选”")
        else:
            self.status.set_text("未选择节点；点击或拖动条目选择，Esc 退出")

    def _attach_batch_drag(self, host: Gtk.Widget, kind: str) -> Gtk.GestureDrag:
        drag = Gtk.GestureDrag()
        drag.set_button(1)
        drag.connect(
            "drag-begin",
            lambda _g, x, y: self._on_batch_drag_begin(kind, host, x, y),
        )
        drag.connect(
            "drag-update",
            lambda _g, dx, dy: self._on_batch_drag_update(kind, dx, dy),
        )
        drag.connect("drag-end", lambda _g, _dx, _dy: self._on_batch_drag_end(kind))
        host.add_controller(drag)
        return drag

    def _reset_batch_drag(self) -> None:
        self._batch_drag_kind = None
        self._batch_drag_host = None
        self._batch_drag_start = (0.0, 0.0)
        self._batch_drag_anchor = None
        self._batch_drag_base = set()

    def _batch_key_at(
        self,
        kind: str,
        host: Gtk.Widget,
        x: float,
        y: float,
    ) -> str | tuple[str, int] | None:
        mapping = (
            self._tree_batch_buttons
            if kind == "tree"
            else self._result_chip_buttons
        )
        widget = host.pick(float(x), float(y), Gtk.PickFlags.DEFAULT)
        while widget is not None:
            for key, button in mapping.items():
                if widget is button:
                    return key
            if widget is host:
                break
            widget = widget.get_parent()
        return None

    def _on_batch_drag_begin(
        self,
        kind: str,
        host: Gtk.Widget,
        x: float,
        y: float,
    ) -> None:
        if kind == "tree" and not self._tree_batch_mode:
            return
        if kind == "result" and not self._result_batch_mode:
            return
        key = self._batch_key_at(kind, host, x, y)
        if key is None:
            return
        self._batch_drag_kind = kind
        self._batch_drag_host = host
        self._batch_drag_start = (float(x), float(y))
        self._batch_drag_anchor = key
        selected = (
            self._tree_batch_selected
            if kind == "tree"
            else self._result_batch_selected
        )
        self._batch_drag_base = set(selected)
        self._apply_batch_range(kind, key)

    def _on_batch_drag_update(self, kind: str, dx: float, dy: float) -> None:
        if self._batch_drag_kind != kind or self._batch_drag_host is None:
            return
        x = self._batch_drag_start[0] + dx
        y = self._batch_drag_start[1] + dy
        key = self._batch_key_at(kind, self._batch_drag_host, x, y)
        if key is not None:
            self._apply_batch_range(kind, key)

    def _on_batch_drag_end(self, kind: str) -> None:
        if self._batch_drag_kind == kind:
            self._reset_batch_drag()

    def _apply_batch_range(
        self,
        kind: str,
        current: str | tuple[str, int],
    ) -> None:
        order = (
            self._tree_batch_order
            if kind == "tree"
            else self._result_batch_order
        )
        anchor = self._batch_drag_anchor
        if anchor is None:
            return
        try:
            left = order.index(anchor)
            right = order.index(current)
        except ValueError:
            return
        start, end = sorted((left, right))
        selected = set(self._batch_drag_base)
        selected.update(order[start : end + 1])
        if kind == "tree":
            self._sync_tree_batch_selection(selected)
        else:
            self._sync_result_batch_selection(selected)

    def _sync_tree_batch_selection(self, selected: set[str]) -> None:
        self._tree_batch_selected = set(selected)
        self._syncing_batch_selection = True
        try:
            for node_id, button in self._tree_batch_buttons.items():
                active = node_id in self._tree_batch_selected
                if button.get_active() != active:
                    button.set_active(active)
        finally:
            self._syncing_batch_selection = False
        self._update_tree_batch_controls()
        count = len(self._tree_batch_selected)
        if count:
            self.status.set_text(f"已选择 {count} 个搜索节点；再点“删除所选”")
        else:
            self.status.set_text("未选择节点；点击或拖动条目选择，Esc 退出")

    def _sync_result_batch_selection(self, selected: set[tuple[str, int]]) -> None:
        self._result_batch_selected = set(selected)
        self._update_result_batch_controls()
        count = len(self._result_batch_selected)
        if count:
            self.status.set_text(f"已选择 {count} 个结果；再点“删除关系/文件/标签”")
        else:
            self.status.set_text("未选择结果；点击或拖动条目选择，Esc 退出")

    def _delete_tree_batch_selection(self) -> None:
        chosen = self._selected_tree_nodes()
        if not chosen:
            self.status.set_text("未选择要删除的搜索节点")
            return
        removed = {
            id(node)
            for selected in chosen
            for node in (selected, *self._walk_nodes(selected.get("children", [])))
        }
        extra = len(removed) - len(chosen)
        message = f"将删除 {len(chosen)} 个选中节点"
        if extra:
            message += f"及其 {extra} 个子节点"
        message += "。只删除搜索树记录，不影响文件、标签或关系；此操作不能撤销。"
        self._confirm(
            "批量删除搜索节点",
            message,
            lambda: self._do_delete_tree_batch(chosen),
            yes="删除",
        )

    def _do_delete_tree_batch(self, chosen: list[dict[str, Any]]) -> None:
        self._delete_search_nodes(chosen)
        self._tree_batch_selected.clear()
        if not self.search_nodes:
            self._tree_batch_mode = False
        self._render_search_tree()

    def _delete_search_nodes(self, chosen: list[dict[str, Any]]) -> int:
        selected = {id(node) for node in chosen}
        top: list[dict[str, Any]] = []
        for node in chosen:
            parent = node.get("parent_node")
            under_selected = False
            while parent is not None:
                if id(parent) in selected:
                    under_selected = True
                    break
                parent = parent.get("parent_node")
            if not under_selected:
                top.append(node)

        removed: list[dict[str, Any]] = []
        for node in top:
            parent_list = self._find_parent_list(node)
            if parent_list is None:
                continue
            try:
                parent_list.remove(node)
            except ValueError:
                continue
            removed.extend([node, *self._walk_nodes(node.get("children", []))])
        if not removed:
            return 0

        removed_ids = {id(node) for node in removed}
        for node in removed:
            self.search_expanded.discard(str(node.get("id", "")))
        if self.current_search_node is not None and id(self.current_search_node) in removed_ids:
            self.current_search_node = None
            self.status.set_text(f"已删除 {len(removed)} 个搜索节点，当前节点已清空")
        else:
            self.status.set_text(f"已删除 {len(removed)} 个搜索节点")
        self._assemble_parent_links()
        self._save_search_tree()
        self._render_search_tree()
        return len(removed)

    def _load_node(self, node: dict[str, Any]) -> None:
        self.current_search_node = node
        self.search_entry.set_text(node.get("query", ""))
        self._apply_positions(node.get("positions", []))
        self._render_search_tree()
        if node.get("query"):
            self._do_search()

    def _fork_node(self, node: dict[str, Any]) -> None:
        def clone(source: dict[str, Any]) -> dict[str, Any]:
            copy = self._new_node(source.get("query", ""), list(source.get("positions", [])))
            copy["children"] = [clone(c) for c in source.get("children", [])]
            return copy

        parent = self._find_parent_list(node)
        if parent is None:
            return
        parent.insert(parent.index(node) + 1, clone(node))
        self._save_search_tree()
        self._render_search_tree()

    def _add_child_node(self, node: dict[str, Any]) -> None:
        node.setdefault("children", []).append(self._new_node())
        self._save_search_tree()
        self._render_search_tree()

    def _search_node_menu(self, node: dict[str, Any], anchor: Gtk.Widget) -> None:
        pop = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_margin_top(6); box.set_margin_bottom(6)
        box.set_margin_start(8); box.set_margin_end(8)
        children = list(self._walk_nodes(node.get("children", [])))
        label = "删除节点（含子节点）" if children else "删除节点"
        delete = Gtk.Button(label=label)
        delete.add_css_class("flat")
        delete.connect("clicked", lambda _b: (pop.popdown(), self._delete_search_node(node)))
        box.append(delete)
        pop.set_child(box)
        pop.set_parent(anchor)
        pop.connect("closed", lambda p: p.unparent())
        pop.popup()

    def _delete_search_node(self, node: dict[str, Any]) -> None:
        parent = self._find_parent_list(node)
        if parent is None:
            return
        descendants = list(self._walk_nodes(node.get("children", [])))
        current = self.current_search_node
        affects_current = current is node or (current is not None and any(current is item for item in descendants))

        def apply() -> None:
            try:
                parent.remove(node)
            except ValueError:
                return
            for item in [node, *descendants]:
                self.search_expanded.discard(item.get("id", ""))
            if affects_current:
                self.current_search_node = None
                self.status.set_text("搜索节点已删除")
            self._save_search_tree()
            self._render_search_tree()

        if not descendants:
            apply()
            return
        self._confirm(
            "删除搜索节点",
            f"将删除「{node.get('query') or '（空）'}」及其 {len(descendants)} 个子节点。"
            "只删除搜索树里的记录，不影响文件或标签。",
            apply,
            yes="删除",
        )

    def _build_position_selector(
        self,
        buttons: dict[str, Gtk.ToggleButton],
        active: set[str],
        on_change=None,
    ) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)

        def comp_button(
            kind: str, comp: str, label: str, compact: bool = False
        ) -> Gtk.ToggleButton:
            btn = Gtk.ToggleButton(label=label)
            btn.add_css_class("position-btn")
            if compact:
                btn.add_css_class("position-compact")
            btn.set_tooltip_text(f"点击选择位置「{label}」，再次点击取消")
            key = f"{kind}:{comp}"
            def toggled(b, k=key):
                if b.get_active():
                    active.add(k)
                else:
                    active.discard(k)
                if on_change is not None:
                    on_change()
            btn.connect("toggled", toggled)
            buttons[key] = btn
            return btn

        binary = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        binary.set_margin_bottom(2)
        binary.append(comp_button("file_tag", "file", "file"))
        comma = Gtk.Label(label=",")
        binary.append(comma)
        binary.append(comp_button("file_tag", "tag", "tag"))
        box.append(binary)
        for kind, source_label, destination_label in (
            ("file_file_tag", "source file", "destination file"),
            ("tag_tag_tag", "source tag", "destination tag"),
        ):
            line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
            line.set_margin_top(2)
            line.set_halign(Gtk.Align.START)
            line.append(comp_button(kind, "rel", "rel:", compact=True))
            line.append(comp_button(kind, "src", source_label, compact=True))
            arrow = Gtk.Label(label="→")
            arrow.add_css_class("position-sep")
            line.append(arrow)
            line.append(comp_button(kind, "dst", destination_label, compact=True))
            box.append(line)
        quick = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        for label, kinds in (
            ("文件", ("file_tag", "file_file_tag")),
            ("标签", ("file_tag", "tag_tag_tag")),
        ):
            btn = Gtk.Button(label=label)
            btn.add_css_class("flat")
            def activate(_b, ks=kinds):
                for key, button in buttons.items():
                    if key.split(":", 1)[0] in ks:
                        button.set_active(True)
            btn.connect("clicked", activate)
            quick.append(btn)
        box.append(quick)
        return box

    def _node_settings(self, node: dict[str, Any], anchor: Gtk.Widget | None = None) -> None:
        pop = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_margin_top(6); box.set_margin_bottom(6)
        box.set_margin_start(8); box.set_margin_end(8)
        buttons: dict[str, Gtk.ToggleButton] = {}
        active: set[str] = set()
        updating = [True]

        def changed():
            if updating[0]:
                return
            node["positions"] = sorted({key.split(":", 1)[0] for key in active})
            self._save_search_tree()

        box.append(self._build_position_selector(buttons, active, changed))
        for raw in node.get("positions", []):
            value = str(raw)
            for key, button in buttons.items():
                if key == value or key.startswith(value + ":"):
                    if key not in active:
                        active.add(key)
                        button.set_active(True)
        updating[0] = False
        pop.set_child(box)
        if anchor is not None:
            pop.set_parent(anchor)
            pop.connect("closed", lambda p: p.unparent())
            pop.popup()

    def _compute_node(self, node: dict[str, Any]) -> dict[str, Any]:
        q = node.get("query", "").strip()
        positions = set(node.get("positions", []))
        with db.connect() as conn:
            basic = service.basic_search(conn, q) if q else {"files": [], "tags": []}
            related = service.relation_search(conn, q, positions) if q and positions else []
        if node.get("parent_node") is not None:
            parent = self._compute_node(node["parent_node"])
            pf = {f["file_id"] for f in parent["basic"]["files"]}
            pt = {t["tag_id"] for t in parent["basic"]["tags"]}
            pr = {(r["kind"], r["id"]) for r in parent["related"]}
            basic = {
                "files": [f for f in basic["files"] if f["file_id"] in pf],
                "tags": [t for t in basic["tags"] if t["tag_id"] in pt],
            }
            related = [r for r in related if (r["kind"], r["id"]) in pr]
        node["_results"] = {"basic": basic, "related": related}
        return node["_results"]

    def _activate_kinds(self, kinds) -> None:
        for key, btn in self.position_buttons.items():
            if key.split(":", 1)[0] in kinds:
                btn.set_active(True)

    def _apply_positions(self, positions) -> None:
        wanted: set[str] = set()
        for raw in positions:
            value = str(raw)
            if ":" in value:
                if value in self.position_buttons:
                    wanted.add(value)
            else:
                for key in self.position_buttons:
                    if key.startswith(value + ":"):
                        wanted.add(key)
        for key, btn in self.position_buttons.items():
            btn.set_active(key in wanted)
        self._position_active.clear()
        self._position_active.update(wanted)

    def _selected_positions(self) -> list[str]:
        kinds = {key.split(":", 1)[0] for key in self._position_active}
        return sorted(kinds)

    def _do_search(self) -> None:
        q = self.search_entry.get_text().strip()
        if not q:
            self.status.set_text("搜索内容为空")
            return
        if getattr(self, "_result_batch_mode", False):
            self._exit_result_batch_mode(message=None)
        positions = self._selected_positions()
        node = self.current_search_node
        if node is None:
            node = self._new_node()
            self.search_nodes.append(node)
            self.current_search_node = node
        node["query"] = q
        node["positions"] = positions
        self._assemble_parent_links()
        self._save_search_tree()
        try:
            data = self._compute_node(node)
        except Exception as exc:
            self._error(f"搜索失败：{exc}")
            return
        basic = data["basic"]
        related = data["related"]
        self._render_search_tree()
        self._last_search = {"q": q, "positions": positions, "basic": basic, "related": related}
        if self.semantic_star.get_active():
            self._render_search_results(basic, related, positions, [], pending=True)
            self._start_semantic_search(q)
        else:
            self._render_search_results(basic, related, positions, [])

    def _start_semantic_search(self, query: str) -> None:
        self._semantic_seq = getattr(self, "_semantic_seq", 0) + 1
        seq = self._semantic_seq
        self.semantic_spinner.set_visible(True)
        self.semantic_spinner.start()
        self.status.set_text(f"「{query}」：语义搜索中…（首次加载模型可能较慢，界面仍可操作）")
        config = self.config

        def work() -> None:
            hits: list[dict[str, Any]] = []
            error: str | None = None
            try:
                hits = semantic.search(config, query, config.top_k)
            except semantic.SemanticUnavailable as exc:
                error = f"语义搜索不可用：{exc}"
            except Exception as exc:
                error = f"语义搜索失败：{exc}"
            GLib.idle_add(self._semantic_search_done, seq, query, hits, error)

        threading.Thread(target=work, daemon=True).start()

    def _semantic_search_done(
        self,
        seq: int,
        query: str,
        hits: list[dict[str, Any]],
        error: str | None,
    ) -> bool:
        if seq != getattr(self, "_semantic_seq", 0):
            return False
        self.semantic_spinner.stop()
        self.semantic_spinner.set_visible(False)
        last = getattr(self, "_last_search", None)
        if not last or last.get("q") != query or not self.semantic_star.get_active():
            return False
        if not self._search_tab_current():
            return False
        if error:
            # A missing model/capability means the star cannot work at all;
            # a one-off query failure should not disable subsequent retries.
            if "不可用" in error or "模型" in error:
                self._semantic_last_error = error
                self._refresh_semantic_state()
            self.status.set_text(error)
            self._render_search_results(last["basic"], last["related"], last["positions"], [])
            return False
        self._render_search_results(last["basic"], last["related"], last["positions"], hits)
        return False

    def _semantic_star_toggle(self) -> Gtk.ToggleButton:
        button = Gtk.ToggleButton(label="☆")
        button.add_css_class("flat")
        button.add_css_class("semantic-star")
        button.set_can_focus(False)
        button.set_tooltip_text("语义搜索：关")

        def update(active: bool) -> None:
            button.set_label("★" if active else "☆")
            button.set_tooltip_text("语义搜索：开" if active else "语义搜索：关")

        button.connect("toggled", lambda b: update(b.get_active()))
        return button

    def _on_semantic_toggled(self, button: Gtk.ToggleButton) -> None:
        if button.get_active():
            if self.search_entry.get_text().strip():
                self._do_search()
            else:
                self.status.set_text("输入内容后开始搜索（已开启语义搜索）")
            return
        self._semantic_seq = getattr(self, "_semantic_seq", 0) + 1
        self.semantic_spinner.stop()
        self.semantic_spinner.set_visible(False)
        last = getattr(self, "_last_search", None)
        if last and self._search_tab_current():
            self._render_search_results(last["basic"], last["related"], last["positions"], [])

    # -- 搜索结果右键菜单 ---------------------------------------------
    def _show_result_menu(
        self, anchor: Gtk.Widget, kind: str, entity_id: int, name: str
    ) -> None:
        if getattr(self, "_result_batch_mode", False):
            self.status.set_text("批量删除模式中；先退出再打开右键菜单")
            return
        previous = getattr(self, "_search_result_popover", None)
        if previous is not None:
            self._forget_search_result_popover(previous)
        pop = Gtk.Popover()
        pop.add_css_class("app-menu")
        pop.set_parent(anchor)
        self._search_result_popover = pop
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_top(6)
        box.set_margin_bottom(6)
        box.set_margin_start(6)
        box.set_margin_end(6)

        items: list[tuple[str, Callable[[], None]]] = []
        if kind == "file":
            entry = self._search_file_entry(entity_id, name)
            items.append(("复制 ID", lambda: self._copy(str(entity_id))))
            if entry is not None:
                items.append(("复制路径", lambda: self._copy(entry["path"])))
                items.append(("重命名…", lambda: self._rename(entry)))
                items.append(
                    ("删除文件…", lambda: self._delete_search_file(entry))
                )
            items.append(("查看内容页", lambda: self._open_file_new_tab(entity_id)))
            items.append(
                ("添加到虚目录列表…", lambda: self._add_search_file_to_virtual(entity_id, name))
            )
            items.append(
                ("移除标签…", lambda: self._remove_search_file_tag(entity_id, name))
            )
        else:
            items.append(
                ("添加到虚目录列表", lambda: self._add_search_tag_root(entity_id, name))
            )
            items.append(
                ("删除标签…", lambda: self._delete_search_tag(entity_id, name))
            )
            items.append(("查看标签", lambda: self._open_tag_new_tab(entity_id)))

        for label, handler in items:
            btn = Gtk.Button(label=label)
            btn.add_css_class("flat")
            btn.set_halign(Gtk.Align.FILL)
            btn.connect("clicked", lambda _b, h=handler, p=pop: (p.popdown(), h()))
            box.append(btn)
        pop.set_child(box)
        pop.connect("closed", lambda p: self._forget_search_result_popover(p))
        pop.popup()

    def _forget_search_result_popover(self, pop: Gtk.Popover) -> None:
        if getattr(self, "_search_result_popover", None) is pop:
            self._search_result_popover = None
        try:
            if pop.get_visible():
                pop.popdown()
        except Exception:
            pass
        parent = pop.get_parent()
        if parent is not None:
            pop.unparent()

    def _search_file_entry(self, file_id: int, name: str) -> dict[str, Any] | None:
        with db.connect() as conn:
            data = service.file_page(conn, file_id)
        if data is None:
            self.status.set_text(f"文件不存在：{name}")
            return None
        f = data["file"]
        return {
            "file_id": int(file_id),
            "name": f["original_name"] or f["rel_path"],
            "path": str(Path(f["root_key"]) / f["rel_path"]),
            "registered": True,
            "from_search": True,
        }

    def _delete_search_file(self, entry: dict[str, Any]) -> None:
        self._confirm(
            "删除文件",
            f"会同时从数据库与磁盘删除「{entry['name']}」，不能撤销。",
            lambda: self._do_delete_search_file(entry),
            yes="删除",
        )

    def _do_delete_search_file(self, entry: dict[str, Any]) -> None:
        file_id = int(entry["file_id"])
        try:
            with db.connect() as conn, conn.transaction():
                actions.unregister_file(conn, file_id)
            Path(entry["path"]).unlink()
        except OSError as exc:
            self._error(f"删除磁盘文件失败：{exc}")
            return
        except Exception as exc:
            self._error(f"删除失败：{exc}")
            return
        self._forget_vectors(file_ids=[file_id])
        self._invalidate_search_cache()
        self.refresh()
        self.status.set_text(f"已删除文件：{entry['name']}")
        self._do_search()

    def _add_search_file_to_virtual(self, file_id: int, name: str) -> None:
        roots = [int(x) for x in self.config.data.get("virtual_roots", [])]
        if not roots:
            self.status.set_text("还没有虚目录，先在左栏添加虚根目录")
            return
        names: list[str] = []
        with db.connect() as conn:
            for root_id in roots:
                tag = service.get_tag(conn, root_id)
                if tag is not None:
                    names.append(tag["tag_name"])
        if not names:
            self.status.set_text("没有可用的虚目录")
            return
        self._form(
            "添加到虚目录列表",
            [("虚目录 tag 名", names[0])],
            lambda values: self._commit_search_file_to_virtual(
                file_id, values["虚目录 tag 名"]
            ),
        )

    def _commit_search_file_to_virtual(self, file_id: int, raw_name: str) -> None:
        root_name = raw_name.strip()
        with db.connect() as conn:
            tag = actions.find_tag_by_name(conn, root_name)
        roots = [int(x) for x in self.config.data.get("virtual_roots", [])]
        if tag is None or int(tag["tag_id"]) not in roots:
            self.status.set_text(f"不是虚目录：{root_name}")
            return
        tag_id = int(tag["tag_id"])
        try:
            with db.connect() as conn, conn.transaction():
                actions.add_tag_to_file(conn, file_id, tag_id)
        except Exception as exc:
            self._error(f"添加失败：{exc}")
            return
        self.refresh()
        self._schedule_semantic_refresh()
        self.status.set_text(f"已添加到虚目录：{root_name}")

    def _remove_search_file_tag(self, file_id: int, name: str) -> None:
        with db.connect() as conn:
            data = service.file_page(conn, file_id)
        tags = list(data["tags"]) if data is not None else []
        if not tags:
            self.status.set_text(f"文件没有标签：{name}")
            return
        names = [str(tag["tag_name"]) for tag in tags]
        self._form(
            "从文件移除标签",
            [("标签名", names[0])],
            lambda values: self._confirm_remove_search_file_tag(
                file_id, values["标签名"], name
            ),
        )

    def _confirm_remove_search_file_tag(
        self, file_id: int, raw_name: str, file_name: str
    ) -> None:
        tag_name = raw_name.strip()
        self._confirm(
            "从文件移除标签",
            f"只会断开「{file_name}」与标签「{tag_name}」的挂接；"
            "不会删除标签实体，也不会删除文件。",
            lambda: self._commit_remove_search_file_tag(file_id, tag_name),
        )

    def _commit_remove_search_file_tag(self, file_id: int, raw_name: str) -> None:
        tag_name = raw_name.strip()
        with db.connect() as conn:
            tag = actions.find_tag_by_name(conn, tag_name)
        if tag is None:
            self.status.set_text(f"找不到标签：{tag_name}")
            return
        try:
            with db.connect() as conn, conn.transaction():
                actions.remove_tag_from_file(conn, file_id, int(tag["tag_id"]))
        except Exception as exc:
            self._error(f"移除失败：{exc}")
            return
        self.refresh()
        self._schedule_semantic_refresh()
        self.status.set_text(f"已从文件移除标签：{tag_name}")

    def _add_search_tag_root(self, tag_id: int, name: str) -> None:
        roots = [int(x) for x in self.config.data.get("virtual_roots", [])]
        if tag_id in roots:
            self.status.set_text(f"已经是虚目录：{name}")
            return
        try:
            with db.connect() as conn, conn.transaction():
                actions.ensure_relation(conn, tag_id)
        except Exception as exc:
            self._error(f"添加失败：{exc}")
            return
        self.config.add_virtual_root(tag_id)
        try:
            self.config.save()
        except Exception as exc:
            self._error(f"配置保存失败：{exc}")
            return
        self.expanded.add(f"v{tag_id}")
        self.refresh()
        self._schedule_semantic_refresh()
        self.status.set_text(f"已添加到虚目录列表：{name}")

    def _delete_search_tag(self, tag_id: int, name: str) -> None:
        self._confirm(
            "删除标签",
            f"会删除标签「{name}」及其所有挂接与关系边；磁盘文件保留。\n"
            "此操作不能撤销。",
            lambda: self._do_delete_search_tag(tag_id, name),
            yes="删除",
        )

    def _do_delete_search_tag(self, tag_id: int, name: str) -> None:
        try:
            with db.connect() as conn, conn.transaction():
                actions.delete_tag(conn, tag_id)
        except Exception as exc:
            self._error(f"删除失败：{exc}")
            return
        self._forget_vectors(tag_ids=[tag_id])
        if tag_id in [int(x) for x in self.config.data.get("virtual_roots", [])]:
            self.config.remove_virtual_root(tag_id)
            try:
                self.config.save()
            except Exception:
                pass
        self._invalidate_search_cache()
        self.refresh()
        self.status.set_text(f"已删除标签：{name}")
        self._do_search()

    def _merge_file_entries(
        self, files: list[dict[str, Any]], sem_files: list[dict[str, Any]]
    ) -> dict[int, dict[str, Any]]:
        entries: dict[int, dict[str, Any]] = {}
        for f in files:
            fid = int(f["file_id"])
            entry = entries.setdefault(
                fid, {"name": f["original_name"] or f["rel_path"], "badges": []}
            )
            entry["badges"].append("匹配")
        for h in sem_files:
            fid = int(h["id"])
            entry = entries.setdefault(fid, {"name": h.get("text", ""), "badges": []})
            score = h.get("score")
            entry["badges"].append(
                f"语义匹配 {score * 100:.1f}%" if isinstance(score, (int, float)) else "语义匹配"
            )
        return entries

    def _merge_tag_entries(
        self,
        tags_name: list[dict[str, Any]],
        tags_info: list[dict[str, Any]],
        sem_names: list[dict[str, Any]],
        sem_infos: list[dict[str, Any]],
        names: dict[int, str],
    ) -> dict[int, dict[str, Any]]:
        entries: dict[int, dict[str, Any]] = {}

        def add_tag(tid: int, name: str, badge: str) -> None:
            entry = entries.setdefault(int(tid), {"name": name, "badges": []})
            if badge not in entry["badges"]:
                entry["badges"].append(badge)

        for t in tags_name:
            add_tag(t["tag_id"], t["tag_name"], "名称匹配")
        for t in tags_info:
            add_tag(t["tag_id"], t["tag_name"], "备注匹配")
        for h in sem_names:
            tid = int(h["id"])
            score = h.get("score")
            add_tag(
                tid,
                names.get(tid, h.get("text", "")),
                f"名称语义匹配 {score * 100:.1f}%" if isinstance(score, (int, float)) else "名称语义匹配",
            )
        for h in sem_infos:
            tid = int(h["id"])
            score = h.get("score")
            add_tag(
                tid,
                names.get(tid, h.get("text", "")),
                f"备注语义匹配 {score * 100:.1f}%" if isinstance(score, (int, float)) else "备注语义匹配",
            )
        return entries

    def _enter_result_batch_mode(self) -> None:
        if not getattr(self, "_result_chip_buttons", None):
            self.status.set_text("没有可批量删除的结果")
            return
        self._reset_batch_drag()
        self._result_batch_mode = True
        self._result_batch_selected.clear()
        self._update_result_batch_controls()
        self.status.set_text("批量删除：点击或拖动结果条目选择；Esc 退出")

    def _exit_result_batch_mode(self, *, message: str | None = "已退出批量删除") -> None:
        if not getattr(self, "_result_batch_mode", False):
            return
        self._result_batch_mode = False
        self._result_batch_selected.clear()
        self._reset_batch_drag()
        self._update_result_batch_controls()
        if message is not None:
            self.status.set_text(message)

    def _toggle_result_batch_all(self) -> None:
        if not getattr(self, "_result_batch_mode", False):
            return
        order = list(self._result_batch_order)
        if not order:
            return
        if all(key in self._result_batch_selected for key in order):
            selected: set[tuple[str, int]] = set()
        else:
            selected = set(order)
        self._sync_result_batch_selection(selected)

    def _toggle_result_chip(self, button: Gtk.Button, kind: str, entity_id: int) -> None:
        key = (str(kind), int(entity_id))
        if key in self._result_batch_selected:
            self._result_batch_selected.discard(key)
            button.remove_css_class("batch-selected")
        else:
            self._result_batch_selected.add(key)
            button.add_css_class("batch-selected")
        self._update_result_batch_controls()
        count = len(self._result_batch_selected)
        if count:
            self.status.set_text(f"已选择 {count} 个结果；再点“删除关系/文件/标签”")
        else:
            self.status.set_text("未选择结果；点击条目选择，Esc 退出")

    def _update_result_batch_controls(self) -> None:
        if not hasattr(self, "_result_batch_toggle"):
            return
        available = set(getattr(self, "_result_chip_buttons", {}))
        self._result_batch_selected.intersection_update(available)
        for key, button in getattr(self, "_result_chip_buttons", {}).items():
            if key in self._result_batch_selected:
                button.add_css_class("batch-selected")
            else:
                button.remove_css_class("batch-selected")
        mode = bool(getattr(self, "_result_batch_mode", False))
        file_count = sum(1 for kind, _ident in self._result_batch_selected if kind == "file")
        tag_count = sum(1 for kind, _ident in self._result_batch_selected if kind == "tag")
        total = file_count + tag_count
        self._result_batch_toggle.set_visible(not mode)
        select_all = getattr(self, "_result_batch_select_all", None)
        if select_all is not None:
            order = list(getattr(self, "_result_batch_order", []))
            all_selected = bool(order) and all(
                key in self._result_batch_selected for key in order
            )
            select_all.set_visible(mode)
            select_all.set_sensitive(bool(order))
            select_all.set_label("取消全选" if all_selected else "全选")
        if mode and total:
            self._result_batch_label.set_text(f"已选 {total} 项：")
        elif mode:
            self._result_batch_label.set_text("批量删除（未选择）：")
        else:
            self._result_batch_label.set_text("批量删除：")
        for action_mode, button in self._result_batch_actions.items():
            count = total if action_mode == "relations" else (
                file_count if action_mode == "files" else tag_count
            )
            label = {
                "relations": "删除关系",
                "files": "删除文件",
                "tags": "删除标签",
            }[action_mode]
            button.set_label(label if count == 0 else f"{label} ({count})")
            button.set_sensitive(count > 0)
            button.set_visible(mode)
        self._result_batch_exit.set_visible(mode)

    def _delete_result_batch_selection(self, mode: str) -> None:
        if not getattr(self, "_result_batch_mode", False):
            return
        chosen = sorted(self._result_batch_selected)
        if mode == "files":
            chosen = [(kind, ident) for kind, ident in chosen if kind == "file"]
        elif mode == "tags":
            chosen = [(kind, ident) for kind, ident in chosen if kind == "tag"]
        if not chosen:
            self.status.set_text("没有选中可删除的结果")
            return
        file_count = sum(1 for kind, _ident in chosen if kind == "file")
        tag_count = sum(1 for kind, _ident in chosen if kind == "tag")
        if mode == "relations":
            title = "批量删除关系"
            message = (
                f"将清除 {file_count} 个文件、{tag_count} 个标签的全部挂接和关系边，"
                "保留文件与标签实体；此操作不能撤销。"
            )
        elif mode == "files":
            title = "批量删除文件"
            message = f"将从数据库和磁盘删除 {len(chosen)} 个文件；此操作不能撤销。"
        else:
            title = "批量删除标签"
            message = (
                f"将删除 {len(chosen)} 个标签实体及其挂接/关系边，磁盘文件保留；"
                "此操作不能撤销。"
            )
        self._confirm(
            title,
            message,
            lambda: self._do_result_batch_delete(mode, chosen),
            yes="删除",
        )

    def _do_result_batch_delete(self, mode: str, chosen: list[tuple[str, int]]) -> None:
        self._exit_result_batch_mode(message=None)
        self._do_batch_delete(mode, chosen)

    def _do_batch_delete(self, mode: str, chosen: list[tuple[str, int]]) -> None:
        file_ids = [ident for kind, ident in chosen if kind == "file"]
        tag_ids = [ident for kind, ident in chosen if kind == "tag"]
        if mode == "relations":
            try:
                with db.connect() as conn, conn.transaction():
                    for file_id in file_ids:
                        actions.clear_file_relations(conn, file_id)
                    for tag_id in tag_ids:
                        actions.clear_tag_relations(conn, tag_id)
            except Exception as exc:
                self._error(f"批量删除关系失败：{exc}")
                return
            self._forget_vectors(file_ids=file_ids, tag_ids=tag_ids)
            self.status.set_text(
                f"已清除 {len(file_ids)} 个文件、{len(tag_ids)} 个标签的关系"
            )
        elif mode == "files":
            paths: list[tuple[int, Path]] = []
            with db.connect() as conn:
                for file_id in file_ids:
                    data = service.file_page(conn, file_id)
                    if data is not None:
                        f = data["file"]
                        paths.append((file_id, Path(f["root_key"]) / f["rel_path"]))
            try:
                with db.connect() as conn, conn.transaction():
                    for file_id, _path in paths:
                        actions.unregister_file(conn, file_id)
            except Exception as exc:
                self._error(f"批量删除文件失败：{exc}")
                return
            failed = 0
            for file_id, path in paths:
                try:
                    path.unlink()
                except OSError:
                    failed += 1
                self._forget_vectors(file_ids=[file_id])
            self.status.set_text(
                f"已删除 {len(paths) - failed} 个文件"
                + (f"，{failed} 个磁盘文件删除失败" if failed else "")
            )
        else:
            removed_roots = 0
            roots = [int(x) for x in self.config.data.get("virtual_roots", [])]
            try:
                with db.connect() as conn, conn.transaction():
                    for tag_id in tag_ids:
                        actions.delete_tag(conn, tag_id)
                        if tag_id in roots:
                            self.config.remove_virtual_root(tag_id)
                            removed_roots += 1
                if removed_roots:
                    self.config.save()
            except Exception as exc:
                self._error(f"批量删除标签失败：{exc}")
                return
            self._forget_vectors(tag_ids=tag_ids)
            self.status.set_text(
                f"已删除 {len(tag_ids)} 个标签"
                + (f"，并移除 {removed_roots} 个虚目录" if removed_roots else "")
            )
        self._invalidate_search_cache()
        self.refresh()
        self._do_search()

    def _render_search_results(
        self,
        basic: dict[str, Any],
        related: list[dict[str, Any]],
        positions: list[str],
        semantic_hits: list[dict[str, Any]],
        *,
        pending: bool = False,
    ) -> None:
        target = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        target.set_margin_start(12)
        target.set_margin_end(12)
        target.set_margin_top(8)
        target.set_margin_bottom(10)
        self._result_batch_order = []
        self._reset_batch_drag()
        self._result_batch_drag = self._attach_batch_drag(target, "result")
        q = self.search_entry.get_text().strip()
        sem_files = [h for h in semantic_hits if h.get("kind") == "file"]
        sem_names = [h for h in semantic_hits if h.get("kind") == "tag_name"]
        sem_infos = [h for h in semantic_hits if h.get("kind") == "tag_info"]
        tag_ids = {int(h["id"]) for h in [*sem_names, *sem_infos]}
        for t in [*basic.get("tags_name", []), *basic.get("tags_info", [])]:
            tag_ids.add(int(t["tag_id"]))
        for item in related:
            if item.get("kind") == "tag":
                tag_ids.add(int(item["id"]))
        names: dict[int, str] = {}
        infos: dict[int, str] = {}
        if tag_ids:
            with db.connect() as conn:
                rows = db.rows(
                    conn,
                    "select tag_id, tag_name, coalesce(tag_info, '') as tag_info "
                    "from category.tag where tag_id = any(%s)",
                    (list(tag_ids),),
                )
            names = {int(row["tag_id"]): row["tag_name"] for row in rows}
            infos = {int(row["tag_id"]): row["tag_info"] for row in rows}

        file_entries = self._merge_file_entries(basic["files"], sem_files)
        tag_entries = self._merge_tag_entries(
            basic.get("tags_name", []),
            basic.get("tags_info", []),
            sem_names,
            sem_infos,
            names,
        )

        for tid, entry in tag_entries.items():
            entry["info"] = infos.get(tid, "")

        file_batch = [
            (int(fid), entry["name"]) for fid, entry in file_entries.items()
        ]
        tag_batch = [
            (int(tid), entry["name"]) for tid, entry in tag_entries.items()
        ]
        self._batch_items = {"files": file_batch, "tags": tag_batch}
        batch_keys = {
            ("file", int(fid)) for fid, _name in file_batch
        } | {
            ("tag", int(tid)) for tid, _name in tag_batch
        }
        # A re-render replaces every chip; any old selection is no longer valid.
        self._result_batch_mode = False
        self._result_batch_selected.clear()
        self._result_chip_buttons = {}
        self._result_batch_actions = {}
        if file_batch or tag_batch:
            batch_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            batch_bar.set_margin_start(4)
            batch_bar.set_margin_bottom(2)
            self._result_batch_label = Gtk.Label(label="批量删除：", xalign=0)
            self._result_batch_label.add_css_class("dim-label")
            batch_bar.append(self._result_batch_label)
            self._result_batch_toggle = Gtk.Button(label="批量删除")
            self._result_batch_toggle.add_css_class("flat")
            self._result_batch_toggle.set_tooltip_text("进入批量删除模式，点击或拖动结果条目选择")
            self._result_batch_toggle.connect(
                "clicked", lambda _b: self._enter_result_batch_mode()
            )
            batch_bar.append(self._result_batch_toggle)
            self._result_batch_select_all = Gtk.Button(label="全选")
            self._result_batch_select_all.add_css_class("flat")
            self._result_batch_select_all.set_tooltip_text(
                "全选当前搜索结果；再次点击取消全选"
            )
            self._result_batch_select_all.set_visible(False)
            self._result_batch_select_all.connect(
                "clicked", lambda _b: self._toggle_result_batch_all()
            )
            batch_bar.append(self._result_batch_select_all)
            for title, mode, tooltip in (
                ("删除关系", "relations", "清除所选文件/标签的挂接和关系边，保留实体"),
                ("删除文件", "files", "删除所选文件实体和磁盘文件"),
                ("删除标签", "tags", "删除所选标签实体及其挂接/关系边"),
            ):
                button = Gtk.Button(label=title)
                button.add_css_class("flat")
                button.set_tooltip_text(tooltip)
                button.set_visible(False)
                button.connect(
                    "clicked",
                    lambda _b, m=mode: self._delete_result_batch_selection(m),
                )
                batch_bar.append(button)
                self._result_batch_actions[mode] = button
            self._result_batch_exit = Gtk.Button(label="退出")
            self._result_batch_exit.add_css_class("flat")
            self._result_batch_exit.set_tooltip_text("退出批量删除（Esc）")
            self._result_batch_exit.set_visible(False)
            self._result_batch_exit.connect(
                "clicked", lambda _b: self._exit_result_batch_mode()
            )
            batch_bar.append(self._result_batch_exit)
            target.append(batch_bar)

        def tag_tip(tid: int, name: str) -> str:
            info = infos.get(int(tid), "")
            return f"名称：{name}\n备注：{info or '（无备注）'}"

        def chips(entries: list[tuple], container=None) -> None:
            container = target if container is None else container
            if not entries:
                return
            flow = Gtk.FlowBox()
            flow.set_selection_mode(Gtk.SelectionMode.NONE)
            flow.set_max_children_per_line(8)
            flow.set_column_spacing(4)
            flow.set_row_spacing(4)
            flow.set_margin_start(4)
            flow.set_margin_end(4)
            for entry in entries:
                label, handler = entry[0], entry[1]
                tip = entry[2] if len(entry) > 2 else None
                btn = Gtk.Button(label=label)
                btn.add_css_class("chip")
                btn.add_css_class("flat")
                btn.set_halign(Gtk.Align.START)
                if tip:
                    btn.set_tooltip_text(tip)
                btn.connect("clicked", lambda _b, h=handler: h())
                flow.append(btn)
            container.append(flow)

        def entity_chips(entries: list[tuple], container=None) -> None:
            container = target if container is None else container
            if not entries:
                return
            flow = Gtk.FlowBox()
            flow.set_selection_mode(Gtk.SelectionMode.NONE)
            flow.set_max_children_per_line(8)
            flow.set_column_spacing(4)
            flow.set_row_spacing(4)
            flow.set_margin_start(4)
            flow.set_margin_end(4)
            for entry in entries:
                name, badges, handler = entry[0], entry[1], entry[2]
                tip = entry[3] if len(entry) > 3 else None
                btn = Gtk.Button()
                btn.add_css_class("chip")
                btn.add_css_class("flat")
                btn.set_halign(Gtk.Align.START)
                box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                box.append(Gtk.Label(label=name))
                for badge in badges:
                    label = Gtk.Label(label=badge)
                    label.add_css_class("match-badge")
                    box.append(label)
                btn.set_child(box)
                if tip:
                    btn.set_tooltip_text(tip)
                kind = entry[4] if len(entry) > 4 else None
                entity_id = entry[5] if len(entry) > 5 else None

                def activate(
                    _b, h=handler, k=kind, i=entity_id, b=btn
                ):
                    if (
                        getattr(self, "_result_batch_mode", False)
                        and k and i is not None
                    ):
                        self._toggle_result_chip(b, str(k), int(i))
                    else:
                        h()

                btn.connect("clicked", activate)
                if kind and entity_id is not None:
                    key = (str(kind), int(entity_id))
                    self._result_chip_buttons[key] = btn
                    if key in batch_keys:
                        self._result_batch_order.append(key)
                    right = Gtk.GestureClick()
                    right.set_button(3)
                    right.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
                    right.connect(
                        "pressed",
                        lambda _g, _n, _x, _y, b=btn, k=kind, i=entity_id, n=name: (
                            self._show_result_menu(b, k, int(i), n)
                        ),
                    )
                    btn.add_controller(right)
                flow.append(btn)
            container.append(flow)

        def section(key: str, title: str, count: int, builder) -> None:
            expander = Gtk.Expander()
            label = Gtk.Label(label=title, xalign=0)
            label.add_css_class("heading")
            expander.set_label_widget(label)
            body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            builder(body)
            expander.set_child(body)
            state = getattr(self, "_search_section_state", {})
            expander.set_expanded(state.get(key, count > 0))
            expander.connect(
                "notify::expanded",
                lambda e, _p, k=key, st=state: st.__setitem__(k, e.get_expanded()),
            )
            target.append(expander)

        section(
            "files",
            f"文件（{len(file_entries)}）",
            len(file_entries),
            lambda body: entity_chips([
                (
                    entry["name"], entry["badges"],
                    lambda fid=int(fid): self._open_file_new_tab(fid), None,
                    "file", int(fid),
                )
                for fid, entry in file_entries.items()
            ], body),
        )
        section(
            "tags",
            f"标签（{len(tag_entries)}）",
            len(tag_entries),
            lambda body: entity_chips([
                (
                    entry["name"], entry["badges"],
                    lambda tid=int(tid): self._open_tag_new_tab(tid),
                    tag_tip(int(tid), entry["name"]),
                    "tag", int(tid),
                )
                for tid, entry in tag_entries.items()
            ], body),
        )

        order = [("file_tag", "（文件, 标签）"), ("file_file_tag", "（文件, 文件, 标签）"), ("tag_tag_tag", "（标签, 标签, 标签）")]

        def rel_handler(item):
            if item["kind"] == "file":
                return lambda i=int(item["id"]): self._open_file_new_tab(i)
            return lambda i=int(item["id"]): self._open_tag_new_tab(i)

        def rel_entry(item):
            tip = tag_tip(int(item["id"]), item["name"]) if item["kind"] == "tag" else None
            return (f"{item['name']} · {item['detail']}", rel_handler(item), tip)

        if positions:
            groups = [
                (key, label, [item for item in related if item.get("position") == key])
                for key, label in order
            ]
            nonempty = [group for group in groups if group[2]]
            if nonempty:
                for key, label, group in nonempty:
                    section(
                        f"rel:{key}",
                        f"关系 {label}（{len(group)}）",
                        len(group),
                        lambda body, group=group: chips([
                            rel_entry(item) for item in group
                        ], body),
                    )
            else:
                section("rel:none", "关系结果（0）", 0, lambda body: None)
        elif related:
            section(
                "rel:all",
                f"关系结果（{len(related)}）",
                len(related),
                lambda body: chips([
                    rel_entry(item) for item in related
                ], body),
            )

        if file_batch or tag_batch:
            self._update_result_batch_controls()
        elif getattr(self, "_result_batch_mode", False):
            self._result_batch_mode = False
            self._result_batch_selected.clear()

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)
        scroller.set_child(target)
        self._show_search_tab(scroller, f"搜索：{q}" if q else "搜索")
        if pending:
            self.status.set_text(
                f"「{q}」：{len(file_entries)} 个文件 · {len(tag_entries)} 个标签 · "
                f"{len(related)} 条关系结果 · 语义搜索中…"
            )
        else:
            self.status.set_text(
                f"「{q}」：{len(file_entries)} 个文件 · {len(tag_entries)} 个标签 · "
                f"{len(related)} 条关系结果 · {len(semantic_hits)} 条语义命中"
            )

    def _schedule_semantic_refresh(self) -> None:
        if getattr(self, "_sem_pending", False):
            return
        if not semantic.status(self.config)["available"]:
            return
        if time.monotonic() < getattr(self, "_semantic_backoff_until", 0.0):
            return
        self._sem_pending = True
        GLib.timeout_add(800, self._semantic_tick)

    def _forget_vectors(self, file_ids=(), tag_ids=()) -> None:
        if not file_ids and not tag_ids:
            return
        if not semantic.status(self.config)["available"]:
            return
        try:
            semantic.remove_entities(self.config, file_ids=list(file_ids), tag_ids=list(tag_ids))
        except Exception as exc:
            self.status.set_text(f"语义索引清理失败：{exc}")

    def _semantic_prune(self) -> None:
        if not semantic.status(self.config)["available"]:
            return
        try:
            with db.connect() as conn:
                tags = service.list_tags(conn)
                files = service.list_files(conn)
            removed = semantic.prune(self.config, tags, files)
        except Exception:
            return
        if removed:
            self.status.set_text(f"语义索引已清理 {removed} 条失效向量")

    def _semantic_tick(self) -> bool:
        self._sem_pending = False
        self._semantic_backfill()
        return False

    def _semantic_backfill(self, *, force: bool = False) -> None:
        st = semantic.status(self.config)
        if not st["available"]:
            self.status.set_text(f"语义搜索不可用：{st['reason']}")
            return
        if getattr(self, "_backfill_running", False):
            return
        if not force and time.monotonic() < getattr(self, "_semantic_backoff_until", 0.0):
            if not getattr(self, "_semantic_last_error", ""):
                self.status.set_text("语义索引上次失败，稍后再试")
            return
        self._backfill_running = True
        self.status.set_text("正在回填语义索引…")
        threading.Thread(target=self._semantic_backfill_worker, daemon=True).start()

    def _semantic_backfill_worker(self) -> None:
        try:
            with db.connect() as conn:
                tags = service.list_tags(conn)
                files = service.list_files(conn)
            semantic.upsert_tags(self.config, tags)
            semantic.upsert_files(self.config, files)
            semantic.prune(self.config, tags, files)
        except semantic.SemanticUnavailable as exc:
            GLib.idle_add(self._semantic_backfill_done, 0, 0, f"语义搜索不可用：{exc}")
        except Exception as exc:
            GLib.idle_add(self._semantic_backfill_done, 0, 0, f"语义索引回填失败：{exc}")
        else:
            GLib.idle_add(self._semantic_backfill_done, len(tags), len(files), None)

    def _semantic_backfill_done(self, tag_count: int, file_count: int, error: str | None) -> bool:
        self._backfill_running = False
        if error:
            self._semantic_last_error = error
            self._semantic_backoff_until = time.monotonic() + 300
            self.status.set_text(f"{error}（5 分钟内不再自动重试）")
            self._refresh_semantic_state()
            return False
        self._semantic_last_error = ""
        self._semantic_backoff_until = 0.0
        self.config.data.setdefault("semantic", {})["indexed"] = True
        try:
            self.config.save()
        except Exception:
            pass
        self.status.set_text(f"语义索引已回填：{tag_count} 个标签 · {file_count} 个文件")
        app = self.get_application()
        pending = getattr(app, "_pending_search", "")
        if pending:
            app._pending_search = ""
            app.demo_search = pending
            app._run_demo_search()
        return False

    def _refresh_semantic_state(self) -> None:
        st = semantic.status(self.config)
        error = getattr(self, "_semantic_last_error", "")
        # A package can be importable while its local model is missing or
        # unreadable.  Treat the recorded load/backfill error as unavailable
        # too, otherwise the star stays active and every search repeats the
        # same failure.
        available = bool(st["available"]) and not bool(error)
        self.semantic_star.set_sensitive(available)
        if error:
            self.semantic_star.set_tooltip_text(f"语义搜索：{error}")
        else:
            self.semantic_star.set_tooltip_text(
                "语义搜索" if available else f"语义搜索不可用：{st['reason']}"
            )
        if not available and self.semantic_star.get_active():
            self.semantic_star.set_active(False)

    def _assemble_parent_links(self) -> None:
        def walk(nodes: list[dict[str, Any]], parent: dict[str, Any] | None) -> None:
            for node in nodes:
                node["parent_node"] = parent
                walk(node.get("children", []), node)

        walk(self.search_nodes, None)

    # -- 虚目录 -------------------------------------------------------
