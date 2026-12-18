"""内容页构造、重命名与引用扫描。"""

from __future__ import annotations

import threading
import weakref
from pathlib import Path
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, Gtk  # noqa: E402

from . import db, operations, semantic, service  # noqa: E402
from . import diagnostics
from .special_tokens import CATEGORY_REF_RE, FILE_REF_RE


class ContentActionsMixin:
    """Content-page and reference actions for :class:`category_app.app.Window`."""

    def _show_blank(self) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_valign(Gtk.Align.CENTER)
        box.set_halign(Gtk.Align.CENTER)
        box.add_css_class("empty-state")
        icon = Gtk.Image.new_from_icon_name("folder-symbolic")
        icon.set_pixel_size(34)
        icon.add_css_class("empty-state-icon")
        box.append(icon)
        title = Gtk.Label(label="还没有打开内容")
        title.add_css_class("empty-state-title")
        box.append(title)
        hint = Gtk.Label(label="从左侧选择目录或文件，或直接新建一篇内容。")
        hint.add_css_class("empty-state-hint")
        hint.set_wrap(True)
        hint.set_max_width_chars(38)
        box.append(hint)
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        actions.set_halign(Gtk.Align.CENTER)
        new_file = Gtk.Button(label="新建文件")
        new_file.add_css_class("suggested-action")
        new_file.connect("clicked", lambda _b: self._new_file())
        add_dir = Gtk.Button(label="添加目录…")
        add_dir.connect("clicked", lambda _b: self._add_dir())
        actions.append(new_file)
        actions.append(add_dir)
        box.append(actions)
        self.stack.add_named(box, "blank")
        self.stack.set_visible_child_name("blank")


    def _unique_name(self) -> str:
        self._page_seq += 1
        return f"page-{self._page_seq}"


    def _entry_mime(self, entry: dict[str, Any]) -> str:
        mime = str(entry.get("mime") or "").strip()
        if mime:
            return mime
        try:
            return Gio.content_type_guess(str(entry.get("path", "")), None)[0] or ""
        except Exception:
            return ""


    def _quick_target_for_entry(self, entry: dict[str, Any]) -> str | None:
        path = entry.get("path")
        if not path:
            return None
        match = self.config.quick_opener_for(
            self._entry_mime(entry), Path(str(path)).suffix
        )
        return match.get("builtin") if match else None


    def _open_quick_entry(
        self,
        entry: dict[str, Any],
        *,
        history_origin: dict[str, Any] | None = None,
    ) -> bool:
        target = self._quick_target_for_entry(entry)
        if target is None:
            return False
        path = Path(entry["path"])
        if target == "multae":
            self._open_multae(path)
        elif target == "carpe":
            self._open_editor(path)
        elif target == "external":
            self._open_external(path, self._entry_mime(entry))
        else:
            return False
        if history_origin is not None and target in {"carpe", "multae"}:
            self._seed_quick_open_history(history_origin, target, path)
        return True

    def _seed_quick_open_history(
        self,
        origin: dict[str, Any],
        target: str,
        path: Path,
    ) -> None:
        """Put the graph page behind a freshly quick-opened editor tab."""
        tab = self.workspace.current()
        if tab is None:
            return
        resolved = str(path.expanduser().resolve(strict=False))
        if target == "carpe":
            if tab.get("editor_path") != resolved:
                return
            spec = {"kind": "editor", "path": resolved}
        else:
            if tab.get("multae_path") != resolved:
                return
            spec = {"kind": "multae", "path": resolved}
        history = tab.get("history") or []
        if not history:
            tab["history"] = [spec]
            tab["hindex"] = 0
            history = tab["history"]
        # A graph click replaces the untracked initial entry with the graph
        # origin plus the editor entry; history restored from disk already has
        # its own chain and is left untouched.
        if history == [spec]:
            tab["history"] = [dict(origin), spec]
            tab["hindex"] = 1
            self._refresh_tabbar()


    def _open_content_entry(self, entry: dict[str, Any], new_tab: bool) -> None:
        if entry.get("kind") == "vfile" or entry.get("registered"):
            spec: dict[str, Any] = {"kind": "file", "id": entry["file_id"]}
        else:
            spec = {"kind": "unregistered", "path": entry["path"], "title": entry["name"]}
        self._navigate_to(spec, new_tab)


    def open_entry(self, entry: dict[str, Any], new_tab: bool) -> None:
        if entry["is_dir"]:
            return
        # A configured quick opener makes a plain click land in Carpe/Multae
        # instead of the metadata page.  The context menu keeps the metadata
        # page and the external-program path reachable.
        if self._open_quick_entry(entry):
            return
        self._open_content_entry(entry, new_tab)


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


    def _title_entry(self, text: str, submit) -> Gtk.Entry:
        entry = Gtk.Entry(text=text or "")
        entry.set_width_chars(max(16, min(48, len(text or "") + 2)))
        entry.set_max_width_chars(60)
        entry.add_css_class("title-2")
        entry.set_tooltip_text("按回车或 Ctrl+S 提交")
        entry.connect("activate", lambda *_: submit())
        ctrl = Gtk.EventControllerKey()

        def on_key(_c, keyval, _code, state):
            if (state & Gdk.ModifierType.CONTROL_MASK) and keyval in (Gdk.KEY_s, Gdk.KEY_S):
                submit()
                return True
            return False

        ctrl.connect("key-pressed", on_key)
        entry.add_controller(ctrl)
        return entry


    def _info_entry(self, text: str, submit):
        # Notes are Markdown prose; use the auto-growing editor instead of a
        # single-line entry.  The widget also renders a preview below it.
        from .tag_note import TagNoteEditor

        widget = TagNoteEditor(
            text,
            submit,
            self.file_refs_for_text,
            lambda file_id: self._open_file(file_id),
            font_size=self.config.font_size,
            theme_mode=lambda: self.resolved_theme,
        )
        self._tag_note_editors.append(weakref.ref(widget))
        return widget


    def _tabs_referencing(self, kind: str, entity_id: int) -> int:
        count = 0
        for tab in self.workspace.tabs:
            if not (0 <= tab["hindex"] < len(tab["history"])):
                continue
            spec = tab["history"][tab["hindex"]]
            if spec.get("kind") == kind and int(spec.get("id", 0)) == entity_id:
                count += 1
        return count


    def _refresh_tab_titles(self) -> None:
        files: dict[int, str] = {}
        tags: dict[int, str] = {}
        with db.connect() as conn:
            for tab in self.workspace.tabs:
                if not (0 <= tab["hindex"] < len(tab["history"])):
                    continue
                spec = tab["history"][tab["hindex"]]
                kind = spec.get("kind")
                if kind == "file":
                    fid = int(spec["id"])
                    if fid not in files:
                        data = service.file_page(conn, fid)
                        files[fid] = (data["file"]["original_name"] if data else None) or f"文件 {fid}"
                    tab["title"] = files[fid]
                elif kind == "tag":
                    tid = int(spec["id"])
                    if tid not in tags:
                        tag = service.get_tag(conn, tid)
                        tags[tid] = tag["tag_name"] if tag else f"标签 {tid}"
                    tab["title"] = tags[tid]
        self._refresh_tabbar()


    def _reload_current(self) -> None:
        tab = self.workspace.current()
        if tab is None:
            return
        if not (0 <= tab["hindex"] < len(tab["history"])):
            return
        spec = tab["history"][tab["hindex"]]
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


    def _refresh_tag_vector(self, tag_id: int) -> None:
        if not semantic.status(self.config)["available"]:
            return

        def work():
            try:
                with db.connect() as conn:
                    tag = service.get_tag(conn, tag_id)
                if tag is not None:
                    semantic.update_tag(self.config, tag)
            except Exception as exc:
                diagnostics.report_exception(
                    "ContentActionsMixin._refresh_tag_vector.work", exc, level="warning"
                )

        threading.Thread(target=work, daemon=True).start()


    def _refresh_file_vector(self, file_id: int) -> None:
        if not semantic.status(self.config)["available"]:
            return

        def work():
            try:
                with db.connect() as conn:
                    data = service.file_page(conn, file_id)
                if data is not None:
                    semantic.update_file(self.config, data["file"])
            except Exception as exc:
                diagnostics.report_exception(
                    "ContentActionsMixin._refresh_file_vector.work", exc, level="warning"
                )

        threading.Thread(target=work, daemon=True).start()


    def _submit_file_rename(self, file_id: int, entry: Gtk.Entry) -> None:
        name = entry.get_text().strip()
        if not name:
            self._error("文件名不能为空")
            return
        with db.connect() as conn:
            data = service.file_page(conn, file_id)
            if data is None:
                self._error("文件不存在")
                return
            old = data["file"]["original_name"] or data["file"]["rel_path"]
            if name == old:
                self.status.set_text("名称未改动")
                return
            impact = service.rename_impact(conn, "file", file_id)
        tabs = self._tabs_referencing("file", file_id)
        total = sum(impact.values()) + tabs
        detail = (
            f"文件挂接 {impact['file_tag']} · "
            f"文件关系 {impact['file_rel_out'] + impact['file_rel_in']}"
            f"（出 {impact['file_rel_out']} / 入 {impact['file_rel_in']}） · "
            f"打开的标签页 {tabs}"
        )

        def apply():
            try:
                new_path = operations.rename_file_on_disk(file_id, name)
            except Exception as exc:
                self._error(f"重命名失败：{exc}")
                return
            self.status.set_text(f"文件已重命名为「{name}」")
            self._refresh_tab_titles()
            self._sync_open_multae_paths(file_id, new_path)
            self._reload_current()
            self._refresh_file_vector(file_id)

        if total == 0:
            apply()
            return
        self._confirm(
            "确认重命名文件",
            f"把「{old}」改为「{name}」，涉及 {total} 处改动：\n\n{detail}\n\n继续？",
            apply,
            yes="重命名",
        )


    def _sync_open_multae_paths(self, file_id: int, path: Path) -> None:
        for tab in list(self.workspace.tabs):
            page = tab.get("multae")
            if page is None or page.session.file_id != int(file_id):
                continue
            page.set_document_path(path)
            self._set_multae_tab_path(page, path)


    def _submit_tag_rename(self, tag_id: int, entry: Gtk.Entry) -> None:
        name = entry.get_text().strip()
        if not name:
            self._error("标签名不能为空")
            return
        with db.connect() as conn:
            data = service.tag_page(conn, tag_id)
            if data is None:
                self._error("标签不存在")
                return
            old = data["tag"]["tag_name"]
            if name == old:
                self.status.set_text("名称未改动")
                return
            impact = service.rename_impact(conn, "tag", tag_id)
        tabs = self._tabs_referencing("tag", tag_id)
        total = sum(impact.values()) + tabs
        detail = (
            f"文件挂接 {impact['file_tag']} · "
            f"标签关系 {impact['tag_rel_out'] + impact['tag_rel_in'] + impact['tag_rel_rel']}"
            f"（出 {impact['tag_rel_out']} / 入 {impact['tag_rel_in']} / 作关系 {impact['tag_rel_rel']}） · "
            f"文件关系作关系 {impact['file_rel_rel']} · 打开的标签页 {tabs}"
        )

        def apply():
            try:
                operations.rename_tag(tag_id, name)
            except Exception as exc:
                self._error(f"重命名失败：{exc}")
                return
            self.status.set_text(f"标签已重命名为「{name}」")
            self._refresh_tab_titles()
            self._reload_current()
            self._refresh_tag_vector(tag_id)

        if total == 0:
            apply()
            return
        self._confirm(
            "确认重命名标签",
            f"把「{old}」改为「{name}」，涉及 {total} 处改动：\n\n{detail}\n\n继续？",
            apply,
            yes="重命名",
        )


    def _submit_tag_info(self, tag_id: int, entry) -> None:
        info = entry.get_text().strip()
        try:
            operations.update_tag_info(tag_id, info or None)
        except Exception as exc:
            self._error(f"保存备注失败：{exc}")
            return
        self.status.set_text(
            "备注已保存，正在更新语义向量"
            if semantic.status(self.config)["available"]
            else "备注已保存"
        )
        self._refresh_tag_vector(tag_id)
        self._refresh_tab_titles()


    def file_id_for_path(self, path: Path | str) -> int | None:
        """Return the category.file id for a registered path, if any."""
        target = Path(path).expanduser().resolve(strict=False)
        try:
            with db.connect() as conn:
                for root, rel_path in self._registration_targets(target):
                    row = db.one(
                        conn,
                        "select file_id from category.file "
                        "where root_key = %s and rel_path = %s",
                        (str(root), rel_path),
                    )
                    if row is not None:
                        return int(row["file_id"])
        except Exception:
            return None
        return None


    def file_refs_for_text(
        self, text: str, *, exclude_file_id: int | None = None
    ) -> dict[int, tuple[str, str, int]]:
        """Resolve every ``{{file:N}}`` or ``{{category:N}}`` id in *text*."""
        ids = sorted(
            {
                int(m.group(1))
                for m in FILE_REF_RE.finditer(text or "")
            }
        )
        if exclude_file_id is not None:
            ids = [file_id for file_id in ids if file_id != int(exclude_file_id)]
        return self._file_refs_for_ids(ids)


    def category_refs_for_text(
        self, text: str, *, exclude_file_id: int | None = None
    ) -> dict[int, tuple[str, str, int]]:
        """Resolve only ``{{category:N}}`` ids, for the Multae reference pool."""
        ids = sorted(
            {
                int(m.group(1))
                for m in CATEGORY_REF_RE.finditer(text or "")
            }
        )
        if exclude_file_id is not None:
            ids = [file_id for file_id in ids if file_id != int(exclude_file_id)]
        return self._file_refs_for_ids(ids)


    def _file_refs_for_ids(
        self, ids: list[int]
    ) -> dict[int, tuple[str, str, int]]:
        if not ids:
            return {}
        refs: dict[int, tuple[str, str, int]] = {}
        try:
            with db.connect() as conn:
                rows = db.rows(
                    conn,
                    "select file_id, mime, root_key, rel_path, original_name "
                    "from category.file where file_id = any(%s)",
                    (ids,),
                )
        except Exception:
            return {}
        for row in rows:
            file_id = int(row["file_id"])
            path = Path(str(row["root_key"])) / str(row["rel_path"])
            try:
                size = path.stat().st_size
            except OSError:
                size = 0
            refs[file_id] = (
                str(row.get("original_name") or path.name),
                str(row.get("mime") or "application/octet-stream"),
                size,
            )
        return refs
