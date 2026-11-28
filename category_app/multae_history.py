"""Save and history-snapshot behaviour for the ``.multae`` editor."""

from __future__ import annotations

import os
import shutil
import tempfile
import time
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

_SAVE_BUSY_BYTES = 512 * 1024


class MultaeHistoryMixin:

    def _snapshot_before_save(self) -> bool:
        """Keep the previous on-disk version before an atomic rewrite.

        A hardlink is cheap even for a multi-gigabyte document; the save
        itself replaces the inode, so the link becomes an immutable copy.
        Failure is reported so the caller can ask before saving without it.
        """
        if self.reader is None or not self.path.is_file():
            return True
        try:
            if self.path.stat().st_size <= 0:
                return True
            versions = max(
                1, int(getattr(self.app.config, "multae_history_versions", 3))
            )
            days = max(1, int(getattr(self.app.config, "multae_history_days", 7)))
            created = self.app.history.snapshot_file(
                self.path,
                max_versions=versions,
                max_days=days,
            )
        except Exception as exc:
            self._set_status(f"保存前历史快照失败：{exc}")
            return False
        if created:
            self._set_status("已保留上一版快照")
        return True

    def _show_history(self) -> None:
        if self._history_popover is not None:
            self._history_popover.popdown()
            self._history_popover = None
        if self._history_button is None:
            return
        try:
            versions = self.app.history.file_versions(self.path)
        except Exception as exc:
            self.app._error(f"读取历史快照失败：{exc}")
            return
        popover = Gtk.Popover()
        popover.set_parent(self._history_button)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_margin_top(8)
        box.set_margin_bottom(8)
        box.set_margin_start(8)
        box.set_margin_end(8)
        title = Gtk.Label(label="历史快照", xalign=0)
        title.add_css_class("heading")
        box.append(title)
        if not versions:
            empty = Gtk.Label(
                label="还没有快照。每次保存前会自动保留旧版本。",
                xalign=0,
                wrap=True,
            )
            empty.add_css_class("dim-label")
            box.append(empty)
        else:
            listing = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            for entry in versions:
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                stamp = time.strftime(
                    "%Y-%m-%d %H:%M:%S",
                    time.localtime(float(entry.get("saved_at", 0))),
                )
                size = float(entry.get("size", 0)) / (1024 * 1024)
                label = Gtk.Label(
                    label=f"{stamp} · {size:.1f} MB",
                    xalign=0,
                )
                label.set_hexpand(True)
                row.append(label)
                restore = Gtk.Button(label="恢复")
                restore.connect(
                    "clicked",
                    lambda _b, item=entry: self._confirm_restore_history(item),
                )
                row.append(restore)
                listing.append(row)
            scroller = Gtk.ScrolledWindow()
            scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            scroller.set_min_content_width(320)
            scroller.set_max_content_height(300)
            scroller.set_child(listing)
            box.append(scroller)
        close = Gtk.Button(label="关闭")
        close.set_halign(Gtk.Align.END)
        close.connect("clicked", lambda _b: popover.popdown())
        box.append(close)
        popover.set_child(box)
        self._history_popover = popover
        popover.connect(
            "closed",
            lambda p: setattr(self, "_history_popover", None)
            if self._history_popover is p
            else None,
        )
        popover.popup()

    def _confirm_restore_history(self, entry: dict) -> None:
        if self._history_popover is not None:
            self._history_popover.popdown()
        stamp = time.strftime(
            "%Y-%m-%d %H:%M:%S",
            time.localtime(float(entry.get("saved_at", 0))),
        )
        message = (
            f"用 {stamp} 的快照替换当前文件？\n\n"
            "恢复前会先为当前磁盘版本再保存一份快照。"
        )
        if self.session.dirty:
            message += "\n\n当前有未保存修改，恢复会丢弃它们。"
        self.app._confirm(
            "恢复历史版本",
            message,
            lambda: self._restore_history_version(entry),
            yes="恢复",
        )

    def _restore_history_version(self, entry: dict) -> None:
        if self._busy or self._saving:
            self._set_status("当前忙碌，暂时不能恢复历史版本")
            return
        name = entry.get("name")
        if not isinstance(name, str) or not name:
            self.app._error("历史快照名称无效")
            return
        try:
            source = self.app.history.file_snapshot_path(self.path, name)
        except Exception as exc:
            self.app._error(f"无法读取历史快照：{exc}")
            return
        # Preserve the version that is about to be replaced as well.
        self._snapshot_before_save()
        if self.reader is not None:
            self.reader.close()
            self.reader = None
        self._dispose_pool()
        temporary: Path | None = None
        try:
            fd, temporary_name = tempfile.mkstemp(
                dir=str(self.path.parent), prefix=".restore-", suffix=".multae"
            )
            temporary = Path(temporary_name)
            with source.open("rb") as src, os.fdopen(fd, "wb") as dst:
                shutil.copyfileobj(src, dst, length=1024 * 1024)
                dst.flush()
                os.fsync(dst.fileno())
            os.chmod(temporary, 0o600)
            os.replace(temporary, self.path)
            temporary = None
        except Exception as exc:
            self.app._error(f"恢复历史版本失败：{exc}")
            if temporary is not None:
                temporary.unlink(missing_ok=True)
            self._load_reader()
            return
        self._body_cache.reset()
        self._load_reader()
        self._set_status(f"已恢复历史版本：{name}")

    def _save_text(self, *, confirmed: bool = False) -> None:
        if (
            self.reader is None
            or self._source_buffer is None
            or self._saving
            or self._busy
        ):
            return
        # A large file can legitimately shrink, but an empty or near-empty
        # rewrite is much more often an accidental Ctrl+S on a blank buffer.
        # Ask before replacing a substantial file with <10% of its bytes.
        try:
            old_size = self.path.stat().st_size
        except OSError:
            old_size = 0
        text = self._source_buffer.get_text(
            self._source_buffer.get_start_iter(),
            self._source_buffer.get_end_iter(),
            True,
        )
        self_refs = self._self_category_refs(text)
        if self_refs:
            self.app._error(
                "不能引用当前 .multae 自身："
                + "、".join(f"{{{{category:{file_id}}}}}" for file_id in self_refs)
            )
            self._set_status("保存已取消：不能引用自身")
            return
        main_ids = self._referenced_ids(text)
        new_total = len(text.encode("utf-8"))
        for media_id in main_ids:
            item = self._pool.get(media_id)
            if item is not None:
                new_total += item.size
        if (
            not confirmed
            and old_size > 0
            and (new_total == 0 or (old_size >= 1_000_000 and new_total * 10 < old_size))
        ):
            self.app._confirm(
                "确认保存？",
                f"当前文件约 {old_size / (1024 * 1024):.1f} MB，"
                f"这次只会写入约 {new_total / (1024 * 1024):.2f} MB。"
                "如果这是误操作，请取消；确认后原内容会被替换。",
                lambda: self._save_text(confirmed=True),
                yes="仍然保存",
            )
            return
        if not self._snapshot_before_save() and not confirmed:
            self.app._confirm(
                "无法创建历史快照",
                "保存前无法保留旧版本。仍要保存吗？",
                lambda: self._save_text(confirmed=True),
                yes="仍然保存",
            )
            return
        self._saving = True
        try:
            prepared = self._prepare_save()
            if prepared is None:
                return
            canonical, pua_body, items, total = prepared
            # Small text-only saves stay instantaneous.  Large payloads copy
            # on a worker so the overlay keeps animating and other tabs stay
            # responsive while the atomic rewrite is in flight.
            if total >= _SAVE_BUSY_BYTES or any(
                item.source_fd is not None for item in items
            ):
                self._start_save_job(canonical, pua_body, items)
            else:
                self._write_document(pua_body, items)
                self._after_save(canonical)
        except Exception as exc:
            self.app._error(f"保存 .multae 失败：{exc}")
            self._set_status(f"保存失败：{exc}")
        finally:
            if not self._save_worker_active:
                self._saving = False
