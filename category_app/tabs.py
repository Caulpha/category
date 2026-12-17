"""Tab lifecycle for the main window.

The tab strip, history navigation, page construction dispatch and per-page
refresh rules live here.  Keeping them out of ``app.py`` makes the difference
between "a page" and "the window around a page" explicit.
"""

from __future__ import annotations

from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

from . import db, service  # noqa: E402
from .page_side import PageSide  # noqa: E402
from .plugin_api import PageDocument  # noqa: E402
from .workspace import MAX_TABS  # noqa: E402
from .webview_lifecycle import cleanup_widget_tree  # noqa: E402


class TabsMixin:
    """Create, replace, close and refresh tabs."""

    def _new_tab(
        self,
        title: str,
        key: str,
        page: Gtk.Widget,
        spec: dict[str, Any] | None = None,
        side: PageSide | Callable[[], Gtk.Widget] | None = None,
        *,
        on_refresh: Callable[[], object] | None = None,
        on_close: Callable[[], bool] | None = None,
        plugin_page: str | None = None,
    ) -> None:
        if not self.workspace.can_open_tab():
            self.status.set_text(f"标签页已达上限（{MAX_TABS}），请先关闭一个")
            return
        name = self._unique_name()
        self.stack.add_named(page, name)
        self.workspace.add_tab(
            {
                "title": title,
                "key": key,
                "page": page,
                "name": name,
                "history": [spec] if spec else [],
                "hindex": 0 if spec else -1,
                "side": side,
                "on_refresh": on_refresh,
                "on_close": on_close,
                "plugin_page": plugin_page,
            }
        )
        self.stack.set_visible_child_name(name)
        self._refresh_tabbar()

    def _replace_current(
        self,
        title: str,
        key: str,
        page: Gtk.Widget,
        spec: dict[str, Any] | None = None,
        record: bool = True,
        side: PageSide | Callable[[], Gtk.Widget] | None = None,
        *,
        on_refresh: Callable[[], object] | None = None,
        on_close: Callable[[], bool] | None = None,
        plugin_page: str | None = None,
    ) -> None:
        if self.workspace.current() is None:
            self._new_tab(
                title,
                key,
                page,
                spec=spec,
                side=side,
                on_refresh=on_refresh,
                on_close=on_close,
                plugin_page=plugin_page,
            )
            return
        tab = self.workspace.current()
        if tab is None:
            return
        # A tab can be reused for the file/tag metadata page after it held a
        # Carpe or Multae editor.  Drop the old page bookkeeping; otherwise
        # _open_editor()/_open_multae() find this tab by its stale path,
        # "switch" to the tab it is already showing, and appear to do nothing.
        for stale in ("editor", "editor_path", "multae", "multae_path"):
            tab.pop(stale, None)
        old = tab["page"]
        if old is not page:
            cleanup_widget_tree(old)
        name = self._unique_name()
        self.stack.add_named(page, name)
        if old.get_parent() is self.stack:
            self.stack.remove(old)
        self.stack.set_visible_child_name(name)
        tab.update(
            {
                "title": title,
                "key": key,
                "page": page,
                "name": name,
                "side": side,
                "on_refresh": on_refresh,
                "on_close": on_close,
                "plugin_page": plugin_page,
            }
        )
        if key != "search":
            tab.pop("search", None)
        if record and spec is not None:
            self.workspace.push_history(tab, spec)
        self._refresh_tabbar()

    def _refresh_tabbar(self) -> None:
        tab = self.workspace.current()
        self.btn_back.set_sensitive(bool(tab and tab["hindex"] > 0))
        self.btn_forward.set_sensitive(bool(tab and tab["hindex"] + 1 < len(tab["history"])))
        self.btn_refresh.set_sensitive(tab is not None)
        child = self.tabbar.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.tabbar.remove(child)
            child = nxt
        for index, tab in enumerate(self.workspace.tabs):
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
            box.add_css_class("tab-chip")
            if index == self.workspace.current_tab:
                box.add_css_class("tab-chip-active")
            btn = Gtk.Button(label=tab["title"])
            btn.add_css_class("flat")
            if btn.get_child() is not None:
                btn.get_child().set_ellipsize(3)
                btn.get_child().set_max_width_chars(14)
            btn.connect("clicked", lambda _b, i=index: self._switch_tab(i))
            box.append(btn)
            close = Gtk.Button(icon_name="window-close-symbolic")
            close.add_css_class("flat")
            close.add_css_class("tab-close")
            close.set_tooltip_text("关闭")
            close.connect("clicked", lambda _b, i=index: self._close_tab(i))
            box.append(close)
            self.tabbar.append(box)
        if getattr(self, "right_mode", "graph") == "detail" and hasattr(self, "right_detail"):
            self._refresh_right_detail()
        elif hasattr(self, "graph_view"):
            self._refresh_graph()

    def _switch_tab(self, index: int) -> None:
        if not self.workspace.select_tab(index):
            return
        tab = self.workspace.current()
        if tab is not None:
            self.stack.set_visible_child_name(tab["name"])
        self._refresh_tabbar()

    def _close_tab(self, index: int) -> None:
        tab = self.workspace.tab_at(index)
        if tab is None:
            return
        on_close = tab.get("on_close")
        if callable(on_close):
            try:
                keep_open = on_close() is False
            except Exception as exc:
                self._error(f"关闭页面前清理失败：{exc}")
                return
            if keep_open:
                return
        editor_page = tab.get("editor") or tab.get("multae")
        page = editor_page
        if page is None:
            candidate = tab.get("page")
            if isinstance(candidate, PageDocument):
                page = candidate
        if page is not None and getattr(page, "dirty", False):
            name = getattr(page, "path", "文件")
            if tab.get("multae") is not None:
                message = f"{name} 还有未保存的正文或资源池修改。关闭会丢弃这些修改。"
            elif editor_page is not None:
                message = f"{name} 还有未保存的修改。关闭会丢弃这些修改（草稿仍可恢复）。"
            else:
                message = f"{name} 还有未保存的修改。关闭会丢弃这些修改。"
            self._confirm(
                "未保存的修改",
                message,
                lambda: self._close_tab_now(index),
                yes="放弃并关闭",
            )
            return
        self._close_tab_now(index)

    def _close_tab_now(self, index: int) -> None:
        tab = self.workspace.remove_tab(index)
        if tab is None:
            return
        page = tab["page"]
        cleanup_widget_tree(page)
        if page.get_parent() is self.stack:
            self.stack.remove(page)
        current = self.workspace.current()
        if current is None:
            self.stack.set_visible_child_name("blank")
        else:
            self.stack.set_visible_child_name(current["name"])
        self._refresh_tabbar()

    # -- 页面 ---------------------------------------------------------
    def _reuse_side(
        self,
        side: PageSide | Callable[[], Gtk.Widget] | None,
    ) -> PageSide | Callable[[], Gtk.Widget] | None:
        """Keep the current detail widget when refreshing the same entity."""
        if not isinstance(side, PageSide) or side.update is None:
            return side
        tab = self.workspace.current()
        if tab is None:
            return side
        old = tab.get("side")
        if (
            isinstance(old, PageSide)
            and old is not side
            and old.key == side.key
            and old.update is not None
        ):
            return old
        return side

    def _reload_file_view(self, file_id: int) -> None:
        title, page, side = self._spec_page({"kind": "file", "id": file_id})
        side = self._reuse_side(side)
        self._replace_current(
            title,
            f"file:{file_id}",
            page,
            record=False,
            side=side,
            on_refresh=self._refresh_spec_tab,
        )
        self._refresh_right_detail()

    def _reload_tag_view(self, tag_id: int) -> None:
        title, page, side = self._spec_page({"kind": "tag", "id": tag_id})
        side = self._reuse_side(side)
        self._replace_current(
            title,
            f"tag:{tag_id}",
            page,
            record=False,
            side=side,
            on_refresh=self._refresh_spec_tab,
        )
        self._refresh_right_detail()

    def _spec_page(self, spec: dict[str, Any]) -> tuple[str, Gtk.Widget, PageSide | Callable[[], Gtk.Widget] | None]:
        kind = spec.get("kind")
        if kind == "file":
            file_id = int(spec["id"])
            with db.connect() as conn:
                data = service.file_page(conn, file_id)
            title = (data["file"]["original_name"] if data else None) or f"文件 {file_id}"
            built = self._file_page(file_id)
            page, side = built if isinstance(built, tuple) else (built, None)
            return title, page, side
        if kind == "tag":
            tag_id = int(spec["id"])
            with db.connect() as conn:
                tag = service.get_tag(conn, tag_id)
            title = tag["tag_name"] if tag else f"标签 {tag_id}"
            built = self._tag_page(tag_id)
            page, side = built if isinstance(built, tuple) else (built, None)
            return title, page, side
        if kind == "root":
            from .graph_view import GraphView

            page = GraphView(on_activate=self._activate_graph_node, config=self.config)
            return "关系图", page, None
        if kind in {"editor", "multae"}:
            from pathlib import Path

            target = Path(str(spec["path"]))
            if kind == "editor":
                from .editor import CarpeEditor

                page = CarpeEditor(self, target)
                return page.tab_title(), page, None
            from .multae_view import MultaeView

            page = MultaeView(
                self,
                target,
                plugin_actions=self._plugin_manager.multae_actions.all(),
            )
            return page.tab_title(), page, self._multae_detail_side(page)
        title = str(spec.get("title") or spec.get("path") or "文件")
        return title, self._plain_page(
            title,
            ["未登记", f"路径：{spec.get('path', '')}", "这个文件还没有进入数据库。"],
        ), None

    def _spec_refresh(self, spec: dict[str, Any], page: Gtk.Widget):
        """Refresh callback appropriate for a reconstructed history page."""
        if spec.get("kind") in {"editor", "multae"}:
            return None
        if spec.get("kind") == "root":
            return getattr(page, "refresh", None)
        return self._refresh_spec_tab

    def _finish_spec_page(self, spec: dict[str, Any], page: Gtk.Widget) -> None:
        """Attach page bookkeeping and load root contexts once mapped."""
        kind = spec.get("kind")
        if kind not in {"root", "editor", "multae"}:
            return
        tab = self.workspace.current()
        if tab is None or tab.get("page") is not page:
            return
        if kind == "root":
            tag_id = int(spec["id"])
            source = str(spec.get("source") or "virtual")
            page.set_root_context(tag_id, source)
            tab["title"] = page.tab_title()
            tab["graph_spec"] = {"kind": "root", "id": tag_id, "source": source}
            self._refresh_tabbar()
            return
        target = str(spec["path"])
        if kind == "editor":
            tab["editor_path"] = target
            tab["editor"] = page
            page.on_title_changed = lambda title, p=target: self._set_editor_tab_title(p, title)
            self._set_editor_tab_title(target, page.tab_title())
            self._set_current_graph_spec(self._graph_spec_for_path(target))
            return
        tab["multae_path"] = target
        tab["multae"] = page
        page.on_title_changed = lambda title, p=page: self._set_multae_tab_title(p, title)
        page.on_path_changed = lambda path, p=page: self._set_multae_tab_path(p, path)
        self._set_multae_tab_title(page, page.tab_title())
        side = self._multae_detail_side(page)
        if side is not None:
            tab["side"] = side
        tab["graph_spec"] = self._multae_graph_spec(page)
        self._refresh_graph()

    def _navigate_to(self, spec: dict[str, Any], new_tab: bool) -> None:
        if spec.get("kind") in {"file", "unregistered"}:
            self._remember_recent_spec(spec)
        title, page, side = self._spec_page(spec)
        key = f"{spec.get('kind')}:{spec.get('id', spec.get('path', ''))}"
        if new_tab or self.workspace.current() is None:
            before = self.workspace.tab_count()
            self._new_tab(
                title,
                key,
                page,
                spec=spec,
                side=side,
                on_refresh=self._spec_refresh(spec, page),
            )
            if self.workspace.tab_count() == before:
                return
        else:
            side = self._reuse_side(side)
            self._replace_current(
                title,
                key,
                page,
                spec=spec,
                side=side,
                on_refresh=self._spec_refresh(spec, page),
            )
        self._finish_spec_page(spec, page)

    def _refresh_spec_tab(self) -> None:
        tab = self.workspace.current()
        if tab is None:
            return
        history = tab.get("history") or []
        index = tab.get("hindex", -1)
        if not (0 <= index < len(history)) or not history[index]:
            self.status.set_text("当前标签页没有可刷新的内容")
            return
        spec = history[index]
        title, page, side = self._spec_page(spec)
        side = self._reuse_side(side)
        key = f"{spec.get('kind')}:{spec.get('id', spec.get('path', ''))}"
        self._replace_current(
            title,
            key,
            page,
            record=False,
            side=side,
            on_refresh=self._spec_refresh(spec, page),
        )
        self._finish_spec_page(spec, page)
        self.status.set_text("已刷新当前标签页")

    def _refresh_current_tab(self) -> None:
        tab = self.workspace.current()
        if tab is None:
            return
        on_refresh = tab.get("on_refresh")
        if callable(on_refresh):
            try:
                on_refresh()
            except Exception as exc:
                self._error(f"刷新当前标签页失败：{exc}")
            self._refresh_tabbar()
            return
        editor = tab.get("editor")
        multae = tab.get("multae")
        if editor is not None:
            editor.reload(force=False)
            self._refresh_tabbar()
            return
        if multae is not None:
            if getattr(multae, "dirty", False):
                self.status.set_text("有未保存修改，未刷新当前标签页")
            elif getattr(multae, "_busy", False):
                self.status.set_text("正在处理大体积数据，暂不刷新")
            else:
                refreshed = multae.reload_if_changed(force=True)
                self.status.set_text("已刷新当前标签页" if refreshed else "当前标签页没有可刷新的内容")
            self._refresh_tabbar()
            return
        self.status.set_text("当前标签页没有可刷新的内容")

    def _go_history(self, delta: int) -> None:
        tab = self.workspace.current()
        if tab is None:
            return
        spec = self.workspace.step_history(tab, delta)
        if spec is None:
            return
        title, page, side = self._spec_page(spec)
        key = f"{spec.get('kind')}:{spec.get('id', spec.get('path', ''))}"
        self._replace_current(
            title,
            key,
            page,
            record=False,
            side=side,
            on_refresh=self._spec_refresh(spec, page),
        )
        self._finish_spec_page(spec, page)
