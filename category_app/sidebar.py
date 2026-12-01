"""Directory tree and root helpers for the main window.

The tree is the navigation surface of the app; keeping it here prevents the
window class from also owning every entry row and root-resolution rule.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gtk  # noqa: E402

from . import db, service  # noqa: E402


class SidebarMixin:
    """Render the real/virtual directory tree and resolve roots."""

    # -- 目录 ---------------------------------------------------------
    def _root_paths(self) -> list[Path]:
        roots = [service.MANAGED_ROOT.resolve()]
        for item in self.config.data.get("real_roots", []):
            path = Path(item).expanduser().resolve()
            if path not in roots:
                roots.append(path)
        return roots

    def _visible_root_paths(self) -> list[Path]:
        roots: list[Path] = []
        try:
            for entry in sorted(service.MANAGED_ROOT.iterdir(), key=lambda item: item.name.casefold()):
                if entry.name == "default" or entry.is_symlink() or not entry.is_dir():
                    continue
                roots.append(entry.resolve())
        except OSError:
            pass
        for item in self.config.data.get("real_roots", []):
            path = Path(item).expanduser().resolve()
            if path not in roots:
                roots.append(path)
        return roots

    def _root_for_opt(self, path: Path | str) -> Path | None:
        target = Path(path).expanduser().resolve()
        for root in self._root_paths():
            if target == root or root in target.parents:
                return root
        return None

    def _registration_targets(self, path: Path) -> list[tuple[Path, str]]:
        target = path.resolve()
        targets: list[tuple[Path, str]] = []
        for root in self._root_paths():
            try:
                targets.append((root, self._rel_for(target, root)))
            except ValueError:
                continue
        if not targets:
            root = self._root_for(target)
            targets.append((root, self._rel_for(target, root)))
        return targets

    def _rel_for(self, path: Path, root: Path) -> str:
        rel = path.resolve().relative_to(root.resolve()).as_posix()
        return "" if rel == "." else rel.strip("/")

    def _root_for(self, path: Path | str) -> Path:
        target = Path(path).expanduser().resolve()
        for root in self._root_paths():
            if target == root or root in target.parents:
                return root
        return service.MANAGED_ROOT.resolve()

    def _entry_row_key(self, entry: dict[str, Any]) -> str:
        kind = str(entry.get("kind") or "")
        if not kind:
            kind = "dir" if entry.get("is_dir") else "file"
        identity = entry.get("path_key") or entry.get("path") or entry.get("name") or ""
        return f"{kind}:{identity}"

    def _take_row(self, key: str, fingerprint: Any) -> Any | None:
        """Return a reusable row with the same key and visual fingerprint."""
        pool = getattr(self, "_reuse_pool", None)
        candidates = pool.get(key) if pool else None
        if not candidates:
            return None
        for index, candidate in enumerate(candidates):
            if getattr(candidate, "_sidebar_fp", None) == fingerprint:
                candidates.pop(index)
                return candidate
        return None

    def _append_row(self, row: Any) -> None:
        """Collect a row for the current render; reconcile attaches it once."""
        if hasattr(self, "_new_rows"):
            self._new_rows.append(row)
            self.workspace.rows.append(row)
        else:
            self.list.append(row)
            self.workspace.rows.append(row)

    def _list_rows(self) -> list[Any]:
        rows: list[Any] = []
        child = self.list.get_first_child()
        while child is not None:
            rows.append(child)
            child = child.get_next_sibling()
        return rows

    def _reconcile_rows(self) -> None:
        """Apply a rendered row sequence without rebuilding unchanged rows."""
        new_rows = getattr(self, "_new_rows", [])
        current = self._list_rows()
        if len(current) == len(new_rows) and all(
            left is right for left, right in zip(current, new_rows)
        ):
            return
        scroller = self.list.get_ancestor(Gtk.ScrolledWindow)
        adjustment = scroller.get_vadjustment() if scroller is not None else None
        value = adjustment.get_value() if adjustment is not None else 0.0
        new_ids = {id(row) for row in new_rows}
        for row in current:
            if id(row) not in new_ids:
                self.list.remove(row)
        for index, row in enumerate(new_rows):
            if self.list.get_row_at_index(index) is row:
                continue
            if row.get_parent() is self.list:
                self.list.remove(row)
            self.list.insert(row, index)
        if adjustment is not None:
            adjustment.set_value(value)

    def refresh(self, path: Path | None = None) -> None:
        self._render_tree()

    def _render_tree(self) -> None:
        self._suppress_select = True
        current = self._list_rows()
        self._reuse_pool: dict[str, list[Any]] = {}
        for row in current:
            key = getattr(row, "_sidebar_key", None)
            if key is not None:
                self._reuse_pool.setdefault(key, []).append(row)
        self._new_rows: list[Any] = []
        self.workspace.rows = []
        self._section_row("实目录", 0, "real", self._add_dir, on_new=self._new_managed_dir)
        visible_roots = self._visible_root_paths()
        if self.workspace.section_open["real"]:
            expanded = self.workspace.expanded
            needs_db = any(str(root.resolve()) in expanded for root in visible_roots)
            if needs_db:
                try:
                    with db.connect() as conn:
                        for root in visible_roots:
                            self._render_dir(root, 0, conn)
                except Exception as exc:
                    self._section_row(f"实目录（读取失败：{exc}）", 1)
            else:
                for root in visible_roots:
                    self._render_dir(root, 0)
        vroots = [int(x) for x in self.config.data.get("virtual_roots", [])]
        self._section_row("虚目录", 0, "virtual", self._add_virtual_root)
        if self.workspace.section_open["virtual"] and vroots:
            try:
                with db.connect() as conn:
                    for root_id in vroots:
                        self._render_virtual(
                            root_id, 0, f"v{root_id}", root_id, None, conn=conn
                        )
            except Exception as exc:
                self._section_row(f"虚目录（读取失败：{exc}）", 1)
        self._section_row("图目录", 0, "graph")
        if self.workspace.section_open.get("graph", True):
            self._render_graph_roots()
        self._reconcile_rows()
        self._suppress_select = False
        self.crumb.set_text("目录")
        expanded = len(self.workspace.expanded)
        self.status.set_text(f"{len(visible_roots)} 个根 · 展开 {expanded} 个目录 · {len(self.workspace.rows)} 行")

    def _render_graph_roots(self) -> None:
        hidden = {int(x) for x in self.config.data.get("graph_hidden_tags", [])}
        try:
            with db.connect() as conn:
                tags = [
                    tag
                    for tag in service.graph_directory_tags(conn)
                    if int(tag["tag_id"]) not in hidden
                ]
                trees = service.graph_directories_cached(
                    conn, (int(tag["tag_id"]) for tag in tags)
                )
        except Exception as exc:
            self._section_row(f"图目录（读取失败：{exc}）", 1)
            return
        for tag in tags:
            tag_id = int(tag["tag_id"])
            self._render_graph_tag(tag_id, 1, trees.get(tag_id))

    def _restore_graph_roots(self) -> None:
        count = self.config.restore_graph_roots()
        if not count:
            self.status.set_text("没有隐藏的图目录根")
            return
        try:
            self.config.save()
        except Exception as exc:
            self._error(f"配置保存失败：{exc}")
            return
        self.refresh()
        self.status.set_text(f"已恢复 {count} 个图目录根")

    def _hide_graph_root(self, tag_id: int) -> None:
        name = f"标签 {tag_id}"
        try:
            with db.connect() as conn:
                tag = service.get_tag(conn, int(tag_id))
            if tag is not None:
                name = tag["tag_name"]
        except Exception:
            pass
        if not self.config.hide_graph_root(int(tag_id)):
            self.status.set_text(f"图根「{name}」已在隐藏列表中")
            return
        try:
            self.config.save()
        except Exception as exc:
            self._error(f"配置保存失败：{exc}")
            return
        self.workspace.expanded.discard(f"g{int(tag_id)}")
        self.refresh()
        self.status.set_text(f"已从图目录移除「{name}」；可用命令面板恢复")

    def _render_graph_tag(
        self, tag_id: int, depth: int, data: dict[str, Any] | None = None
    ) -> None:
        if data is None:
            try:
                with db.connect() as conn:
                    data = service.graph_directory_cached(conn, tag_id)
            except Exception as exc:
                self._section_row(f"标签 {tag_id}（读取失败：{exc}）", depth)
                return
        if data is None:
            return
        key = f"g{tag_id}"
        entry = {
            "name": data["tag_name"],
            "path": "",
            "is_dir": True,
            "kind": "gtag",
            "tag_id": tag_id,
            "path_key": key,
            "has_children": bool(data["roots"]),
            "registered": False,
            "file_id": None,
            "mime": None,
            "tag_count": 0,
        }
        row = self._row(entry, depth, dir_open=key in self.workspace.expanded)
        self._append_row(row)
        if key not in self.workspace.expanded:
            return
        for file_id in data["roots"]:
            self._render_graph_file(
                tag_id,
                file_id,
                depth + 1,
                frozenset(),
                data["nodes"],
                data["children"],
            )

    def _render_graph_file(
        self,
        tag_id: int,
        file_id: int,
        depth: int,
        ancestors: frozenset[int],
        nodes: dict[int, dict[str, Any]],
        children: dict[int, list[int]],
    ) -> None:
        node = nodes.get(file_id)
        if node is None:
            return
        key = f"g{tag_id}:{file_id}"
        repeat = file_id in ancestors
        entry = {
            "name": node["label"],
            "path": node["path"],
            "is_dir": True,
            "kind": "gdir",
            "tag_id": tag_id,
            "file_id": file_id,
            "registered": True,
            "mime": node["mime"],
            "tag_count": 0,
            "path_key": key,
            "repeat": repeat,
            "has_children": bool(children.get(file_id)),
        }
        row = self._row(entry, depth, dir_open=key in self.workspace.expanded)
        self._append_row(row)
        if repeat or key not in self.workspace.expanded:
            return
        for child in children.get(file_id, []):
            self._render_graph_file(
                tag_id,
                child,
                depth + 1,
                ancestors | {file_id},
                nodes,
                children,
            )

    def _render_dir(
        self,
        path: Path,
        depth: int,
        conn: Any | None = None,
    ) -> None:
        key = str(path.resolve())
        row = self._row(
            {
                "name": path.name or str(path),
                "path": str(path),
                "is_dir": True,
                "registered": False,
                "file_id": None,
                "mime": None,
                "tag_count": 0,
            },
            depth,
            dir_open=key in self.workspace.expanded,
        )
        self._append_row(row)
        if key not in self.workspace.expanded:
            return
        try:
            if conn is not None:
                data = service.list_dir(conn, path, roots=self._root_paths())
            else:
                with db.connect() as local:
                    data = service.list_dir(local, path, roots=self._root_paths())
        except Exception as exc:
            note = Gtk.ListBoxRow()
            note.set_activatable(False)
            label = Gtk.Label(label=f"读取失败：{exc}", xalign=0, wrap=True)
            label.add_css_class("dim-label")
            label.set_margin_start(10 + (depth + 1) * 16)
            note.set_child(label)
            self._append_row(note)
            return
        entries = sorted(data["entries"], key=lambda e: (not e["is_dir"], e["name"].lower()))
        for entry in entries:
            if entry["is_dir"]:
                if entry.get("is_symlink"):
                    row = self._row(entry, depth + 1)
                    self._append_row(row)
                else:
                    self._render_dir(Path(entry["path"]), depth + 1, conn)
            else:
                row = self._row(entry, depth + 1)
                self._append_row(row)

    def _repeat_folder_icon(self) -> Gtk.Widget:
        icon = Gtk.Fixed()
        icon.set_size_request(21, 20)
        back = Gtk.Image.new_from_icon_name("folder-symbolic")
        back.set_pixel_size(16)
        mask = Gtk.Box()
        mask.add_css_class("repeat-folder-mask")
        mask.set_size_request(16, 16)
        front = Gtk.Image.new_from_icon_name("folder-symbolic")
        front.set_pixel_size(16)
        icon.put(back, 0, 4)
        icon.put(mask, 5, 0)
        icon.put(front, 5, 0)
        icon.set_tooltip_text("重复显示的虚目录")
        return icon

    def _repeat_graph_node_icon(self) -> Gtk.Widget:
        icon = Gtk.Fixed()
        icon.set_size_request(16, 16)
        back = Gtk.Image.new_from_icon_name("media-record-symbolic")
        back.set_pixel_size(10)
        front = Gtk.Image.new_from_icon_name("media-record-symbolic")
        front.set_pixel_size(10)
        icon.put(back, 0, 5)
        icon.put(front, 5, 0)
        icon.set_tooltip_text("重复显示的图节点")
        return icon

    def _graph_expander(self, entry: dict[str, Any], dir_open: bool) -> Gtk.Widget:
        if not entry.get("has_children") or entry.get("repeat"):
            spacer = Gtk.Box()
            spacer.set_size_request(12, 12)
            return spacer
        icon = Gtk.Image.new_from_icon_name(
            "pan-down-symbolic" if dir_open else "pan-end-symbolic"
        )
        icon.set_pixel_size(12)
        icon.set_valign(Gtk.Align.CENTER)
        icon.set_tooltip_text("收起" if dir_open else "展开")
        return icon

    def _row(self, entry: dict[str, Any], depth: int = 0, dir_open: bool = False) -> Gtk.ListBoxRow:
        key = self._entry_row_key(entry)
        fingerprint = (depth, dir_open, dict(entry))
        reused = self._take_row(key, fingerprint)
        if reused is not None:
            reused.entry = entry  # type: ignore[attr-defined]
            return reused
        row = self._build_row(entry, depth, dir_open)
        row._sidebar_key = key  # type: ignore[attr-defined]
        row._sidebar_fp = fingerprint  # type: ignore[attr-defined]
        return row

    def _build_row(self, entry: dict[str, Any], depth: int = 0, dir_open: bool = False) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        box.set_margin_start(10 + depth * 16)
        box.set_margin_end(8)
        box.set_margin_top(3)
        box.set_margin_bottom(3)
        kind = entry.get("kind")
        if kind in {"gtag", "gdir"}:
            box.append(self._graph_expander(entry, dir_open))
            if entry.get("repeat"):
                box.append(self._repeat_graph_node_icon())
            else:
                icon_name = (
                    "network-workgroup-symbolic"
                    if kind == "gtag"
                    else "media-record-symbolic"
                )
                icon = Gtk.Image.new_from_icon_name(icon_name)
                icon.set_pixel_size(16 if kind == "gtag" else 12)
                icon.set_tooltip_text("图根：关系标签" if kind == "gtag" else "图节点")
                box.append(icon)
        else:
            if entry["is_dir"]:
                icon_name = "folder-open-symbolic" if dir_open else "folder-symbolic"
            else:
                icon_name = "text-x-generic-symbolic"
            if entry.get("repeat"):
                box.append(self._repeat_folder_icon())
            else:
                box.append(Gtk.Image.new_from_icon_name(icon_name))
        label = Gtk.Label(label=entry["name"], xalign=0, ellipsize=3)
        label.set_hexpand(True)
        box.append(label)
        if entry.get("kind") == "vdir":
            badge = "虚根" if entry.get("root_id") == entry.get("tag_id") else "虚目录"
        elif entry.get("kind") == "gtag":
            badge = "图根"
        elif entry.get("kind") == "gdir":
            badge = ""
        elif entry.get("kind") == "vfile":
            badge = ""
        elif entry["is_dir"]:
            badge = "．" if entry.get("is_symlink") else ""
        elif entry["registered"]:
            badge = f"{entry['tag_count']} 标签"
        else:
            badge = "未登记"
        if badge:
            tag = Gtk.Label(label=badge)
            tag.add_css_class("dim-label")
            box.append(tag)
        if entry["is_dir"] and entry.get("kind") not in {"vdir", "gtag", "gdir"}:
            target = Path(entry["path"])
            add = Gtk.MenuButton(icon_name="list-add-symbolic")
            add.add_css_class("flat")
            add.set_tooltip_text("添加")
            add.set_can_focus(False)
            pop = Gtk.Popover()
            menu = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            menu.set_margin_top(6); menu.set_margin_bottom(6)
            menu.set_margin_start(6); menu.set_margin_end(6)
            for label, handler in (
                ("新建文件…", lambda: self._new_file(target)),
                ("新建目录…", lambda: self._new_dir(target)),
            ):
                btn = Gtk.Button(label=label)
                btn.add_css_class("flat")
                btn.set_halign(Gtk.Align.FILL)
                btn.connect("clicked", lambda _b, h=handler, p=pop: (p.popdown(), h()))
                menu.append(btn)
            pop.set_child(menu)
            add.set_popover(pop)
            box.append(add)
        row.set_child(box)
        row.entry = entry  # type: ignore[attr-defined]

        left = Gtk.GestureClick()
        left.set_button(1)
        def on_left(_gesture, n_press, _x, _y, r=row):
            item = getattr(r, "entry", None)
            if item is None:
                return
            if item.get("repeat"):
                self._highlight_tag(item["tag_id"])
                return
            if item["is_dir"]:
                kind = item.get("kind")
                key = (
                    item.get("path_key")
                    if kind in {"vdir", "gtag", "gdir"}
                    else str(Path(item["path"]).resolve())
                )
                if kind == "vdir":
                    tag_part = str(key).rsplit("/", 1)[-1].lstrip("v")
                    for other in list(self.workspace.expanded):
                        if other != key and other.startswith("v") and other.rsplit("/", 1)[-1].lstrip("v") == tag_part:
                            self.workspace.expanded.discard(other)
                if kind == "gdir":
                    if not item.get("has_children"):
                        self._activate_graph_node(
                            {
                                "kind": "file",
                                "file_id": item.get("file_id"),
                                "path": item.get("path"),
                                "mime": item.get("mime"),
                                "label": item.get("name"),
                            }
                        )
                        return
                    if key in self.workspace.expanded:
                        self.workspace.expanded.discard(key)
                    else:
                        self.workspace.expanded.add(key)
                    self._clear_highlights()
                    self.refresh()
                    return
                if key in self.workspace.expanded:
                    self.workspace.expanded.discard(key)
                else:
                    self.workspace.expanded.add(key)
                self._clear_highlights()
                self.refresh()
                return
            if item.get("kind") == "vfile":
                self._highlight_file(item["file_id"])
            else:
                self._clear_highlights()
            state = _gesture.get_current_event_state()
            if n_press == 1 and (state & Gdk.ModifierType.CONTROL_MASK):
                self.list.select_row(r)
                self.open_entry(item, new_tab=True)
                return
            if n_press >= 2:
                self.open_entry(item, new_tab=False)
            else:
                self.list.select_row(r)
        left.connect("released", on_left)
        row.add_controller(left)

        middle = Gtk.GestureClick()
        middle.set_button(2)
        def on_middle(_gesture, _n, _x, _y, r=row):
            item = getattr(r, "entry", None)
            if item is not None and not item["is_dir"]:
                self.open_entry(item, new_tab=True)
        middle.connect("released", on_middle)
        row.add_controller(middle)

        right = Gtk.GestureClick()
        right.set_button(3)
        right.connect("pressed", lambda _g, _n, _x, _y, r=row: self._context_menu(r))
        row.add_controller(right)
        return row



    # -- 搜索页 -------------------------------------------------------
