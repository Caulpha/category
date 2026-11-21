"""GTK4 窗口（M1）：目录页 + 中栏标签页 + 文件页/标签页。

左栏是目录，中栏是标签页与页面，右栏留空。所有数据都走 service，
界面不写 SQL。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk, GLib, Gio  # noqa: E402

from . import config as cfg  # noqa: E402
from . import db, service  # noqa: E402

APP_ID = os.environ.get("CATEGORY_GUI_APP_ID", "local.category.dev")


class Window(Gtk.ApplicationWindow):
    def __init__(self, app: Gtk.Application) -> None:
        super().__init__(application=app, title="category")
        self.set_default_size(1200, 800)
        self.config = cfg.Config()
        self.current_dir = service.MANAGED_ROOT
        self.entries: list[dict[str, Any]] = []
        self.tabs: list[dict[str, Any]] = []
        self.current_tab = -1
        self._page_seq = 0
        self._suppress_select = False

        self._build_titlebar()
        self._build_body()
        self.connect("close-request", self._on_close)
        self.refresh()

    # -- 标题栏 -------------------------------------------------------
    def _build_titlebar(self) -> None:
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        bar.set_margin_start(8)
        bar.set_margin_end(4)
        bar.set_margin_top(4)
        bar.set_margin_bottom(4)

        self.btn_back = Gtk.Button(icon_name="go-previous-symbolic")
        self.btn_back.add_css_class("flat")
        self.btn_back.set_sensitive(False)
        bar.append(self.btn_back)

        self.crumb = Gtk.Label(xalign=0, ellipsize=3)
        self.crumb.add_css_class("caption")
        bar.append(self.crumb)

        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        bar.append(spacer)
        bar.append(Gtk.WindowControls(side=Gtk.PackType.END))

        handle = Gtk.WindowHandle()
        handle.set_child(bar)
        self.set_titlebar(handle)

    # -- 布局 ---------------------------------------------------------
    def _build_body(self) -> None:
        outer = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        outer.set_position(300)
        outer.set_shrink_start_child(False)
        self.outer = outer

        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        left.set_size_request(240, -1)
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        head.set_margin_start(12)
        head.set_margin_end(8)
        head.set_margin_top(8)
        head.set_margin_bottom(4)
        title = Gtk.Label(label="目录", xalign=0)
        title.add_css_class("heading")
        title.set_hexpand(True)
        head.append(title)
        left.append(head)

        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sw.set_vexpand(True)
        self.list = Gtk.ListBox()
        self.list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.list.connect("row-selected", self._on_row_selected)
        self.list.connect("row-activated", self._on_row_activated)
        sw.set_child(self.list)
        left.append(sw)
        outer.set_start_child(left)

        inner = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        inner.set_position(1200)
        inner.set_shrink_start_child(False)
        self.inner = inner

        mid = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        mid.set_size_request(360, -1)

        self.tabbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        self.tabbar.set_margin_start(8)
        self.tabbar.set_margin_end(8)
        self.tabbar.set_margin_top(6)
        self.tabbar.set_margin_bottom(6)
        tabsw = Gtk.ScrolledWindow()
        tabsw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        tabsw.set_child(self.tabbar)
        mid.append(tabsw)

        self.stack = Gtk.Stack()
        self.stack.set_vexpand(True)
        self.stack.set_transition_type(Gtk.StackTransitionType.NONE)
        mid.append(self.stack)
        self._show_blank()
        inner.set_start_child(mid)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        right.set_size_request(240, -1)
        right.set_visible(False)
        inner.set_end_child(right)
        outer.set_end_child(inner)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        root.append(outer)
        self.status = Gtk.Label(xalign=0)
        self.status.set_margin_start(10)
        self.status.set_margin_end(10)
        self.status.set_margin_top(3)
        self.status.set_margin_bottom(3)
        self.status.add_css_class("caption")
        root.append(self.status)
        self.set_child(root)

    # -- 目录 ---------------------------------------------------------
    def refresh(self, path: Path | None = None) -> None:
        self.current_dir = path or self.current_dir
        self._suppress_select = True
        child = self.list.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.list.remove(child)
            child = nxt
        try:
            with db.connect() as conn:
                data = service.list_dir(conn, self.current_dir)
        except Exception as exc:
            data = {"entries": [], "error": f"数据库不可用：{exc}", "path": str(self.current_dir)}
        self.entries = data.get("entries", [])
        self.crumb.set_text(str(data.get("path", self.current_dir)))
        for entry in self.entries:
            self.list.append(self._row(entry))
        self._suppress_select = False
        self._set_status(data)
        if self.entries:
            self.list.select_row(self.list.get_row_at_index(0))

    def _row(self, entry: dict[str, Any]) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        box.set_margin_start(10)
        box.set_margin_end(8)
        box.set_margin_top(4)
        box.set_margin_bottom(4)
        icon = Gtk.Image.new_from_icon_name(
            "folder-symbolic" if entry["is_dir"] else "text-x-generic-symbolic"
        )
        box.append(icon)
        label = Gtk.Label(label=entry["name"], xalign=0, ellipsize=3)
        label.set_hexpand(True)
        box.append(label)
        if entry["is_dir"]:
            badge = "…"
        elif entry["registered"]:
            badge = f"{entry['tag_count']} 标签"
        else:
            badge = "未登记"
        tag = Gtk.Label(label=badge)
        tag.add_css_class("dim-label")
        box.append(tag)
        row.set_child(box)
        row.entry = entry  # type: ignore[attr-defined]
        return row

    def _on_row_selected(self, _list: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if row is None or self._suppress_select:
            return
        entry = getattr(row, "entry", None)
        if entry is None:
            return
        self.open_entry(entry, new_tab=False)

    def _on_row_activated(self, _list: Gtk.ListBox, row: Gtk.ListBoxRow) -> None:
        entry = getattr(row, "entry", None)
        if entry is not None:
            self.open_entry(entry, new_tab=True)

    def _set_status(self, data: dict[str, Any]) -> None:
        error = data.get("error")
        if error:
            self.status.set_text(error)
            return
        dirs = sum(1 for e in data["entries"] if e["is_dir"])
        files = len(data["entries"]) - dirs
        self.status.set_text(f"{dirs} 个目录 · {files} 个文件 · {data['root']}")

    # -- 标签页 -------------------------------------------------------
    def _show_blank(self) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_valign(Gtk.Align.CENTER)
        box.set_halign(Gtk.Align.CENTER)
        title = Gtk.Label(label="空白")
        title.add_css_class("title-2")
        hint = Gtk.Label(label="从左侧选择一个目录或文件")
        hint.add_css_class("dim-label")
        box.append(title)
        box.append(hint)
        self.stack.add_named(box, "blank")
        self.stack.set_visible_child_name("blank")

    def _unique_name(self) -> str:
        self._page_seq += 1
        return f"page-{self._page_seq}"

    def _new_tab(self, title: str, key: str, page: Gtk.Widget) -> None:
        name = self._unique_name()
        self.stack.add_named(page, name)
        self.tabs.append({"title": title, "key": key, "page": page, "name": name})
        self.current_tab = len(self.tabs) - 1
        self._refresh_tabbar()

    def _replace_current(self, title: str, key: str, page: Gtk.Widget) -> None:
        if self.current_tab < 0:
            self._new_tab(title, key, page)
            return
        tab = self.tabs[self.current_tab]
        old = tab["page"]
        name = self._unique_name()
        self.stack.add_named(page, name)
        if old.get_parent() is self.stack:
            self.stack.remove(old)
        self.stack.set_visible_child_name(name)
        tab.update({"title": title, "key": key, "page": page, "name": name})
        self._refresh_tabbar()

    def _refresh_tabbar(self) -> None:
        child = self.tabbar.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.tabbar.remove(child)
            child = nxt
        for index, tab in enumerate(self.tabs):
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
            btn = Gtk.Button(label=tab["title"])
            btn.add_css_class("flat")
            if index == self.current_tab:
                btn.add_css_class("accent")
            btn.connect("clicked", lambda _b, i=index: self._switch_tab(i))
            box.append(btn)
            close = Gtk.Button(icon_name="window-close-symbolic")
            close.add_css_class("flat")
            close.set_tooltip_text("关闭")
            close.connect("clicked", lambda _b, i=index: self._close_tab(i))
            box.append(close)
            self.tabbar.append(box)

    def _switch_tab(self, index: int) -> None:
        if not (0 <= index < len(self.tabs)):
            return
        self.current_tab = index
        self.stack.set_visible_child_name(self.tabs[index]["name"])
        self._refresh_tabbar()

    def _close_tab(self, index: int) -> None:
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
    def open_entry(self, entry: dict[str, Any], new_tab: bool) -> None:
        if entry["is_dir"]:
            self.refresh(Path(entry["path"]))
            return
        if not entry["registered"]:
            page = self._plain_page(
                entry["name"],
                ["未登记", f"路径：{entry['path']}", "这个文件还没有进入数据库。"],
            )
            key = f"unregistered:{entry['path']}"
        else:
            page = self._file_page(entry["file_id"])
            key = f"file:{entry['file_id']}"
        if new_tab:
            self._new_tab(entry["name"], key, page)
        else:
            self._replace_current(entry["name"], key, page)

    def _plain_page(self, title: str, lines: list[str]) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_margin_start(16)
        box.set_margin_end(16)
        box.set_margin_top(14)
        heading = Gtk.Label(label=title, xalign=0)
        heading.add_css_class("title-2")
        box.append(heading)
        for line in lines:
            label = Gtk.Label(label=line, xalign=0, wrap=True)
            box.append(label)
        return box

    def _file_page(self, file_id: int) -> Gtk.Widget:
        with db.connect() as conn:
            data = service.file_page(conn, file_id)
        if data is None:
            return self._plain_page("文件不存在", [f"file_id = {file_id}"])
        f = data["file"]
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_start(16)
        box.set_margin_end(16)
        box.set_margin_top(14)
        heading = Gtk.Label(label=f["original_name"], xalign=0, wrap=True)
        heading.add_css_class("title-2")
        box.append(heading)
        meta = Gtk.Label(
            label=f"{f['rel_path']} · {f['mime'] or '未知类型'} · id {f['file_id']}",
            xalign=0,
        )
        meta.add_css_class("dim-label")
        meta.set_wrap(True)
        box.append(meta)

        box.append(self._section_label(f"标签（{len(data['tags'])}）"))
        if data["tags"]:
            flow = Gtk.FlowBox()
            flow.set_selection_mode(Gtk.SelectionMode.NONE)
            flow.set_max_children_per_line(12)
            for tag in data["tags"]:
                btn = Gtk.Button(label=tag["tag_name"])
                btn.add_css_class("pill")
                btn.connect("clicked", lambda _b, t=tag["tag_id"]: self._open_tag(t))
                flow.append(btn)
            box.append(flow)
        else:
            box.append(self._dim("没有标签"))

        self._append_edges(box, "出边", data["edges_out"], kind="file")
        self._append_edges(box, "入边", data["edges_in"], kind="file")
        return box

    def _tag_page(self, tag_id: int) -> Gtk.Widget:
        with db.connect() as conn:
            data = service.tag_page(conn, tag_id)
        if data is None:
            return self._plain_page("标签不存在", [f"tag_id = {tag_id}"])
        t = data["tag"]
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_start(16)
        box.set_margin_end(16)
        box.set_margin_top(14)
        heading = Gtk.Label(label=t["tag_name"], xalign=0, wrap=True)
        heading.add_css_class("title-2")
        box.append(heading)
        if t["tag_info"]:
            info = Gtk.Label(label=t["tag_info"], xalign=0, wrap=True)
            info.add_css_class("dim-label")
            box.append(info)

        box.append(self._section_label(f"文件（{len(data['files'])}）"))
        if data["files"]:
            for f in data["files"]:
                btn = Gtk.Button(label=f["original_name"] or f["rel_path"])
                btn.add_css_class("flat")
                btn.set_halign(Gtk.Align.START)
                btn.connect("clicked", lambda _b, fid=f["file_id"]: self._open_file(fid))
                box.append(btn)
        else:
            box.append(self._dim("没有文件"))

        self._append_edges(box, "出边", data["edges_out"], kind="tag")
        self._append_edges(box, "入边", data["edges_in"], kind="tag")
        return box

    def _open_tag(self, tag_id: int) -> None:
        with db.connect() as conn:
            tag = service.get_tag(conn, tag_id)
        title = tag["tag_name"] if tag else f"标签 {tag_id}"
        self._new_tab(title, f"tag:{tag_id}", self._tag_page(tag_id))

    def _open_file(self, file_id: int) -> None:
        with db.connect() as conn:
            data = service.file_page(conn, file_id)
        title = data["file"]["original_name"] if data else f"文件 {file_id}"
        self._new_tab(title, f"file:{file_id}", self._file_page(file_id))

    def _append_edges(
        self,
        box: Gtk.Box,
        title: str,
        edges: list[dict[str, Any]],
        kind: str,
    ) -> None:
        box.append(self._section_label(f"{title}（{len(edges)}）"))
        if not edges:
            box.append(self._dim("没有"))
            return
        for edge in edges:
            btn = Gtk.Button(label=f"{edge['rel_name']} · {edge['other_name']}")
            btn.add_css_class("flat")
            btn.set_halign(Gtk.Align.START)
            other = edge["other_id"]
            if kind == "file":
                btn.connect("clicked", lambda _b, o=other: self._open_file(o))
            else:
                btn.connect("clicked", lambda _b, o=other: self._open_tag(o))
            box.append(btn)

    def _section_label(self, text: str) -> Gtk.Label:
        label = Gtk.Label(label=text, xalign=0)
        label.add_css_class("heading")
        label.set_margin_top(6)
        return label

    def _dim(self, text: str) -> Gtk.Label:
        label = Gtk.Label(label=text, xalign=0)
        label.add_css_class("dim-label")
        return label

    def _on_close(self, *_args) -> bool:
        return False


class App(Gtk.Application):
    def __init__(self) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.window: Window | None = None

    def do_activate(self) -> None:
        if self.window is None:
            self.window = Window(self)
        self.window.present()
        if "--selftest" in sys.argv:
            GLib.timeout_add(400, self._selftest)

    def _selftest(self) -> bool:
        assert self.window is not None
        w = self.window
        w.refresh()
        assert w.crumb.get_text()
        if w.entries:
            entry = w.entries[0]
            w.open_entry(entry, new_tab=True)
            assert w.tabs, "标签页没有建立"
            assert w.current_tab >= 0
            while w.tabs:
                w._close_tab(0)
            assert w.current_tab == -1
            assert w.stack.get_visible_child_name() == "blank"
        print("selftest ok")
        self.quit()
        return False


def main() -> int:
    service.ensure_managed_dirs()
    app = App()
    return app.run([sys.argv[0]])


if __name__ == "__main__":
    raise SystemExit(main())
