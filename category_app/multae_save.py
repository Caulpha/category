"""Save planning and background write jobs for the .multae viewer."""

from __future__ import annotations

import os
import threading
from dataclasses import replace

from gi.repository import GLib

from . import diagnostics, multae
from .multae_media import _PoolItem


class MultaeSaveMixin:
    """Prepare, write, and finish a .multae save without blocking the UI."""

    def _canonicalize(self, text: str) -> tuple[str, dict[int, _PoolItem], list[int]]:
        order = self._referenced_ids(text)
        remap = {old: new for new, old in enumerate(order, 1)}
        out: list[str] = []
        last = 0
        for match, media_id, suffix in self._tokens(text):
            if suffix is None and media_id in remap:
                out.append(text[last:match.start()])
                out.append("{{multae:" + str(remap[media_id]) + "}}")
                last = match.end()
        out.append(text[last:])
        pool: dict[int, _PoolItem] = {}
        for old, new in remap.items():
            item = self._pool[old]
            item.media_id = new
            pool[new] = item
        next_id = len(order) + 1
        referenced = set(order)
        for old, item in sorted(self._pool.items()):
            if old in referenced:
                continue
            item.media_id = next_id
            pool[next_id] = item
            next_id += 1
        return "".join(out), pool, list(range(1, len(order) + 1))

    def _body_to_pua(
        self, text: str, main_ids: list[int] | None = None
    ) -> tuple[str, dict[int, int]]:
        if main_ids is None:
            main_ids = list(range(1, len(self._referenced_ids(text)) + 1))
        mapping = {media_id: index for index, media_id in enumerate(main_ids)}
        out: list[str] = []
        cursor = 0
        for match, media_id, suffix in self._tokens(text):
            if suffix is not None or media_id not in mapping:
                continue
            out.append(text[cursor:match.start()])
            out.append(multae.token_for_index(mapping[media_id]))
            cursor = match.end()
        out.append(text[cursor:])
        return "".join(out), mapping

    def _prepare_save(self) -> tuple[str, str, list[multae.MediaItem], int] | None:
        """Prepare a save on the UI thread and return a stable write plan.

        The actual byte copy may run in a worker thread.  Media slices are
        described by file descriptors so no large payload is materialised.
        """
        if self._source_buffer is None:
            return None
        text = self._source_buffer.get_text(
            self._source_buffer.get_start_iter(),
            self._source_buffer.get_end_iter(),
            True,
        )
        canonical, pool, main_ids = self._canonicalize(text)
        if canonical != text:
            cursor = self._source_buffer.get_iter_at_mark(
                self._source_buffer.get_insert()
            ).get_offset()
            self._loading = True
            try:
                self._source_buffer.set_text(canonical)
                self._source_buffer.place_cursor(
                    self._source_buffer.get_iter_at_offset(min(cursor, len(canonical)))
                )
            finally:
                self._loading = False
        self._pool = pool
        self._next_media_id = (max(pool) + 1) if pool else 1
        pua_body, _mapping = self._body_to_pua(canonical, main_ids)
        items: list[multae.MediaItem] = []
        total = len(pua_body.encode("utf-8"))
        for media_id in main_ids:
            item = pool.get(media_id)
            if item is None:
                continue
            kwargs = {
                "mime": item.mime,
                "title": item.title,
                "role": item.role,
                "meta": item.meta,
            }
            if item.data is not None:
                items.append(multae.MediaItem(data=item.data, **kwargs))
                total += len(item.data)
            elif item.source is not None:
                items.append(
                    multae.MediaItem(
                        source_fd=item.source.fd,
                        source_offset=item.source.offset,
                        source_length=item.source.length,
                        **kwargs,
                    )
                )
                total += item.source.length
        return canonical, pua_body, items, total

    def _write_document(self, pua_body: str, items: list[multae.MediaItem]) -> None:
        multae.write_v1_document(
            self.path,
            pua_body,
            items,
            text_format=self.session.body_format or "text/markdown",
            allow_empty=not pua_body and not items,
        )

    def _after_save(self, canonical: str) -> None:
        if self._destroyed:
            return
        if self.reader is not None:
            self.reader.close()
        self.reader = multae.MultaeReader(self.path)
        main_ids = set(self._referenced_ids(canonical))
        for media_id, item in list(self._pool.items()):
            if media_id not in main_ids and not item.backup:
                item.close()
                del self._pool[media_id]
        self._next_media_id = (max(self._pool) + 1) if self._pool else 1
        category_ids = set(self._referenced_category_ids(canonical))
        for file_id, item in list(self._category_pool.items()):
            if file_id not in category_ids and not item.backup:
                del self._category_pool[file_id]
        self._category_refs = tuple(
            file_id
            for file_id in self._referenced_category_ids(canonical)
            if file_id in self._category_pool
        )
        self.session.mark_saved(
            canonical,
            self._pool_signature(main_only=True),
            self._mtime(),
        )
        self._rebuild_pool()
        self._refresh_highlights()
        if self._preview_controller is not None:
            self._preview_controller.set_text(canonical)
        self._refresh_all_previews()
        self._update_dirty()
        self._set_status("已保存")
        callback = getattr(self, "on_saved", None)
        if callback is not None:
            try:
                callback()
            except Exception as exc:
                diagnostics.report_exception("MultaeView._after_save", exc, level="warning")

    def _start_save_job(
        self, canonical: str, pua_body: str, items: list[multae.MediaItem]
    ) -> None:
        worker_items: list[multae.MediaItem] = []
        try:
            for item in items:
                if item.source_fd is not None:
                    worker_items.append(
                        replace(item, source_fd=os.dup(item.source_fd))
                    )
                else:
                    worker_items.append(item)
        except OSError:
            for item in worker_items:
                if item.source_fd is not None:
                    try:
                        os.close(item.source_fd)
                    except OSError:
                        pass
            raise
        self._save_worker_active = True
        self._begin_busy("正在保存…")
        if self._busy_detail is not None:
            self._busy_detail.set_text("大体积数据回写中，其他标签页仍可正常使用")
        threading.Thread(
            target=self._save_worker,
            args=(pua_body, worker_items, canonical),
            daemon=True,
        ).start()

    def _save_worker(
        self, pua_body: str, items: list[multae.MediaItem], canonical: str
    ) -> None:
        error = ""
        try:
            self._write_document(pua_body, items)
        except Exception as exc:  # pragma: no cover - defensive UI path
            error = str(exc)
        finally:
            for item in items:
                if item.source_fd is not None:
                    try:
                        os.close(item.source_fd)
                    except OSError:
                        pass
        GLib.idle_add(self._finish_save_job, canonical, error)

    def _finish_save_job(self, canonical: str, error: str) -> bool:
        self._save_worker_active = False
        if self._destroyed:
            self._saving = False
            return False
        if error:
            self.app._error(f"保存 .multae 失败：{error}")
            self._set_status(f"保存失败：{error}")
        else:
            try:
                self._after_save(canonical)
            except Exception as exc:
                self.app._error(f"保存 .multae 失败：{exc}")
                self._set_status(f"保存失败：{exc}")
        self._saving = False
        self._end_busy()
        return False
