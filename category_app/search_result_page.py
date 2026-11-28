"""Rendering boundary for the search result page.

The page owns state, widgets and callbacks; this module owns the layout of a
single result snapshot: batch bar, file/tag sections, relation sections and
the status line.
"""

from __future__ import annotations

from typing import Any

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

from . import db, search_results  # noqa: E402
from .search_result_view import ResultBatchBar, ResultFlow  # noqa: E402


class SearchResultView:
    """Render the search result page from a prepared, page-owned snapshot."""

    def render(
        self,
        host: Any,
        basic: dict[str, Any],
        related: list[dict[str, Any]],
        positions: list[str],
        semantic_hits: list[dict[str, Any]],
        *,
        pending: bool = False,
    ) -> None:
        target = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        target.set_margin_start(12)
        target.set_margin_end(12)
        target.set_margin_top(8)
        target.set_margin_bottom(10)
        host.result_batch.order = []
        host._reset_batch_drag()
        host._result_batch_drag = host._attach_batch_drag(target, "result")
        q = host.search_entry.get_text().strip()
        tag_ids = search_results.collect_tag_ids(basic, related, semantic_hits)
        names: dict[int, str] = {}
        infos: dict[int, str] = {}
        if tag_ids:
            with db.connect() as conn:
                rows = db.rows(
                    conn,
                    "select tag_id, tag_name, coalesce(tag_info, '') as tag_info "
                    "from category.tag where tag_id = any(%s)",
                    (list(tag_ids),),
                )
            names = {int(row["tag_id"]): row["tag_name"] for row in rows}
            infos = {int(row["tag_id"]): row["tag_info"] for row in rows}

        prepared = search_results.prepare(
            basic, related, semantic_hits, names, infos
        )
        file_entries = prepared.file_entries
        tag_entries = prepared.tag_entries
        file_batch = prepared.file_batch
        tag_batch = prepared.tag_batch
        batch_keys = prepared.batch_keys
        host._batch_items = {"files": file_batch, "tags": tag_batch}
        # A re-render replaces every chip; any old selection is no longer valid.
        host.result_batch.mode = False
        host.result_batch.selected.clear()
        host._result_chip_buttons = {}
        host._result_batch_bar = ResultBatchBar(
            on_enter=host._enter_result_batch_mode,
            on_select_all=host._toggle_result_batch_all,
            on_delete=host._delete_result_batch_selection,
            on_exit=lambda: host._exit_result_batch_mode(),
        )
        if file_batch or tag_batch:
            target.append(host._result_batch_bar.widget)

        flow = ResultFlow(
            target,
            tip_for_tag=lambda tid, name: (
                f"名称：{name}\n备注：{infos.get(int(tid), '') or '（无备注）'}"
            ),
            is_batch_mode=lambda: host.result_batch.mode,
            chip_buttons=host._result_chip_buttons,
            batch_order=host.result_batch.order,
            batch_keys=batch_keys,
            on_toggle_chip=host._toggle_result_chip,
            on_menu=host._show_result_menu,
            section_state=getattr(host, "_search_section_state", {}),
        )
        tag_tip = flow.tip_for_tag

        flow.section(
            "files",
            f"文件（{len(file_entries)}）",
            len(file_entries),
            lambda body: flow.entity_chips([
                (
                    entry["name"], entry["badges"],
                    lambda fid=int(fid): host._open_file_new_tab(fid), None,
                    "file", int(fid),
                )
                for fid, entry in file_entries.items()
            ], body),
        )
        flow.section(
            "tags",
            f"标签（{len(tag_entries)}）",
            len(tag_entries),
            lambda body: flow.entity_chips([
                (
                    entry["name"], entry["badges"],
                    lambda tid=int(tid): host._open_tag_new_tab(tid),
                    tag_tip(int(tid), entry["name"]),
                    "tag", int(tid),
                )
                for tid, entry in tag_entries.items()
            ], body),
        )

        order = [("file_tag", "（文件, 标签）"), ("file_file_tag", "（文件, 文件, 标签）"), ("tag_tag_tag", "（标签, 标签, 标签）")]

        def rel_handler(item):
            if item["kind"] == "file":
                return lambda i=int(item["id"]): host._open_file_new_tab(i)
            return lambda i=int(item["id"]): host._open_tag_new_tab(i)

        def rel_entry(item):
            tip = tag_tip(int(item["id"]), item["name"]) if item["kind"] == "tag" else None
            return (f"{item['name']} · {item['detail']}", rel_handler(item), tip)

        if positions:
            groups = [
                (key, label, [item for item in related if item.get("position") == key])
                for key, label in order
            ]
            nonempty = [group for group in groups if group[2]]
            if nonempty:
                for key, label, group in nonempty:
                    flow.section(
                        f"rel:{key}",
                        f"关系 {label}（{len(group)}）",
                        len(group),
                        lambda body, group=group: flow.chips([
                            rel_entry(item) for item in group
                        ], body),
                    )
            else:
                flow.section("rel:none", "关系结果（0）", 0, lambda body: None)
        elif related:
            flow.section(
                "rel:all",
                f"关系结果（{len(related)}）",
                len(related),
                lambda body: flow.chips([
                    rel_entry(item) for item in related
                ], body),
            )

        if file_batch or tag_batch:
            host._update_result_batch_controls()
        elif host.result_batch.mode:
            host.result_batch.mode = False
            host.result_batch.selected.clear()

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)
        scroller.set_child(target)
        host._show_search_tab(scroller, f"搜索：{q}" if q else "搜索")
        if pending:
            host.status.set_text(
                f"「{q}」：{len(file_entries)} 个文件 · {len(tag_entries)} 个标签 · "
                f"{len(related)} 条关系结果 · 语义搜索中…"
            )
        else:
            host.status.set_text(
                f"「{q}」：{len(file_entries)} 个文件 · {len(tag_entries)} 个标签 · "
                f"{len(related)} 条关系结果 · {len(semantic_hits)} 条语义命中"
            )

