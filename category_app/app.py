"""GTK4 窗口骨架（M1）。

只做三栏与目录页：左栏列目录、中栏显示选中项、右栏留空；
标题栏复用窗口顶部一行（拖动 + 窗口按钮）。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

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

        spacer = Gtk.Box(); spacer.set_hexpand(True)
        bar.append(spacer)
        bar.append(Gtk.WindowControls(side=Gtk.PackType.END))

        handle = Gtk.WindowHandle()
        handle.set_child(bar)
        self.set_titlebar(handle)

    # -- 内容 ---------------------------------------------------------
    def _build_body(self) -> None:
        outer = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        outer.set_position(300)
        outer.set_shrink_start_child(False)
        self.outer = outer

        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        left.set_size_request(240, -1)
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        head.set_margin_start(12); head.set_margin_end(8)
        head.set_margin_top(8); head.set_margin_bottom(4)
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
        self.mid_title = Gtk.Label(label="目录页", xalign=0)
        self.mid_title.add_css_class("title-2")
        self.mid_title.set_margin_start(16); self.mid_title.set_margin_top(16)
        mid.append(self.mid_title)
        self.mid_body = Gtk.Label(xalign=0, wrap=True, valign=Gtk.Align.START)
        self.mid_body.set_margin_start(16); self.mid_body.set_margin_top(6)
        mid.append(self.mid_body)
        inner.set_start_child(mid)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        right.set_size_request(240, -1)
        right.set_visible(False)
        inner.set_end_child(right)
        outer.set_end_child(inner)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        root.append(outer)
        self.status = Gtk.Label(xalign=0)
        self.status.set_margin_start(10); self.status.set_margin_end(10)
        self.status.set_margin_top(3); self.status.set_margin_bottom(3)
        self.status.add_css_class("caption")
        root.append(self.status)
        self.set_child(root)

    # -- 数据 ---------------------------------------------------------
    def refresh(self, path: Path | None = None) -> None:
        self.current_dir = path or self.current_dir
        child = self.list.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.list.remove(child)
            child = nxt
        try:
            with db.connect() as conn:
                data = service.list_dir(conn, self.current_dir)
        except Exception as exc:  # 数据库不可用时仍显示目录
            data = {"entries": [], "error": f"数据库不可用：{exc}", "path": str(self.current_dir)}
        self.entries = data.get("entries", [])
        self.crumb.set_text(str(data.get("path", self.current_dir)))
        for entry in self.entries:
            self.list.append(self._row(entry))
        self._set_status(data)
        if self.entries:
            self.list.select_row(self.list.get_row_at_index(0))

    def _row(self, entry: dict[str, Any]) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        box.set_margin_start(10); box.set_margin_end(8)
        box.set_margin_top(4); box.set_margin_bottom(4)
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

    def _on_row_activated(self, _list: Gtk.ListBox, row: Gtk.ListBoxRow) -> None:
        entry = getattr(row, "entry", None)
        if not entry:
            return
        if entry["is_dir"]:
            self.refresh(Path(entry["path"]))
            return
        self.mid_title.set_text(entry["name"])
        details = [f"路径：{entry['path']}"]
        if entry["registered"]:
            details.append(f"文件 id：{entry['file_id']} · {entry['mime']} · {entry['tag_count']} 个标签")
        else:
            details.append("未登记（磁盘上有，数据库里没有）")
        self.mid_body.set_text("\n".join(details))

    def _set_status(self, data: dict[str, Any]) -> None:
        error = data.get("error")
        if error:
            self.status.set_text(error)
            return
        dirs = sum(1 for e in data["entries"] if e["is_dir"])
        files = len(data["entries"]) - dirs
        self.status.set_text(f"{dirs} 个目录 · {files} 个文件 · {data['root']}")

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
        assert w.crumb.get_text(), "面包屑为空"
        assert isinstance(w.entries, list)
        row = w.list.get_row_at_index(0)
        if row is not None:
            entry = getattr(row, "entry", None)
            w._on_row_activated(w.list, row)
            if entry and not entry["is_dir"]:
                assert w.mid_title.get_text() == entry["name"], w.mid_title.get_text()
        print("selftest ok")
        self.quit()
        return False


def main() -> int:
    service.ensure_managed_dirs()
    app = App()
    return app.run([sys.argv[0]])


if __name__ == "__main__":
    raise SystemExit(main())
