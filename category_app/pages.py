"""File and tag content pages.

These pages still use the window's small UI helpers (``_section_label``,
``_run``, ...), but their layout and actions live here instead of in the
already crowded window module.  A later plugin page API can use the same
direction without importing the whole application window.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

from . import actions, db, operations, service  # noqa: E402
from .page_side import PageSide  # noqa: E402
from .webview_lifecycle import cleanup_widget_tree  # noqa: E402


class PagesMixin:
    """Content-page builders for files and tags."""

    def _file_page(self, file_id: int) -> Gtk.Widget | tuple[Gtk.Widget, PageSide]:
        with db.connect() as conn:
            data = service.file_page(conn, file_id)
        if data is None:
            return self._plain_page("文件不存在", [f"file_id = {file_id}"])
        f = data["file"]
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_start(16)
        box.set_margin_end(16)
        box.set_margin_top(14)
        name_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        name_entry = None

        def submit_name():
            if name_entry is not None:
                self._submit_file_rename(file_id, name_entry)

        name_entry = self._title_entry(f["original_name"] or "", submit_name)
        name_row.append(name_entry)
        hint = Gtk.Label(label="回车 / Ctrl+S 保存", xalign=0)
        hint.add_css_class("dim-label")
        name_row.append(hint)
        box.append(name_row)
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        path = Path(f["root_key"]) / f["rel_path"]
        copy_id_btn = Gtk.Button(label="复制 ID")
        copy_id_btn.set_tooltip_text(
            f"复制 file_id {file_id}，可用于 {{{{category:{file_id}}}}}"
        )
        copy_id_btn.connect("clicked", lambda _b, fid=file_id: self._copy(str(fid)))
        top.append(copy_id_btn)
        open_btn = Gtk.Button(label="用外部程序打开")
        open_btn.set_halign(Gtk.Align.START)
        open_btn.connect("clicked", lambda _b, p=path, m=f["mime"]: self._open_external(p, m))
        top.append(open_btn)
        if path.suffix.lower() == ".multae" or (f["mime"] or "") == "application/x-multae":
            multae_btn = Gtk.Button(label="打开 .multae")
            multae_btn.add_css_class("suggested-action")
            multae_btn.set_tooltip_text("在内置多模态查看/编辑标签页中打开")
            multae_btn.connect("clicked", lambda _b, p=path: self._open_multae(p))
            top.append(multae_btn)
        if (f["mime"] or "").startswith("text/") or path.suffix.lower() in (".md", ".markdown"):
            edit_btn = Gtk.Button(label="编辑")
            edit_btn.set_tooltip_text("在内置 Markdown 编辑器中打开")
            edit_btn.connect("clicked", lambda _b, p=path: self._open_editor(p))
            top.append(edit_btn)
        if self._can_convert_to_multae(path, f["mime"]):
            entry = {
                "file_id": file_id,
                "name": f["original_name"] or f["rel_path"],
                "path": str(path),
            }
            convert_btn = Gtk.Button(label="转换为 .multae")
            convert_btn.set_tooltip_text("读取文本并生成 .multae，完成后删除原文件")
            convert_btn.connect(
                "clicked",
                lambda _b, item=entry: self._convert_to_multae(
                    item, keep_original=False
                ),
            )
            top.append(convert_btn)
            generate_btn = Gtk.Button(label="生成 .multae")
            generate_btn.set_tooltip_text("读取文本并生成 .multae，同时保留原文件")
            generate_btn.connect(
                "clicked",
                lambda _b, item=entry: self._convert_to_multae(
                    item, keep_original=True
                ),
            )
            top.append(generate_btn)
        box.append(top)
        meta = Gtk.Label(
            label=f"{f['rel_path']} · {f['mime'] or '未知类型'} · id {f['file_id']}",
            xalign=0,
        )
        meta.add_css_class("dim-label")
        meta.set_wrap(True)
        meta.set_tooltip_text("右键复制 ID 或路径")
        box.append(meta)
        # Anywhere on the content page should offer the id/path copy menu,
        # not only the two header rows.
        self._attach_file_page_menu(box, file_id, path)

        return box, self._file_page_side(file_id, data)

    def _file_page_side(
        self, file_id: int, data: dict[str, Any] | None = None
    ) -> PageSide | None:
        """Build the right-hand detail side for one file_id."""
        if data is None:
            with db.connect() as conn:
                data = service.file_page(conn, file_id)
        if data is None:
            return None

        def build_file_side() -> Gtk.Widget:
            return self._file_side(data)

        def update_file_side(widget: Gtk.Widget) -> None:
            with db.connect() as conn:
                latest = service.file_page(conn, file_id)
            if latest is not None:
                self._fill_file_side(widget, latest)

        return PageSide(f"file:{file_id}", build_file_side, update_file_side)

    def _tag_page(self, tag_id: int) -> Gtk.Widget | tuple[Gtk.Widget, PageSide]:
        with db.connect() as conn:
            data = service.tag_page(conn, tag_id)
        if data is None:
            return self._plain_page("标签不存在", [f"tag_id = {tag_id}"])
        t = data["tag"]
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_start(16)
        box.set_margin_end(16)
        box.set_margin_top(14)
        name_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        name_entry = None

        def submit_name():
            if name_entry is not None:
                self._submit_tag_rename(tag_id, name_entry)

        name_entry = self._title_entry(t["tag_name"], submit_name)
        name_row.append(name_entry)
        hint = Gtk.Label(label="回车 / Ctrl+S 保存", xalign=0)
        hint.add_css_class("dim-label")
        name_row.append(hint)
        box.append(name_row)
        info_entry = None

        def submit_info():
            if info_entry is not None:
                self._submit_tag_info(tag_id, info_entry)

        info_entry = self._info_entry(t["tag_info"] or "", submit_info)
        box.append(info_entry)

        files_head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        files_head.append(self._section_label(f"文件（{len(data['files'])}）"))
        add_file_btn = Gtk.Button(icon_name="list-add-symbolic")
        add_file_btn.add_css_class("flat")
        add_file_btn.set_tooltip_text("添加文件")
        files_head.append(add_file_btn)
        box.append(files_head)
        if data["files"]:
            for f in data["files"]:
                file_name = f["original_name"] or f["rel_path"]
                btn = Gtk.Button(label=file_name)
                btn.add_css_class("flat")
                btn.set_halign(Gtk.Align.START)
                btn.set_tooltip_text("右键可移除标签关联")
                btn.connect("clicked", lambda _b, fid=f["file_id"]: self._open_file(fid))
                self._attach_detail_menu(
                    btn,
                    [
                        ("打开文件", lambda fid=f["file_id"]: self._open_file(fid)),
                        (
                            "移除标签关联",
                            lambda fid=f["file_id"], name=file_name: self._confirm(
                                "移除标签关联",
                                f"从标签移除文件「{name}」？",
                                lambda: self._run_operation(
                                    lambda: operations.remove_file_tag(int(fid), tag_id),
                                    success=f"已移除文件：{name}",
                                ),
                            ),
                        ),
                    ],
                )
                box.append(btn)
        else:
            box.append(self._dim("没有文件"))

        add_file_area = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        add_file_area.set_visible(False)
        file_field = self._candidate_entry("file", "搜索要添加的文件…")
        file_field.set_hexpand(True)
        file_confirm = Gtk.Button(label="添加")
        file_confirm.set_valign(Gtk.Align.START)
        file_confirm.set_tooltip_text("添加")
        file_confirm.add_css_class("suggested-action")
        file_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        file_row.append(file_field)
        file_row.append(file_confirm)
        add_file_area.append(file_row)
        box.append(add_file_area)

        def toggle_file_add(*_args):
            add_file_area.set_visible(not add_file_area.get_visible())
            if add_file_area.get_visible():
                file_field._entry.grab_focus()

        def add_file(*_args):
            try:
                file_id = self._pick_file(file_field)
                if any(int(f["file_id"]) == int(file_id) for f in data["files"]):
                    self.status.set_text("该文件已经在标签中")
                    return
                file_name = file_field._entry.get_text().strip()
            except actions.ActionError as exc:
                self.status.set_text(str(exc))
                return

            if self._run_operation(
                lambda: operations.add_file_tag(file_id, tag_id),
                success=f"已添加文件：{file_name}",
            ):
                self._reload_tag_view(tag_id)
                self.status.set_text(f"已添加文件：{file_name}")

        add_file_btn.connect("clicked", toggle_file_add)
        file_confirm.connect("clicked", add_file)
        file_field._entry.connect("activate", add_file)

        def build_tag_side() -> Gtk.Widget:
            return self._tag_side(data)

        def update_tag_side(widget: Gtk.Widget) -> None:
            with db.connect() as conn:
                latest = service.tag_page(conn, tag_id)
            if latest is not None:
                self._fill_tag_side(widget, latest)

        # The note preview grows to its full rendered height.  Scrolling must
        # happen here, at the page level, not inside the small preview widget.
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)
        scroller.set_child(box)
        return scroller, PageSide(f"tag:{tag_id}", build_tag_side, update_tag_side)

    def _append_file_tags(self, box: Gtk.Widget, data: dict[str, Any]) -> None:
        """Show and edit a file's tags in the right-hand detail pane."""
        file_id = int(data["file"]["file_id"])
        tags = data.get("tags") or []
        tags_head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        tags_head.append(self._section_label(f"标签（{len(tags)}）"))
        add_tag_btn = Gtk.Button(icon_name="list-add-symbolic")
        add_tag_btn.add_css_class("flat")
        add_tag_btn.set_tooltip_text("添加标签")
        tags_head.append(add_tag_btn)
        box.append(tags_head)

        if tags:
            flow = Gtk.FlowBox()
            flow.set_selection_mode(Gtk.SelectionMode.NONE)
            flow.set_max_children_per_line(3)
            flow.set_row_spacing(4)
            flow.set_column_spacing(4)
            for tag in tags:
                btn = Gtk.Button(label=tag["tag_name"])
                btn.add_css_class("chip")
                btn.add_css_class("flat")
                btn.set_halign(Gtk.Align.START)
                btn.set_valign(Gtk.Align.CENTER)
                btn.set_tooltip_text(f"{tag['tag_name']}（右键可删除标签关联）")
                btn.connect("clicked", lambda _b, t=tag["tag_id"]: self._open_tag(t))
                self._attach_detail_menu(
                    btn,
                    [
                        ("打开标签", lambda t=tag["tag_id"]: self._open_tag(t)),
                        (
                            "删除标签关联",
                            lambda t=tag: self._confirm(
                                "删除标签关联",
                                f"从文件移除标签「{t['tag_name']}」？",
                                lambda: self._run_operation(
                                    lambda: operations.remove_file_tag(
                                        file_id, int(t["tag_id"])
                                    ),
                                    success=f"已移除标签：{t['tag_name']}",
                                ),
                            ),
                        ),
                    ],
                )
                flow.append(btn)
            box.append(flow)
        else:
            box.append(self._dim("没有标签"))

        add_tag_area = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        add_tag_area.set_visible(False)
        tag_field = self._candidate_entry("tag", "搜索要添加的标签…")
        tag_field.set_hexpand(True)
        tag_confirm = Gtk.Button(label="添加")
        tag_confirm.set_valign(Gtk.Align.START)
        tag_confirm.set_tooltip_text("添加")
        tag_confirm.add_css_class("suggested-action")
        tag_create = Gtk.Button(label="创建")
        tag_create.set_valign(Gtk.Align.START)
        tag_create.set_tooltip_text("按输入内容新建标签并添加")
        tag_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        tag_row.append(tag_field)
        tag_row.append(tag_confirm)
        tag_row.append(tag_create)
        add_tag_area.append(tag_row)
        box.append(add_tag_area)

        def toggle_tag_add(*_args):
            add_tag_area.set_visible(not add_tag_area.get_visible())
            if add_tag_area.get_visible():
                tag_field._entry.grab_focus()

        def add_tag(*_args):
            chosen = getattr(tag_field._entry, "_sel", None)
            if chosen is not None and any(
                int(tag["tag_id"]) == int(chosen[0]) for tag in tags
            ):
                self.status.set_text("该标签已经在文件中")
                return
            try:
                tag_id = self._pick_tag(tag_field)
                tag_name = tag_field._entry.get_text().strip()
            except actions.ActionError as exc:
                self.status.set_text(str(exc))
                return
            if self._run_operation(
                lambda: operations.add_file_tag(file_id, tag_id),
                success=f"已添加标签：{tag_name}",
            ):
                self._refresh_right_detail()

        def create_tag(*_args):
            name = tag_field._entry.get_text().strip()
            if not name:
                self.status.set_text("请输入要创建的标签名")
                return
            if any(
                str(tag["tag_name"]).casefold() == name.casefold()
                for tag in tags
            ):
                self.status.set_text("该标签已经在文件中")
                return
            created = False

            def operation() -> None:
                nonlocal created
                _, created = operations.add_file_tag_named(file_id, name)

            if self._run_operation(operation, success=f"已添加标签：{name}"):
                if created:
                    self.status.set_text(f"已新建并添加标签：{name}")
                self._refresh_right_detail()

        add_tag_btn.connect("clicked", toggle_tag_add)
        tag_confirm.connect("clicked", add_tag)
        tag_create.connect("clicked", create_tag)
        tag_field._entry.connect("activate", add_tag)

    def _file_side(self, data: dict[str, Any]) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_start(10)
        box.set_margin_end(10)
        box.set_margin_top(8)
        box.set_margin_bottom(10)
        self._fill_file_side(box, data)
        return box

    def _fill_file_side(self, box: Gtk.Widget, data: dict[str, Any]) -> None:
        self._clear_side_box(box)
        f = data["file"]
        file_id = int(f["file_id"])
        self_name = f["original_name"] or f["rel_path"]
        self._append_file_tags(box, data)
        self._append_edges(
            box, "出边", data["edges_out"], kind="file",
            self_id=file_id,
            self_name=self_name,
            outgoing=True,
            on_add=lambda: self._quick_relation_dialog("file", file_id, outgoing=True, source_kind="file"),
        )
        self._append_edges(
            box, "入边", data["edges_in"], kind="file",
            self_id=file_id,
            self_name=self_name,
            outgoing=False,
            on_add=lambda: self._quick_relation_dialog("file", file_id, outgoing=False, source_kind="file"),
        )

    def _tag_side(self, data: dict[str, Any]) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_start(10)
        box.set_margin_end(10)
        box.set_margin_top(8)
        box.set_margin_bottom(10)
        self._fill_tag_side(box, data)
        return box

    def _fill_tag_side(self, box: Gtk.Widget, data: dict[str, Any]) -> None:
        self._clear_side_box(box)
        t = data["tag"]
        tag_id = int(t["tag_id"])
        self._append_edges(
            box, "出边", data["edges_out"], kind="tag",
            self_id=tag_id, self_name=t["tag_name"], outgoing=True,
            on_add=lambda: self._quick_relation_dialog("tag", tag_id, outgoing=True, source_kind="tag"),
        )
        self._append_edges(
            box, "入边", data["edges_in"], kind="tag",
            self_id=tag_id, self_name=t["tag_name"], outgoing=False,
            on_add=lambda: self._quick_relation_dialog("tag", tag_id, outgoing=False, source_kind="tag"),
        )
        self._relation_type_section(
            box, "作为关系：标签 → 标签", data.get("rel_tag_edges", []), "tag",
            rel_name=t["tag_name"],
            rel_id=tag_id,
            on_add=lambda: self._relation_instance_dialog("tag", tag_id),
        )
        self._relation_type_section(
            box, "作为关系：文件 → 文件", data.get("rel_file_edges", []), "file",
            rel_name=t["tag_name"],
            rel_id=tag_id,
            on_add=lambda: self._relation_instance_dialog("file", tag_id),
        )

    @staticmethod
    def _clear_side_box(box: Gtk.Widget) -> None:
        child = box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            cleanup_widget_tree(child)
            box.remove(child)
            child = nxt

