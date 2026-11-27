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
        if len(self.tabs) >= 15:
            self.status.set_text("标签页已达上限（15），请先关闭一个")
            return
        name = self._unique_name()
        self.stack.add_named(page, name)
        self.tabs.append(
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
        self.current_tab = len(self.tabs) - 1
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
        if self.current_tab < 0:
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
        tab = self.tabs[self.current_tab]
        # A tab can be reused for the file/tag metadata page after it held a
        # Carpe or Multae editor.  Drop the old page bookkeeping; otherwise
        # _open_editor()/_open_multae() find this tab by its stale path,
        # "switch" to the tab it is already showing, and appear to do nothing.
        for stale in ("editor", "editor_path", "multae", "multae_path"):
            tab.pop(stale, None)
        old = tab["page"]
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
            tab["history"] = tab["history"][: tab["hindex"] + 1] + [spec]
            tab["hindex"] = len(tab["history"]) - 1
        self._refresh_tabbar()

    def _refresh_tabbar(self) -> None:
        tab = self.tabs[self.current_tab] if 0 <= self.current_tab < len(self.tabs) else None
        self.btn_back.set_sensitive(bool(tab and tab["hindex"] > 0))
        self.btn_forward.set_sensitive(bool(tab and tab["hindex"] + 1 < len(tab["history"])))
        self.btn_refresh.set_sensitive(tab is not None)
        child = self.tabbar.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.tabbar.remove(child)
            child = nxt
        for index, tab in enumerate(self.tabs):
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
            box.add_css_class("tab-chip")
            if index == self.current_tab:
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
        if not (0 <= index < len(self.tabs)):
            return
        self.current_tab = index
        self.stack.set_visible_child_name(self.tabs[index]["name"])
        self._refresh_tabbar()

    def _close_tab(self, index: int) -> None:
        if not (0 <= index < len(self.tabs)):
            return
        tab = self.tabs[index]
        on_close = tab.get("on_close")
        if callable(on_close):
            try:
                keep_open = on_close() is False
            except Exception as exc:
                self._error(f"关闭页面前清理失败：{exc}")
                return
            if keep_open:
                return
        page = tab.get("editor") or tab.get("multae")
        if page is not None and getattr(page, "dirty", False):
            name = getattr(page, "path", "文件")
            if tab.get("multae") is not None:
                message = f"{name} 还有未保存的正文或资源池修改。关闭会丢弃这些修改。"
            else:
                message = f"{name} 还有未保存的修改。关闭会丢弃这些修改（草稿仍可恢复）。"
            self._confirm(
                "未保存的修改",
                message,
                lambda: self._close_tab_now(index),
                yes="放弃并关闭",
            )
            return
        self._close_tab_now(index)

    def _close_tab_now(self, index: int) -> None:
        if not (0 <= index < len(self.tabs)):
            return
        tab = self.tabs.pop(index)
        page = tab["page"]
        if page.get_parent() is self.stack:
            self.stack.remove(page)
        if not self.tabs:
            self.current_tab = -1
            self.stack.set_visible_child_name("blank")
        else:
            self.current_tab = min(index, len(self.tabs) - 1)
            self.stack.set_visible_child_name(self.tabs[self.current_tab]["name"])
        self._refresh_tabbar()

    # -- 页面 ---------------------------------------------------------
    def _reuse_side(
        self,
        side: PageSide | Callable[[], Gtk.Widget] | None,
    ) -> PageSide | Callable[[], Gtk.Widget] | None:
        """Keep the current detail widget when refreshing the same entity."""
        if not isinstance(side, PageSide) or side.update is None:
            return side
        if not (0 <= self.current_tab < len(self.tabs)):
            return side
        old = self.tabs[self.current_tab].get("side")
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
        title = str(spec.get("title") or spec.get("path") or "文件")
        return title, self._plain_page(
            title,
            ["未登记", f"路径：{spec.get('path', '')}", "这个文件还没有进入数据库。"],
        ), None

    def _navigate_to(self, spec: dict[str, Any], new_tab: bool) -> None:
        title, page, side = self._spec_page(spec)
        key = f"{spec.get('kind')}:{spec.get('id', spec.get('path', ''))}"
        if new_tab or self.current_tab < 0:
            self._new_tab(
                title, key, page, spec=spec, side=side, on_refresh=self._refresh_spec_tab
            )
        else:
            side = self._reuse_side(side)
            self._replace_current(
                title, key, page, spec=spec, side=side, on_refresh=self._refresh_spec_tab
            )

    def _refresh_spec_tab(self) -> None:
        if not (0 <= self.current_tab < len(self.tabs)):
            return
        tab = self.tabs[self.current_tab]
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
            on_refresh=self._refresh_spec_tab,
        )
        self.status.set_text("已刷新当前标签页")

    def _refresh_current_tab(self) -> None:
        if not (0 <= self.current_tab < len(self.tabs)):
            return
        tab = self.tabs[self.current_tab]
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
        if not (0 <= self.current_tab < len(self.tabs)):
            return
        tab = self.tabs[self.current_tab]
        index = tab["hindex"] + delta
        if not (0 <= index < len(tab["history"])):
            return
        tab["hindex"] = index
        spec = tab["history"][index]
        title, page, side = self._spec_page(spec)
        key = f"{spec.get('kind')}:{spec.get('id', spec.get('path', ''))}"
        self._replace_current(
            title,
            key,
            page,
            record=False,
            side=side,
            on_refresh=self._refresh_spec_tab,
        )

