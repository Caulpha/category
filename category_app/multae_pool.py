"""Multae 资源池：正文 token、媒体池与 category 引用的界面层。

从 ``multae_view.py`` 拆出的资源池 mixin。它仍然通过 ``self`` 访问文档
会话和 GTK 控件，但不拥有保存、读取或代理逻辑。
"""

from __future__ import annotations

import os
import re

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("WebKit", "6.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango, WebKit  # noqa: E402

from .multae_media import (  # noqa: E402
    _CategoryItem,
    _MediaSource,
    _PoolItem,
    _human_size,
    _kind_label,
)
from . import diagnostics


class MultaePoolMixin:
    """Resource-pool half of :class:`MultaeView`."""

    def _build_pool_panel(self) -> Gtk.Widget:
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        panel.add_css_class("multae-pool")
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._pool_toggle = Gtk.ToggleButton(label="▸ 资源池 · 空")
        self._pool_toggle.add_css_class("flat")
        self._pool_toggle.add_css_class("multae-pool-toggle")
        self._pool_toggle.set_tooltip_text("展开资源池")
        self._pool_toggle.connect("toggled", self._on_pool_toggled)
        head.append(self._pool_toggle)
        self._pool_hint = self._dim("点击媒体插入 token")
        head.append(self._pool_hint)
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        head.append(spacer)
        self._pool_add_buttons = []
        for kind, text in (("image", "+ 图片"), ("video", "+ 视频"), ("file", "+ 文件")):
            button = Gtk.Button(label=text)
            button.connect("clicked", lambda _b, k=kind: self._choose_media(k))
            head.append(button)
            self._pool_add_buttons.append(button)
        panel.append(head)

        self._pool_body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self._pool_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self._pool_box.add_css_class("multae-pool-items")
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        scroller.set_child(self._pool_box)
        scroller.set_min_content_height(92)
        self._pool_body.append(scroller)

        backup_head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        backup_head.add_css_class("multae-editor-head")
        backup_label = Gtk.Label(label="备用资源池", xalign=0)
        backup_label.add_css_class("multae-title")
        backup_head.append(backup_label)
        backup_head.append(
            self._dim("手动移入；仅本次会话有效，不写入 .multae")
        )
        self._pool_body.append(backup_head)
        self._backup_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self._backup_box.add_css_class("multae-pool-items")
        backup_scroller = Gtk.ScrolledWindow()
        backup_scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        backup_scroller.set_child(self._backup_box)
        backup_scroller.set_min_content_height(76)
        self._pool_body.append(backup_scroller)
        panel.append(self._pool_body)
        self._pool_expanded = False
        self._apply_pool_expanded()
        return panel


    def _on_pool_toggled(self, button: Gtk.ToggleButton) -> None:
        self._pool_expanded = bool(button.get_active())
        self._apply_pool_expanded()


    def _set_pool_expanded(self, expanded: bool) -> None:
        expanded = bool(expanded)
        if self._pool_toggle is not None and self._pool_toggle.get_active() != expanded:
            self._pool_toggle.set_active(expanded)
        else:
            self._pool_expanded = expanded
            self._apply_pool_expanded()


    def _apply_pool_expanded(self) -> None:
        if self._pool_body is not None:
            self._pool_body.set_visible(self._pool_expanded)
        if self._pool_hint is not None:
            self._pool_hint.set_visible(self._pool_expanded)
        for button in self._pool_add_buttons:
            button.set_visible(self._pool_expanded)
        if self._pool_toggle is not None:
            self._pool_toggle.set_tooltip_text(
                "收起资源池" if self._pool_expanded else "展开资源池"
            )
        self._update_pool_header()


    def _update_pool_header(self) -> None:
        if self._pool_toggle is None:
            return
        main = sum(1 for item in self._pool.values() if not item.backup)
        main += sum(1 for item in self._category_pool.values() if not item.backup)
        backup = sum(1 for item in self._pool.values() if item.backup)
        backup += sum(1 for item in self._category_pool.values() if item.backup)
        text = "资源池"
        text += f" · {main} 项" if main else " · 空"
        if backup:
            text += f" · 备用 {backup}"
        arrow = "▾" if self._pool_expanded else "▸"
        self._pool_toggle.set_label(f"{arrow} {text}")


    def _dispose_pool(self) -> None:
        for item in self._pool.values():
            item.close()
        self._pool = {}
        self._category_pool = {}
        self._category_refs = ()


    def _sync_category_pool(self, text: str | None = None) -> bool:
        """Keep session category references in sync with the body.

        New ``{{category:id}}`` tokens get a pool card; a token typed for an
        item parked in the backup pool promotes it back.  Removing a token
        deliberately leaves the card in place until the next save.
        """
        if text is None:
            if self._source_buffer is None:
                return False
            text = self._source_buffer.get_text(
                self._source_buffer.get_start_iter(),
                self._source_buffer.get_end_iter(),
                True,
            )
        ids = [
            file_id
            for file_id in self._referenced_category_ids(text)
            if self.session.file_id is None or file_id != self.session.file_id
        ]
        if tuple(ids) == self._category_refs and all(
            file_id in self._category_pool for file_id in ids
        ):
            return False
        refs: dict[int, tuple[str, str, int]] = {}
        if ids:
            resolver = getattr(self.app, "category_refs_for_text", None)
            if resolver is not None:
                try:
                    refs = resolver(text, exclude_file_id=self.session.file_id)
                except TypeError:
                    refs = resolver(text)
                except Exception:
                    refs = {}
        changed = tuple(ids) != self._category_refs
        for file_id in ids:
            ref = refs.get(file_id)
            title = ref[0] if ref is not None else f"文件 #{file_id}"
            mime = ref[1] if ref is not None else ""
            size = ref[2] if ref is not None else 0
            item = self._category_pool.get(file_id)
            if item is None:
                self._category_pool[file_id] = _CategoryItem(
                    file_id, title, mime, size
                )
                changed = True
            else:
                if item.backup:
                    item.backup = False
                    changed = True
                if (item.title, item.mime, item.size) != (title, mime, size):
                    item.title, item.mime, item.size = title, mime, size
                    changed = True
        self._category_refs = tuple(ids)
        return changed


    def _pool_signature(self, *, main_only: bool = False) -> tuple:
        ids = self._referenced_ids() if main_only else sorted(self._pool)
        return tuple(
            (
                self._pool[media_id].media_id,
                self._pool[media_id].mime,
                self._pool[media_id].title,
                self._pool[media_id].role,
                self._pool[media_id].meta,
                self._pool[media_id].size,
            )
            for media_id in ids
            if media_id in self._pool
        )


    def _append_media(self, data: bytes, mime: str, title: str = "") -> int | None:
        return self._add_media_from_bytes(data, mime, title)


    def _add_media_from_bytes(self, data: bytes, mime: str, title: str = "") -> int | None:
        if self._source_buffer is None:
            return None
        if not data:
            self._set_status("媒体为空")
            return None
        media_id = self._next_media_id
        self._next_media_id += 1
        self._pool[media_id] = _PoolItem(
            media_id, data, mime, title or _kind_label(mime), "cover"
        )
        self._rebuild_pool()
        self._insert_media_token(media_id)
        self._update_dirty()
        self._schedule_proxy_jobs()
        self._schedule_preview()
        return media_id


    def _insert_media_token(self, media_id: int) -> None:
        if self._source_buffer is None or media_id not in self._pool:
            return
        item = self._pool[media_id]
        if item.backup:
            item.backup = False
            self._rebuild_pool()
        if not self._editor_expanded:
            self._toggle_editor_expanded()
        self._source_buffer.insert_at_cursor("{{multae:" + str(media_id) + "}}")
        if self._text_view is not None:
            self._text_view.grab_focus()
        self._set_status(f"已插入资源 #{media_id}")


    def _fork_media_from_pool(self, media_id: int) -> None:
        """Create an independent copy of a pool item (same bytes, own layout)."""
        item = self._pool.get(media_id)
        if item is None:
            return
        new_id = self._next_media_id
        self._next_media_id += 1
        source = None
        if item.source is not None:
            source = _MediaSource(
                os.dup(item.source.fd), item.source.offset, item.source.length
            )
        self._pool[new_id] = _PoolItem(
            new_id,
            item.data,
            item.mime,
            item.title,
            item.role,
            item.meta,
            source,
            item.proxy_path,
            item.proxy_key,
        )
        self._rebuild_pool()
        self._insert_media_token(new_id)
        self._update_dirty()
        self._schedule_preview()
        self._set_status(f"已创建独立副本 #{new_id}；可分别调整尺寸")


    def _has_media_token(self, media_id: int) -> bool:
        if self._source_buffer is None:
            return False
        text = self._source_buffer.get_text(
            self._source_buffer.get_start_iter(),
            self._source_buffer.get_end_iter(),
            True,
        )
        return any(found == media_id for _match, found, _suffix in self._tokens(text))


    def _move_media_to_backup(self, media_id: int) -> None:
        item = self._pool.get(media_id)
        if item is None or item.backup:
            return
        if self._has_media_token(media_id):
            self._set_status(f"资源 #{media_id} 仍在正文中引用；先删除引用再移入备用池")
            return
        item.backup = True
        self._rebuild_pool()
        self._update_dirty()
        self._set_status(f"资源 #{media_id} 已移入备用资源池")


    def _restore_media_from_backup(self, media_id: int) -> None:
        item = self._pool.get(media_id)
        if item is None or not item.backup:
            return
        item.backup = False
        self._rebuild_pool()
        self._update_dirty()
        self._set_status(f"资源 #{media_id} 已移回资源池")


    def _remove_media_from_pool(self, media_id: int) -> None:
        if media_id not in self._pool:
            return
        item = self._pool.pop(media_id, None)
        if item is not None:
            item.close()
        self._rebuild_pool()
        self._refresh_highlights()
        self._update_dirty()
        self._schedule_preview()
        self._set_status(f"已从资源池移除 #{media_id}；正文 token 现在为非法")


    def _category_token_present(self, file_id: int) -> bool:
        if self._source_buffer is None:
            return False
        text = self._source_buffer.get_text(
            self._source_buffer.get_start_iter(),
            self._source_buffer.get_end_iter(),
            True,
        )
        return file_id in self._referenced_category_ids(text)


    def _insert_category_token(self, file_id: int) -> None:
        if self._source_buffer is None or file_id not in self._category_pool:
            return
        if self.session.file_id is not None and file_id == self.session.file_id:
            self._set_status("不能引用当前 .multae 自身")
            return
        item = self._category_pool[file_id]
        if item.backup:
            item.backup = False
            self._rebuild_pool()
        if not self._editor_expanded:
            self._toggle_editor_expanded()
        self._source_buffer.insert_at_cursor("{{category:" + str(file_id) + "}}")
        if self._text_view is not None:
            self._text_view.grab_focus()
        self._set_status(f"已插入文件引用 #{file_id}")


    def _move_category_to_backup(self, file_id: int) -> None:
        item = self._category_pool.get(file_id)
        if item is None or item.backup:
            return
        if self._category_token_present(file_id):
            self._set_status(f"文件引用 #{file_id} 仍在正文中；先删除引用再移入备用池")
            return
        item.backup = True
        self._rebuild_pool()
        self._update_dirty()
        self._set_status(f"文件引用 #{file_id} 已移入备用资源池")


    def _restore_category_from_backup(self, file_id: int) -> None:
        item = self._category_pool.get(file_id)
        if item is None or not item.backup:
            return
        item.backup = False
        self._rebuild_pool()
        self._update_dirty()
        self._set_status(f"文件引用 #{file_id} 已移回资源池")


    def _remove_category_from_pool(self, file_id: int) -> None:
        if file_id not in self._category_pool:
            return
        del self._category_pool[file_id]
        self._rebuild_pool()
        self._refresh_highlights()
        self._update_dirty()
        self._schedule_preview()
        self._set_status(
            f"已从资源池移除文件引用 #{file_id}；正文 token 现在缺少文件"
        )


    def _rebuild_pool(self) -> None:
        if self._pool_box is None:
            return
        for box in (self._pool_box, self._backup_box):
            if box is None:
                continue
            while (child := box.get_first_child()) is not None:
                box.remove(child)
        referenced = self._referenced_ids()
        self._pool_refs = tuple(referenced)
        # Typing a token by hand is also an explicit request to use the media;
        # promote it out of the backup pool so save and preview agree.
        for media_id in referenced:
            item = self._pool.get(media_id)
            if item is not None and item.backup:
                item.backup = False
        main_ids = [
            media_id
            for media_id in sorted(self._pool)
            if not self._pool[media_id].backup
        ]
        backup_ids = [
            media_id
            for media_id in sorted(self._pool)
            if self._pool[media_id].backup
        ]
        main_categories = [
            file_id
            for file_id in sorted(self._category_pool)
            if not self._category_pool[file_id].backup
        ]
        backup_categories = [
            file_id
            for file_id in sorted(self._category_pool)
            if self._category_pool[file_id].backup
        ]
        if main_ids or main_categories:
            for media_id in main_ids:
                self._pool_box.append(self._build_pool_card(self._pool[media_id]))
            for file_id in main_categories:
                self._pool_box.append(
                    self._build_category_card(self._category_pool[file_id])
                )
        else:
            self._pool_box.append(self._dim("资源池为空"))
        if self._backup_box is not None:
            if backup_ids or backup_categories:
                for media_id in backup_ids:
                    self._backup_box.append(self._build_pool_card(self._pool[media_id]))
                for file_id in backup_categories:
                    self._backup_box.append(
                        self._build_category_card(self._category_pool[file_id])
                    )
            else:
                self._backup_box.append(self._dim("没有备用资源"))
        self._update_pool_header()


    def _build_pool_card(self, item: _PoolItem) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        card.add_css_class("multae-pool-card")
        insert = Gtk.Button()
        insert.add_css_class("multae-pool-insert")
        insert.set_tooltip_text(f"在光标处插入 {{{{multae:{item.media_id}}}}}")
        insert.connect("clicked", lambda _b, mid=item.media_id: self._insert_media_token(mid))
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        box.append(self._pool_preview(item))
        labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        title = Gtk.Label(label=item.display_title, xalign=0)
        title.add_css_class("multae-pool-title")
        title.set_ellipsize(Pango.EllipsizeMode.END)
        title.set_max_width_chars(18)
        labels.append(title)
        meta = Gtk.Label(
            label=f"{_kind_label(item.mime)} · {_human_size(item.size)}", xalign=0
        )
        meta.add_css_class("multae-pool-meta")
        labels.append(meta)
        ident = Gtk.Label(label=f"{{{{multae:{item.media_id}}}}}", xalign=0)
        ident.add_css_class("multae-pool-id")
        labels.append(ident)
        box.append(labels)
        insert.set_child(box)
        card.append(insert)
        fork = Gtk.Button(icon_name="edit-copy-symbolic")
        fork.add_css_class("flat")
        fork.set_tooltip_text("创建独立副本（可单独调整尺寸）")
        fork.connect("clicked", lambda _b, mid=item.media_id: self._fork_media_from_pool(mid))
        card.append(fork)
        if item.backup:
            restore = Gtk.Button(label="移回")
            restore.add_css_class("multae-pool-backup")
            restore.set_tooltip_text("移回资源池")
            restore.connect(
                "clicked", lambda _b, mid=item.media_id: self._restore_media_from_backup(mid)
            )
            card.append(restore)
        else:
            referenced = self._has_media_token(item.media_id)
            backup = Gtk.Button(label="备用")
            backup.add_css_class("multae-pool-backup")
            backup.set_sensitive(not referenced)
            backup.set_tooltip_text(
                "正文仍在引用；先删除引用，再移入备用资源池（仅本次会话，不写入 .multae）"
                if referenced
                else "移入备用资源池（仅本次会话，不写入 .multae）"
            )
            backup.connect(
                "clicked", lambda _b, mid=item.media_id: self._move_media_to_backup(mid)
            )
            card.append(backup)
        remove = Gtk.Button(label="×")
        remove.add_css_class("multae-pool-remove")
        remove.set_tooltip_text("从资源池移除")
        remove.connect(
            "clicked", lambda _b, mid=item.media_id: self._remove_media_from_pool(mid)
        )
        card.append(remove)
        return card


    def _build_category_card(self, item: _CategoryItem) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        card.add_css_class("multae-pool-card")
        insert = Gtk.Button()
        insert.add_css_class("multae-pool-insert")
        insert.set_tooltip_text(f"在光标处插入 {{{{category:{item.file_id}}}}}")
        insert.connect(
            "clicked",
            lambda _b, fid=item.file_id: self._insert_category_token(fid),
        )
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        image = Gtk.Image.new_from_icon_name("text-x-generic-symbolic")
        image.set_pixel_size(32)
        image.set_size_request(40, 58)
        box.append(image)
        labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        title = Gtk.Label(label=item.display_title, xalign=0)
        title.add_css_class("multae-pool-title")
        title.set_ellipsize(Pango.EllipsizeMode.END)
        title.set_max_width_chars(18)
        labels.append(title)
        meta = Gtk.Label(label=item.meta_text, xalign=0)
        meta.add_css_class("multae-pool-meta")
        labels.append(meta)
        ident = Gtk.Label(label=f"{{{{category:{item.file_id}}}}}", xalign=0)
        ident.add_css_class("multae-pool-id")
        labels.append(ident)
        box.append(labels)
        insert.set_child(box)
        card.append(insert)
        if item.backup:
            restore = Gtk.Button(label="移回")
            restore.add_css_class("multae-pool-backup")
            restore.set_tooltip_text("移回资源池")
            restore.connect(
                "clicked",
                lambda _b, fid=item.file_id: self._restore_category_from_backup(fid),
            )
            card.append(restore)
        else:
            referenced = self._category_token_present(item.file_id)
            backup = Gtk.Button(label="备用")
            backup.add_css_class("multae-pool-backup")
            backup.set_sensitive(not referenced)
            backup.set_tooltip_text(
                "正文仍在引用；先删除引用，再移入备用资源池（仅本次会话，不写入 .multae）"
                if referenced
                else "移入备用资源池（仅本次会话，不写入 .multae）"
            )
            backup.connect(
                "clicked",
                lambda _b, fid=item.file_id: self._move_category_to_backup(fid),
            )
            card.append(backup)
        remove = Gtk.Button(label="×")
        remove.add_css_class("multae-pool-remove")
        remove.set_tooltip_text("从资源池移除")
        remove.connect(
            "clicked",
            lambda _b, fid=item.file_id: self._remove_category_from_pool(fid),
        )
        card.append(remove)
        return card


    def _pool_preview(self, item: _PoolItem) -> Gtk.Widget:
        if item.kind == "image":
            try:
                picture = Gtk.Picture.new_for_paintable(
                    Gdk.Texture.new_from_bytes(GLib.Bytes.new(item.data))
                )
                picture.add_css_class("multae-pool-thumb")
                picture.set_size_request(86, 58)
                picture.set_can_shrink(True)
                return picture
            except Exception as exc:
                diagnostics.report_exception("MultaePoolMixin._pool_preview", exc, level="debug")
        icon = {"video": "video-x-generic-symbolic", "audio": "audio-x-generic-symbolic"}.get(
            item.kind, "text-x-generic-symbolic"
        )
        image = Gtk.Image.new_from_icon_name(icon)
        image.set_pixel_size(36)
        image.set_size_request(86, 58)
        return image


    def _choose_media(self, kind: str) -> None:
        if self._busy:
            return
        kind_label = {"image": "图片", "video": "视频", "file": "文件"}.get(kind, "文件")
        dialog = Gtk.FileDialog(title=f"选择{kind_label}")
        filt = Gtk.FileFilter()
        filt.set_name("媒体文件")
        if kind == "image":
            filt.add_mime_type("image/*")
        elif kind == "video":
            filt.add_mime_type("video/*")
        else:
            filt.add_pattern("*")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(filt)
        dialog.set_filters(filters)
        dialog.open(self.get_root(), None, self._on_media_chosen, kind)


    def _on_media_chosen(self, dialog, result, kind: str) -> None:
        try:
            file = dialog.open_finish(result)
        except GLib.Error:
            return
        if file is not None:
            self._append_gio_file(file)


    def _on_media_uri(self, request) -> None:
        match = re.search(r"/(\d+)$", request.get_uri() or "")
        item = self._pool.get(int(match.group(1))) if match else None
        if item is None:
            request.finish_error(
                GLib.Error.new_literal(
                    Gio.io_error_quark(), "media not found", Gio.IOErrorEnum.NOT_FOUND
                )
            )
            return
        if item.data is None:
            request.finish_error(
                GLib.Error.new_literal(
                    Gio.io_error_quark(), "media is streamed over HTTP", Gio.IOErrorEnum.NOT_SUPPORTED
                )
            )
            return
        stream = Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(item.data))
        request.finish(stream, len(item.data), item.mime)


    def _preview_media_url(self, media_id: int, mime: str) -> str:
        if (
            self._httpd is not None
            and mime.startswith(("video/", "audio/"))
            and media_id in self._pool
        ):
            item = self._pool[media_id]
            route = "proxy" if item.proxy_path is not None else "media"
            port = self._httpd.server_address[1]
            return (
                f"http://127.0.0.1:{port}/{route}/{self._media_token}/{media_id}"
            )
        return f"multae-media://media/{media_id}"


    def _make_preview(self) -> WebKit.WebView:
        preview = WebKit.WebView(web_context=self._web_context)
        preview.set_hexpand(True)
        preview.set_vexpand(True)
        manager = preview.get_user_content_manager()
        for name in ("copyCode", "openLink", "openFile", "multae"):
            manager.register_script_message_handler(name)
        manager.connect("script-message-received::copyCode", self._on_copy_code)
        manager.connect("script-message-received::openLink", self._on_open_link)
        manager.connect("script-message-received::openFile", self._on_open_file)
        manager.connect("script-message-received::multae", self._on_multae_message)
        preview.connect("decide-policy", self._on_decide_policy)
        return preview


    def _pending_proxy_ids(self) -> set[int]:
        pending: set[int] = set()
        for media_id in self._proxy_jobs:
            item = self._pool.get(media_id)
            if (
                item is not None
                and item.kind == "video"
                and item.proxy_path is None
            ):
                pending.add(media_id)
        return pending
