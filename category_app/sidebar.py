"""Directory tree and root helpers for the main window.

The tree is the navigation surface of the app; keeping it here prevents the
window class from also owning every entry row and root-resolution rule.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from . import db, service  # noqa: E402
from .sidebar_rows import SidebarRowReconciler, entry_row_key  # noqa: E402
from . import diagnostics


class SidebarMixin:
    """Render the real/virtual directory tree and resolve roots."""

    _row_reconciler: SidebarRowReconciler | None = None
    _recent_refresh_pending = False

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

    # -- 最近打开 -----------------------------------------------------
    def _remember_recent_file(
        self,
        path: Path | str,
        name: str | None = None,
        file_id: int | None = None,
    ) -> None:
        try:
            changed = self.config.remember_recent_file(path, name, file_id)
            if not changed:
                return
            self.config.save()
        except Exception as exc:
            diagnostics.report_exception("SidebarMixin._remember_recent_file", exc, level="warning")
            return
        self._schedule_recent_refresh()

    def _remove_recent_file(self, path: str) -> None:
        try:
            removed = self.config.remove_recent_file(path)
            if not removed:
                return
            self.config.save()
        except Exception as exc:
            diagnostics.report_exception("SidebarMixin._remove_recent_file", exc, level="warning")
            return
        self.refresh()
        self.status.set_text(f"已从最近打开移除「{Path(path).name}」")

    def _clear_recent_files(self) -> None:
        try:
            count = self.config.clear_recent_files()
            if count:
                self.config.save()
        except Exception as exc:
            diagnostics.report_exception("SidebarMixin._clear_recent_files", exc, level="warning")
            return
        self.refresh()
        self.status.set_text("已清空最近打开" if count else "最近打开为空")

    def _remember_recent_spec(self, spec: dict[str, Any]) -> None:
        kind = spec.get("kind")
        if kind == "file":
            try:
                file_id = int(spec["id"])
            except (KeyError, TypeError, ValueError):
                return
            try:
                with db.connect() as conn:
                    data = service.file_page(conn, file_id)
            except Exception as exc:
                diagnostics.report_exception(
                    "SidebarMixin._remember_recent_spec", exc, level="warning"
                )
                return
            if data is None:
                return
            file_row = data["file"]
            path = Path(str(file_row["root_key"])) / str(file_row["rel_path"])
            self._remember_recent_file(path, file_row.get("original_name"), file_id)
        elif kind == "unregistered":
            path = spec.get("path")
            if path:
                self._remember_recent_file(str(path), spec.get("title"))

    def _schedule_recent_refresh(self) -> None:
        if self._recent_refresh_pending:
            return
        if not self.workspace.section_open.get("recent", True):
            return
        self._recent_refresh_pending = True
        GLib.idle_add(self._flush_recent_refresh)

    def _flush_recent_refresh(self) -> bool:
        self._recent_refresh_pending = False
        try:
            self._render_tree()
        except Exception as exc:
            diagnostics.report_exception("SidebarMixin._flush_recent_refresh", exc, level="warning")
        return GLib.SOURCE_REMOVE

    def _take_row(self, key: str, fingerprint: Any) -> Any | None:
        """Take a reusable row from the current render, if one exists."""
        reconciler = self._row_reconciler
        if reconciler is None:
            return None
        return reconciler.take(key, fingerprint)

    def _append_row(self, row: Any) -> None:
        """Collect a row for the current render; reconcile attaches it once."""
        reconciler = self._row_reconciler
        if reconciler is not None:
            reconciler.append(row)
        else:
            self.list.append(row)
        self.workspace.rows.append(row)

    def refresh(self, path: Path | None = None) -> None:
        self._render_tree()

    def _render_tree(self) -> None:
        reconciler = SidebarRowReconciler(self.list)
        reconciler.begin()
        self._row_reconciler = reconciler
        self._suppress_select = True
        self.workspace.rows = []
        try:
            visible_roots = self._render_tree_sections()
            reconciler.reconcile()
        finally:
            self._row_reconciler = None
            self._suppress_select = False
        self.crumb.set_text("目录")
        expanded = len(self.workspace.expanded)
        self.status.set_text(f"{len(visible_roots)} 个根 · 展开 {expanded} 个目录 · {len(self.workspace.rows)} 行")

    def _render_tree_sections(self) -> list[Path]:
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
        self._section_row("图目录", 0, "graph", self._add_graph_root)
        if self.workspace.section_open.get("graph", True):
            self._render_graph_roots()
        self._section_row("最近打开", 0, "recent", on_clear=self._clear_recent_files)
        if self.workspace.section_open.get("recent", True):
            self._render_recent_files()
        return visible_roots

    def _render_recent_files(self) -> None:
        records = self.config.recent_files()
        ids: list[int] = []
        for record in records:
            try:
                file_id = int(record.get("file_id", 0))
            except (TypeError, ValueError):
                file_id = 0
            if file_id > 0 and file_id not in ids:
                ids.append(file_id)
        details: dict[int, dict[str, Any]] = {}
        if ids:
            try:
                with db.connect() as conn:
                    placeholders = ",".join(["%s"] * len(ids))
                    rows = db.rows(
                        conn,
                        f"""
                        select f.file_id, f.mime, f.original_name,
                               count(ft.tag_id) as tag_count
                        from category.file f
                        left join category.file_tag ft on ft.file_id = f.file_id
                        where f.file_id in ({placeholders})
                        group by f.file_id, f.mime, f.original_name
                        """,
                        tuple(ids),
                    )
                details = {int(row["file_id"]): row for row in rows}
            except Exception as exc:
                diagnostics.report_exception(
                    "SidebarMixin._render_recent_files", exc, level="warning"
                )
        for record in records:
            try:
                path = Path(str(record["path"])).expanduser()
                if not path.is_file():
                    continue
                path = path.resolve()
            except (OSError, KeyError, TypeError):
                continue
            file_id = record.get("file_id")
            detail = None
            if file_id is not None:
                try:
                    detail = details.get(int(file_id))
                except (TypeError, ValueError):
                    detail = None
            entry = {
                "name": path.name,
                "path": str(path),
                "is_dir": False,
                "kind": "recent",
                "registered": detail is not None,
                "file_id": int(detail["file_id"]) if detail is not None else None,
                "mime": detail.get("mime") if detail is not None else None,
                "tag_count": int(detail.get("tag_count") or 0) if detail is not None else 0,
            }
            self._append_row(self._row(entry, 1))

    def _render_graph_roots(self) -> None:
        roots = [int(x) for x in self.config.data.get("graph_roots", [])]
        if not roots:
            return
        try:
            with db.connect() as conn:
                available = {
                    int(tag["tag_id"]): tag
                    for tag in service.graph_directory_tags(conn)
                }
                tags = [available[root] for root in roots if root in available]
                trees = service.graph_directories_cached(
                    conn, (int(tag["tag_id"]) for tag in tags)
                )
        except Exception as exc:
            self._section_row(f"图目录（读取失败：{exc}）", 1)
            return
        for tag in tags:
            tag_id = int(tag["tag_id"])
            self._render_graph_tag(tag_id, 1, trees.get(tag_id))

    def _add_graph_root(self) -> None:
        win = Gtk.Window(transient_for=self, modal=True, title="添加图目录根")
        win.set_default_size(460, 300)
        header = Gtk.HeaderBar()
        win.set_titlebar(header)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)
        box.append(Gtk.Label(label="tag（输入后在候选中选择）", xalign=0))
        entry = self._candidate_entry("tag", "输入 tag 名…")
        box.append(entry)
        status = Gtk.Label(label="", xalign=0)
        status.add_css_class("dim-label")
        box.append(status)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        buttons.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label="取消")
        add = Gtk.Button(label="添加")
        add.add_css_class("suggested-action")
        buttons.append(cancel)
        buttons.append(add)
        box.append(buttons)
        win.set_child(box)

        def commit() -> None:
            try:
                tag_id = self._pick_tag(entry)
            except actions.ActionError as exc:
                status.set_text(str(exc))
                return
            if tag_id in self.config.data.get("graph_roots", []):
                status.set_text("该标签已经在图目录列表中")
                return
            try:
                with db.connect() as conn:
                    data = service.graph_directory(conn, int(tag_id))
            except Exception as exc:
                status.set_text(f"添加失败：{exc}")
                return
            if data is None or not data.get("roots"):
                status.set_text("该标签还没有 file → file 关系，不能加入图目录")
                return
            self.config.add_graph_root(tag_id)
            try:
                self.config.save()
            except Exception as exc:
                status.set_text(f"配置保存失败：{exc}")
                return
            self.workspace.section_open["graph"] = True
            self.workspace.expanded.add(f"g{tag_id}")
            win.close()
            self.refresh()

        cancel.connect("clicked", lambda _b: win.close())
        add.connect("clicked", lambda _b: commit())
        entry._entry.connect("activate", lambda _e: commit())
        win.present()
        entry._entry.grab_focus()

    def _remove_graph_root(self, tag_id: int) -> None:
        name = f"标签 {tag_id}"
        try:
            with db.connect() as conn:
                tag = service.get_tag(conn, int(tag_id))
            if tag is not None:
                name = tag["tag_name"]
        except Exception as exc:
            diagnostics.report_exception(
                "SidebarMixin._remove_graph_root", exc, level="warning"
            )
        if not self.config.remove_graph_root(int(tag_id)):
            self.status.set_text(f"图根「{name}」不在图目录列表中")
            return
        try:
            self.config.save()
        except Exception as exc:
            self._error(f"配置保存失败：{exc}")
            return
        self.workspace.expanded.discard(f"g{int(tag_id)}")
        self.refresh()
        self.status.set_text(f"已从图目录移除「{name}」")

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
        key = entry_row_key(entry)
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
