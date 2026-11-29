"""Import dialog for PDFs and future document importers."""

from __future__ import annotations

import threading
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk, Pango  # noqa: E402

from . import import_service, service  # noqa: E402


class ImportMixin:
    """The window-side import workflow: choose, configure, run, open."""

    def _import_dialog(self) -> None:
        existing = getattr(self, "_import_window", None)
        if existing is not None:
            existing.present()
            return

        win = Gtk.Window(transient_for=self, modal=True, title="导入文件")
        win.set_default_size(560, -1)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(14); box.set_margin_bottom(14)
        box.set_margin_start(14); box.set_margin_end(14)

        source_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        source = Gtk.Entry()
        source.set_hexpand(True)
        source.set_placeholder_text("选择或输入 PDF 路径")
        choose = Gtk.Button(label="选择…")
        choose.connect("clicked", self._pick_import_source)
        source_row.append(source)
        source_row.append(choose)
        box.append(self._import_caption("源文件"))
        box.append(source_row)

        template = Gtk.DropDown.new_from_strings(
            [item.label for item in import_service.PDF_TEMPLATES]
        )
        template.set_hexpand(True)
        box.append(self._import_caption("模板"))
        box.append(template)
        template_hint = Gtk.Label(xalign=0, wrap=True)
        template_hint.add_css_class("dim-label")
        box.append(template_hint)

        images = Gtk.CheckButton(label="提取图片（图表、插图）")
        box.append(images)

        output = Gtk.Entry()
        output.set_placeholder_text("paper.multae")
        box.append(self._import_caption("输出文件名（保存到受管 file/ 根）"))
        box.append(output)
        output_path = Gtk.Label(xalign=0)
        output_path.add_css_class("dim-label")
        output_path.set_ellipsize(Pango.EllipsizeMode.END)
        box.append(output_path)

        tags = Gtk.Entry()
        tags.set_placeholder_text("可选，逗号分隔")
        box.append(self._import_caption("附加标签"))
        box.append(tags)

        hint = Gtk.Label(
            label="PDF 文字由 pdftotext 提取；扫描版 PDF 需要先 OCR。",
            xalign=0,
            wrap=True,
        )
        hint.add_css_class("dim-label")
        box.append(hint)

        status = Gtk.Label(xalign=0, wrap=True)
        status.set_visible(False)
        box.append(status)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label="取消")
        cancel.connect("clicked", lambda _b: win.close())
        run = Gtk.Button(label="导入")
        run.add_css_class("suggested-action")
        run.connect("clicked", self._start_import)
        buttons.append(cancel)
        buttons.append(run)
        box.append(buttons)
        win.set_child(box)

        self._import_window = win
        self._import_source = source
        self._import_template = template
        self._import_template_hint = template_hint
        self._import_images = images
        self._import_output = output
        self._import_output_path = output_path
        self._import_tags = tags
        self._import_status = status
        self._import_run = run
        self._import_cancel = cancel
        self._importing = False
        self._import_output_custom = False
        self._import_output_syncing = False
        self._import_template_index = 0

        source.connect("changed", self._on_import_source_changed)
        template.connect("notify::selected", self._on_import_template_changed)
        output.connect("changed", self._on_import_output_changed)
        win.connect("close-request", self._on_import_close_requested)

        self._on_import_template_changed()
        self._on_import_source_changed()
        win.present()
        source.grab_focus()

    @staticmethod
    def _import_caption(text: str) -> Gtk.Label:
        label = Gtk.Label(label=text, xalign=0)
        label.add_css_class("caption")
        return label

    def _pick_import_source(self, _button=None) -> None:
        dialog = Gtk.FileDialog(title="选择要导入的 PDF")
        dialog.open(self.get_root(), None, self._on_import_source_chosen)

    def _on_import_source_chosen(self, dialog, result) -> None:
        try:
            selected = dialog.open_finish(result)
        except GLib.Error:
            return
        if selected is None:
            return
        path = selected.get_path()
        if not path:
            self._import_error("无法读取所选文件路径")
            return
        self._import_output_custom = False
        self._import_source.set_text(path)

    def _on_import_source_changed(self, *_args) -> None:
        if not hasattr(self, "_import_source"):
            return
        text = self._import_source.get_text().strip()
        if text and not self._import_output_custom:
            self._import_output_syncing = True
            try:
                self._import_output.set_text(import_service.default_output_name(text))
            finally:
                self._import_output_syncing = False
        self._refresh_import_output_path()

    def _on_import_template_changed(self, *_args) -> None:
        if not hasattr(self, "_import_template"):
            return
        index = int(self._import_template.get_selected())
        if index < 0 or index >= len(import_service.PDF_TEMPLATES):
            return
        self._import_template_index = index
        chosen = import_service.PDF_TEMPLATES[index]
        self._import_template_hint.set_text(chosen.description)
        self._import_images.set_active(chosen.include_images)

    def _on_import_output_changed(self, *_args) -> None:
        if not hasattr(self, "_import_output") or self._import_output_syncing:
            return
        self._import_output_custom = True
        self._refresh_import_output_path()

    def _refresh_import_output_path(self) -> None:
        if not hasattr(self, "_import_output_path"):
            return
        name = self._import_output.get_text().strip()
        if not name:
            self._import_output_path.set_text("选择源文件后自动填写输出名")
            return
        try:
            path = import_service.resolve_output(name)
        except import_service.ImportServiceError as exc:
            self._import_output_path.set_text(str(exc))
            return
        self._import_output_path.set_text(f"保存到：{path}")

    def _import_error(self, message: str) -> None:
        if not hasattr(self, "_import_status"):
            return
        self._import_status.set_text(message)
        self._import_status.add_css_class("error")
        self._import_status.set_visible(True)

    def _clear_import_error(self) -> None:
        if not hasattr(self, "_import_status"):
            return
        self._import_status.remove_css_class("error")
        self._import_status.set_visible(False)

    def _start_import(self, _button=None) -> None:
        if getattr(self, "_importing", False):
            return
        self._clear_import_error()
        source_text = self._import_source.get_text().strip()
        if not source_text:
            self._import_error("请选择要导入的 PDF")
            return
        source = Path(source_text).expanduser()
        if not source.is_file():
            self._import_error(f"文件不存在：{source}")
            return
        if not import_service.is_pdf(source):
            self._import_error(f"不是 PDF 文件：{source}")
            return
        try:
            output = import_service.resolve_output(self._import_output.get_text())
        except import_service.ImportServiceError as exc:
            self._import_error(str(exc))
            return
        if output.exists():
            self._import_error(f"输出文件已存在：{output.name}")
            return

        index = int(self._import_template.get_selected())
        if index < 0 or index >= len(import_service.PDF_TEMPLATES):
            self._import_error("请选择导入模板")
            return
        template = import_service.PDF_TEMPLATES[index]
        tag_names = tuple(
            part.strip() for part in self._import_tags.get_text().split(",") if part.strip()
        )
        include_images = self._import_images.get_active()
        template_key = template.key
        output_name = output.name

        self._importing = True
        self._import_run.set_sensitive(False)
        self._import_cancel.set_sensitive(False)
        self._import_source.set_sensitive(False)
        self._import_template.set_sensitive(False)
        self._import_images.set_sensitive(False)
        self._import_output.set_sensitive(False)
        self._import_tags.set_sensitive(False)
        self._import_status.set_text("正在转换 PDF…")
        self._import_status.remove_css_class("error")
        self._import_status.set_visible(True)

        def worker() -> None:
            try:
                result = import_service.import_pdf(
                    source,
                    template=template_key,
                    output_name=output_name,
                    include_images=include_images,
                    tag_names=tag_names,
                    managed_root=service.MANAGED_ROOT,
                )
            except Exception as exc:
                GLib.idle_add(self._on_import_failed, str(exc))
            else:
                GLib.idle_add(self._on_import_finished, result)

        threading.Thread(target=worker, daemon=True).start()

    def _on_import_failed(self, message: str) -> bool:
        self._importing = False
        for widget in (
            getattr(self, "_import_run", None),
            getattr(self, "_import_cancel", None),
            getattr(self, "_import_source", None),
            getattr(self, "_import_template", None),
            getattr(self, "_import_images", None),
            getattr(self, "_import_output", None),
            getattr(self, "_import_tags", None),
        ):
            if widget is not None:
                widget.set_sensitive(True)
        self._import_error(message)
        return False

    def _on_import_finished(self, result: import_service.ImportResult) -> bool:
        self._importing = False
        win = getattr(self, "_import_window", None)
        self._import_window = None
        if win is not None:
            win.close()
        self._switch_left("dir")
        self.refresh()
        self._open_multae(result.output)
        images = f"，{result.images} 张图片" if result.images else ""
        self.status.set_text(
            f"已导入：{result.output.name}（{result.pages} 页{images}）"
        )
        return False

    def _on_import_close_requested(self, _win) -> bool:
        if getattr(self, "_importing", False):
            return True
        self._import_window = None
        return False
