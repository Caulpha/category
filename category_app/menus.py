"""Context menus for tree rows and file-page surfaces.

The menu code decides which actions exist for an entry; the actions themselves
live in :mod:`file_actions` and :mod:`directory_actions`.  This keeps the menu
layout independent from the filesystem mutations it triggers.
"""

from __future__ import annotations

from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gtk  # noqa: E402
from . import diagnostics


class MenusMixin:
    """Build popover menus for rows and embedded file views."""

    def _context_menu(self, row: Gtk.ListBoxRow) -> None:
        entry = getattr(row, "entry", None)
        if entry is None:
            return
        previous = getattr(self, "_context_popover", None)
        if previous is not None:
            try:
                previous.popdown()
            except Exception as exc:
                diagnostics.report_exception("MenusMixin._context_menu", exc, level="debug")
        pop = Gtk.Popover()
        pop.add_css_class("app-menu")
        pop.set_parent(row)
        # Keep a reference alive; otherwise the Python wrapper can be collected
        # while the popover is still mapped.
        self._context_popover = pop
        pop.connect("closed", self._on_context_menu_closed)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_top(6); box.set_margin_bottom(6)
        box.set_margin_start(6); box.set_margin_end(6)
        items: list[tuple[str, Any]] = []
        if entry.get("kind") == "recent":
            items.append(("从最近打开移除", lambda: self._remove_recent_file(entry["path"])))
        if entry.get("kind") == "gtag":
            items += [
                ("查看该标签", lambda: self._open_tag(entry["tag_id"])),
                ("graph view", lambda: self._open_root_graph(entry["tag_id"], "graph")),
                ("从列表中移除", lambda: self._remove_graph_root(entry["tag_id"])),
            ]
        elif entry.get("kind") == "gdir":
            items += [
                ("查看内容页", lambda: self._activate_graph_node(
                    {"kind": "file", "file_id": entry.get("file_id"),
                     "path": entry.get("path"), "mime": entry.get("mime"),
                     "label": entry.get("name")}
                )),
                ("用外部程序打开", lambda: self._open_external(Path(entry["path"]), entry.get("mime"))),
                ("复制路径", lambda: self._copy(entry["path"])),
            ]
        elif entry.get("kind") == "vdir":
            items += [
                ("查看该标签", lambda: self._open_tag(entry["tag_id"])),
                ("添加文件…", lambda: self._add_virtual_file(entry["root_id"], entry["tag_id"])),
                ("添加虚子目录…", lambda: self._add_virtual_child(entry["root_id"], entry["tag_id"])),
                ("移动到虚目录…", lambda: self._virtual_move_node(entry, False)),
                ("复制到虚目录…", lambda: self._virtual_move_node(entry, True)),
                ("重命名…", lambda: self._rename_virtual(entry["tag_id"], entry["name"])),
                ("删除标签…", lambda: self._delete_virtual_tag(entry)),
            ]
            if entry["tag_id"] == entry["root_id"]:
                items.append(
                    ("graph view", lambda: self._open_root_graph(entry["tag_id"], "virtual"))
                )
                items.append(("从列表移除", lambda: self._remove_virtual_root(entry["tag_id"])))
            else:
                items += [
                    ("注销（解除挂接）…", lambda: self._unhook_virtual(entry)),
                    ("抽出虚目录…", lambda: self._extract_virtual(entry)),
                    ("删除虚目录…", lambda: self._delete_virtual(entry)),
                ]
        elif entry.get("kind") == "vfile":
            items += [
                ("注销…", lambda: self._unregister(entry)),
                ("删除文件…", lambda: self._delete(entry)),
                ("从虚目录中移除", lambda: self._virtual_remove_file(entry)),
                ("移动到目录…", lambda: self._move(entry)),
                ("移动到虚目录…", lambda: self._virtual_transfer(entry, True)),
                ("复制到虚目录…", lambda: self._virtual_transfer(entry, False)),
                ("重命名…", lambda: self._rename(entry)),
                ("查看内容页", lambda: self._open_content_entry(entry, False)),
                ("用外部程序打开", lambda: self._open_entry_file(entry)),
                ("复制路径", lambda: self._copy(entry["path"])),
            ]
        elif entry["is_dir"]:
            items += [
                ("新建文件…", lambda: self._new_file(Path(entry["path"]))),
                ("新建目录…", lambda: self._new_dir(Path(entry["path"]))),
                ("重命名…", lambda: self._rename_dir(entry)),
                ("移动到目录…", lambda: self._move_dir(entry)),
                ("注销目录…", lambda: self._unregister_dir(entry)),
                ("删除目录…", lambda: self._delete_dir(entry)),
                ("复制路径", lambda: self._copy(entry["path"])),
            ]
            if entry["path"] in self.config.data.get("real_roots", []):
                items.append(("从列表移除", lambda: self._remove_root(entry["path"])))
        else:
            if entry["registered"]:
                items += [
                    ("注销…", lambda: self._unregister(entry)),
                    ("重命名…", lambda: self._rename(entry)),
                    ("移动到目录…", lambda: self._move(entry)),
                    ("添加到虚目录…", lambda: self._add_to_virtual(entry)),
                ]
            else:
                items += [("登记…", lambda: self._register(entry))]
            items += [
                ("查看内容页", lambda: self._open_content_entry(entry, False)),
                ("用外部程序打开", lambda: self._open_external(Path(entry["path"]), entry.get("mime"))),
                ("删除文件…", lambda: self._delete(entry)),
                ("复制路径", lambda: self._copy(entry["path"])),
            ]
        # Registered files (and virtual-file rows that carry a file_id) can be
        # referenced as {{category:<id>}}; make the id one click away.
        if entry.get("file_id") is not None and entry.get("kind") in ("file", "vfile"):
            file_id = int(entry["file_id"])
            items.append(("复制 ID", lambda: self._copy(str(file_id))))
        if not items:
            return
        for label, handler in items:
            btn = Gtk.Button(label=label)
            btn.add_css_class("flat")
            btn.set_halign(Gtk.Align.FILL)
            btn.connect("clicked", lambda _b, h=handler, p=pop: (p.popdown(), h()))
            box.append(btn)
        pop.set_child(box)
        pop.popup()

    def _on_context_menu_closed(self, pop: Gtk.Popover) -> None:
        if getattr(self, "_context_popover", None) is pop:
            self._context_popover = None

    def _attach_file_page_menu(self, widget: Gtk.Widget, file_id: int, path: Path) -> None:
        """Right-click menu on a content page header/meta row."""

        gesture = Gtk.GestureClick()
        gesture.set_button(3)
        # The page body is made of labels and a text entry; capture the
        # right-click before those children claim it for their own menus.
        gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)

        def show_popover(_gesture, _n_press, x: float, y: float) -> None:
            if getattr(self, "_file_page_popover", None) is not None:
                return
            pop = Gtk.Popover()
            pop.add_css_class("app-menu")
            pop.set_parent(widget)
            self._file_page_popover = pop

            def closed(_pop) -> None:
                if getattr(self, "_file_page_popover", None) is pop:
                    self._file_page_popover = None

            pop.connect("closed", closed)
            content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            content.set_margin_top(6); content.set_margin_bottom(6)
            content.set_margin_start(6); content.set_margin_end(6)
            for label, handler in (
                ("复制 ID", lambda: self._copy(str(file_id))),
                ("复制路径", lambda: self._copy(str(path))),
            ):
                button = Gtk.Button(label=label)
                button.add_css_class("flat")
                button.set_halign(Gtk.Align.FILL)
                button.connect(
                    "clicked",
                    lambda _b, h=handler, p=pop: (p.popdown(), h()),
                )
                content.append(button)
            pop.set_child(content)
            rect = Gdk.Rectangle()
            rect.x = int(x)
            rect.y = int(y)
            rect.width = 1
            rect.height = 1
            pop.set_pointing_to(rect)
            pop.popup()

        gesture.connect("pressed", show_popover)
        widget.add_controller(gesture)

