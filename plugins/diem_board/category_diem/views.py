"""Secondary Diem views: 整理 and 线索."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

from .dates import weekday_name
from .model import (
    SUMMARY_KIND_LABELS,
    SUMMARY_KINDS,
    TAG_CATEGORIES,
    TAG_CATEGORY_LABELS,
)
from .store import DiaryStore
from .style import clear

_SOURCE_LABELS = {
    "ai": "AI 生成",
    "user": "用户编辑",
    "legacy": "旧数据迁移",
    "legacy-tags": "旧数据迁移",
    "source-only": "原文",
}
_VIEW_LABELS = {"tidy": "整理", "thread": "线索"}


# ---------------------------------------------------------------------------
# Small widget helpers


def _label(
    text: str,
    css_class: str,
    *,
    xalign: float = 0.0,
    wrap: bool = False,
) -> Gtk.Label:
    label = Gtk.Label(label=text, xalign=xalign)
    label.add_css_class(css_class)
    if wrap:
        label.set_wrap(True)
        label.set_hexpand(True)
    return label


def _button(
    text: str,
    handler: Callable[[], None],
    *css_classes: str,
) -> Gtk.Button:
    button = Gtk.Button(label=text)
    button.add_css_class("diem-button")
    for css_class in css_classes:
        button.add_css_class(css_class)
    button.connect("clicked", lambda _button: handler())
    return button


def _badge(text: str, tone: str = "pending") -> Gtk.Label:
    label = Gtk.Label(label=text)
    label.add_css_class("diem-badge")
    if tone == "confirmed":
        label.add_css_class("diem-badge-confirmed")
    elif tone == "muted":
        label.add_css_class("diem-badge-muted")
    return label


def _section_title(title: str) -> Gtk.Box:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    box.add_css_class("diem-section-head")
    box.append(_label(title, "diem-section-title"))
    return box


def _empty_card(title: str, text: str = "") -> Gtk.Box:
    card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
    card.add_css_class("diem-empty-card")
    card.append(_label(title, "diem-empty-title", wrap=True))
    if text:
        card.append(_label(text, "diem-empty-text", wrap=True))
    return card


def _empty_hint(text: str) -> Gtk.Label:
    return _label(text, "diem-empty", wrap=True)


def _panel() -> Gtk.Box:
    panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    panel.add_css_class("diem-panel")
    return panel


def _view_head(title: str) -> Gtk.Box:
    head = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
    head.add_css_class("diem-view-head")
    head.set_hexpand(True)
    head.append(_label(title, "diem-view-title"))
    return head


def _flow_box() -> Gtk.FlowBox:
    flow = Gtk.FlowBox()
    flow.add_css_class("diem-flow")
    flow.set_selection_mode(Gtk.SelectionMode.NONE)
    flow.set_column_spacing(6)
    flow.set_row_spacing(6)
    flow.set_max_children_per_line(6)
    flow.set_valign(Gtk.Align.START)
    return flow


def _dropdown(options: list[str], selected: int = 0) -> Gtk.DropDown:
    dropdown = Gtk.DropDown.new_from_strings(options)
    if 0 <= selected < len(options):
        dropdown.set_selected(selected)
    return dropdown


def _selected_index(dropdown: Gtk.DropDown) -> int:
    try:
        return int(dropdown.get_selected())
    except (TypeError, ValueError):
        return -1


def _source_label(source: object) -> str:
    value = str(source or "")
    return _SOURCE_LABELS.get(value, value or "未记录")


def _kind_label(kind: object) -> str:
    value = str(kind or "")
    if value == "source":
        return "原文"
    return SUMMARY_KIND_LABELS.get(value, value or "总结")


def _category_label(category: object) -> str:
    value = str(category or "")
    return TAG_CATEGORY_LABELS.get(value, value or "主题")


def _date_text(day: date) -> str:
    return f"{day.year}年{day.month}月{day.day}日 {weekday_name(day)}"


def _short_date_text(day: date, today: date) -> str:
    if day.year == today.year:
        return f"{day.month}月{day.day}日 {weekday_name(day)}"
    return f"{day.year}年{day.month}月{day.day}日 {weekday_name(day)}"


def _timestamp_text(value: object) -> str:
    text = str(value or "")
    if len(text) >= 16:
        return text[:16].replace("T", " ")
    return text


def _week_title(start: date) -> str:
    end = start + timedelta(days=6)
    if start.year != end.year:
        return (
            f"{start.year}年{start.month}月{start.day}日–"
            f"{end.year}年{end.month}月{end.day}日"
        )
    return f"{start.month}月{start.day}日–{end.month}月{end.day}日"


def _item_day(item: dict[str, object]) -> date:
    value = item.get("day")
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


def _item_sort_key(item: dict[str, object]) -> tuple[date, int]:
    raw_id = item.get("id")
    try:
        item_id = -int(raw_id) if raw_id is not None else 0
    except (TypeError, ValueError):
        item_id = 0
    return (_item_day(item), item_id)


def timeline_sections(
    items: list[dict[str, object]], today: date
) -> list[dict[str, object]]:
    """Fold timeline items into natural weeks, months and years.

    The current natural week is expanded. Other weeks in the current month
    are folded, earlier months of the current year are folded by month and
    earlier years are folded by year. The returned groups are newest-first.
    """

    current_week = today - timedelta(days=today.weekday())
    groups: dict[tuple[object, ...], dict[str, object]] = {}
    for item in items:
        day = _item_day(item)
        if day.year == today.year and day.month == today.month:
            start = day - timedelta(days=day.weekday())
            key: tuple[object, ...] = ("week", start.isoformat())
            expanded = start == current_week
            title = _week_title(start)
            if expanded:
                title = f"本周 · {title}"
            order = start
        elif day.year == today.year:
            key = ("month", day.year, day.month)
            expanded = False
            title = f"{day.year}年{day.month}月"
            order = date(day.year, day.month, 1)
        else:
            key = ("year", day.year)
            expanded = False
            title = f"{day.year}年"
            order = date(day.year, 1, 1)
        group = groups.get(key)
        if group is None:
            group = {
                "title": title,
                "expanded": expanded,
                "items": [],
                "order": order,
            }
            groups[key] = group
        items_list = group["items"]
        assert isinstance(items_list, list)
        items_list.append(item)
    result = sorted(groups.values(), key=lambda group: group["order"], reverse=True)
    for group in result:
        group_items = group["items"]
        assert isinstance(group_items, list)
        group_items.sort(key=_item_sort_key, reverse=True)
    return result


def _append_timeline(
    parent: Gtk.Box,
    items: list[dict[str, object]],
    today: date,
    open_source: Callable[[date], None],
) -> None:
    if not items:
        return
    for section in timeline_sections(items, today):
        expander = Gtk.Expander()
        expander.add_css_class("diem-timeline-fold")
        expander.set_label_widget(
            _label(str(section["title"]), "diem-fold-title")
        )
        expander.set_expanded(bool(section["expanded"]))
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        body.add_css_class("diem-timeline-list")
        entries = section["items"]
        assert isinstance(entries, list)
        for entry in entries:
            assert isinstance(entry, dict)
            body.append(_timeline_entry(entry, today, open_source))
        expander.set_child(body)
        parent.append(expander)


def _timeline_entry(
    item: dict[str, object],
    today: date,
    open_source: Callable[[date], None],
) -> Gtk.Widget:
    day = _item_day(item)
    row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    row.add_css_class("diem-timeline-entry")
    head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    head.append(_label(_short_date_text(day, today), "diem-timeline-date"))
    head.append(_label(_kind_label(item.get("kind")), "diem-kind"))
    if str(item.get("state") or "") == "pending":
        head.append(_badge("未确认"))
    spacer = Gtk.Box()
    spacer.set_hexpand(True)
    head.append(spacer)
    head.append(_button("原文", lambda target=day: open_source(target)))
    row.append(head)
    body = str(item.get("body") or "").strip() or "（总结正文待补全）"
    row.append(_label(body, "diem-timeline-body", wrap=True))
    source = str(item.get("source") or "")
    if source:
        row.append(_label(f"来源：{_source_label(source)}", "diem-date-meta"))
    return row


# ---------------------------------------------------------------------------
# 整理


class TidyView(Gtk.Box):
    """The global queue of generated content waiting for confirmation."""

    def __init__(
        self,
        store: DiaryStore,
        host: Any,
        open_source: Callable[[date], None],
        *,
        on_changed: Callable[[], None] | None = None,
        ai_enabled: bool = False,
        on_ai_toggle: Callable[[bool], None] | None = None,
        on_retidy: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.store = store
        self.host = host
        self._open_source = open_source
        self._on_changed = on_changed
        self._ai_enabled = bool(ai_enabled)
        self._on_ai_toggle = on_ai_toggle
        self._on_retidy = on_retidy
        self.add_css_class("diem-view-content")
        self.set_hexpand(True)
        self.set_vexpand(True)
        self._content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        self.append(self._content)
        self._editing_summary_id: int | None = None
        self._tag_form_summary_id: int | None = None
        self._ai_state = "unknown"
        self._ai_message = ""
        self._ai_status_label: Gtk.Label | None = None
        self._ai_switch: Gtk.Switch | None = None
        self._retidy_button: Gtk.Button | None = None

    def set_ai_status(self, state: str, message: str = "") -> None:
        """Update the background generation status without re-rendering."""

        self._ai_state = str(state)
        self._ai_message = str(message)
        self._update_ai_status()

    def _update_ai_status(self) -> None:
        label = self._ai_status_label
        if label is None:
            return
        label.set_text(self._ai_message)
        label.set_visible(bool(self._ai_message))
        if self._ai_state == "failed":
            label.add_css_class("diem-ai-status-error")
        else:
            label.remove_css_class("diem-ai-status-error")
        button = self._retidy_button
        if button is not None:
            button.set_sensitive(
                self._on_retidy is not None and self._ai_state != "running"
            )

    def refresh(self) -> None:
        self._editing_summary_id = None
        self._tag_form_summary_id = None
        self._render()

    def refresh_if_idle(self) -> None:
        """Refresh from a background completion without losing an edit."""

        if (
            self._editing_summary_id is None
            and self._tag_form_summary_id is None
        ):
            self.refresh()

    def _notify_changed(self) -> None:
        callback = self._on_changed
        if callback is None:
            return
        try:
            callback()
        except Exception:
            # Background generation is optional; a scheduling error must not
            # break the action that changed the diary.
            pass

    def _build_tidy_controls(self) -> Gtk.Widget:
        controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        controls.append(_label("开始整理", "diem-date-meta"))
        switch = Gtk.Switch()
        switch.set_active(self._ai_enabled)
        switch.set_valign(Gtk.Align.CENTER)
        switch.connect("notify::active", self._on_ai_switch_changed)
        controls.append(switch)
        self._ai_switch = switch
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        controls.append(spacer)
        button = _button(
            "重新整理",
            self._retidy,
            "diem-button-primary",
        )
        button.set_sensitive(
            self._on_retidy is not None and self._ai_state != "running"
        )
        controls.append(button)
        self._retidy_button = button
        return controls

    def _on_ai_switch_changed(
        self, switch: Gtk.Switch, _pspec: Any
    ) -> None:
        active = bool(switch.get_active())
        if active == self._ai_enabled:
            return
        previous = self._ai_enabled
        self._ai_enabled = active
        callback = self._on_ai_toggle
        if callback is None:
            self._notify_changed()
            return
        try:
            callback(active)
        except Exception as exc:
            self._ai_enabled = previous
            switch.set_active(previous)
            self.host.notify(f"保存 AI 整理开关失败：{exc}")

    def _retidy(self) -> None:
        callback = self._on_retidy
        if callback is None:
            return
        try:
            callback()
        except Exception as exc:
            self.host.notify(f"重新整理失败：{exc}")

    def _render(self) -> None:
        clear(self._content)
        self._content.append(_view_head("整理"))
        self._content.append(self._build_tidy_controls())
        self._ai_status_label = _label(
            self._ai_message,
            "diem-ai-status",
            wrap=True,
        )
        self._ai_status_label.set_visible(bool(self._ai_message))
        if self._ai_state == "failed":
            self._ai_status_label.add_css_class("diem-ai-status-error")
        self._content.append(self._ai_status_label)
        try:
            pending = self.store.pending_payload()
        except Exception as exc:
            self.host.notify(f"读取待确认队列失败：{exc}")
            self._content.append(_empty_card("待确认队列读取失败", str(exc)))
            return

        raw_tags = pending.get("tags")
        pending_tags = [
            tag for tag in raw_tags if isinstance(tag, dict)
        ] if isinstance(raw_tags, list) else []
        raw_summaries = pending.get("summaries")
        pending_summaries = [
            item for item in raw_summaries if isinstance(item, dict)
        ] if isinstance(raw_summaries, list) else []
        raw_links = pending.get("links")
        pending_links = [
            item for item in raw_links if isinstance(item, dict)
        ] if isinstance(raw_links, list) else []

        pending_days: set[date] = set()
        for item in pending_summaries:
            day = item.get("day")
            if isinstance(day, date):
                pending_days.add(day)
        for item in pending_links:
            day = item.get("day")
            if isinstance(day, date):
                pending_days.add(day)

        try:
            suggestions = self.store.tag_merge_suggestions(sealed_only=True)
        except Exception as exc:
            self.host.notify(f"读取 AI 归组建议失败：{exc}")
            suggestions = []
        if not isinstance(suggestions, list):
            suggestions = []

        sealed_tags = [
            tag for tag in pending_tags if bool(tag.get("sealed_use"))
        ]
        preview_tags = [
            tag for tag in pending_tags if not bool(tag.get("sealed_use"))
        ]
        if sealed_tags:
            self._content.append(self._pending_tags_panel(sealed_tags))
        if preview_tags:
            self._content.append(
                self._pending_tags_panel(preview_tags, preview=True)
            )

        if suggestions:
            self._content.append(self._merge_suggestions_panel(suggestions))

        has_day_panels = False
        for day in sorted(pending_days, reverse=True):
            try:
                summaries = self.store.summaries(day)
            except Exception as exc:
                self.host.notify(f"读取 {day.isoformat()} 的总结失败：{exc}")
                continue
            flagged = [
                summary
                for summary in summaries
                if str(summary.get("state") or "") == "pending"
                or any(
                    isinstance(tag, dict)
                    and str(tag.get("link_state") or "") == "pending"
                    for tag in (
                        summary.get("tags")
                        if isinstance(summary.get("tags"), list)
                        else []
                    )
                )
            ]
            if not flagged:
                continue
            has_day_panels = True
            self._content.append(
                self._day_panel(
                    day, flagged, sealed=self._day_is_sealed(day)
                )
            )

        if not pending_tags and not has_day_panels and not suggestions:
            self._content.append(_empty_card("暂无待确认内容"))

        try:
            candidates = self.store.generation_candidates()
        except Exception as exc:
            self.host.notify(f"读取待补全日记失败：{exc}")
            candidates = []
        if candidates:
            self._content.append(
                self._candidates_panel(candidates)
            )

    def _pending_tags_panel(
        self, tags: list[dict[str, object]], *, preview: bool = False
    ) -> Gtk.Widget:
        panel = _panel()
        panel.append(_section_title("预生成 tag" if preview else "待确认 tag"))
        for tag in tags:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
            row.add_css_class("diem-tag-row")
            name = str(tag.get("name") or "未命名 tag")
            name_label = _label(name, "diem-tag-name")
            name_label.set_hexpand(True)
            row.append(name_label)
            row.append(_label(_category_label(tag.get("category")), "diem-kind"))
            row.append(_badge("预生成" if preview else "待确认"))
            count = int(tag.get("occurrence_count") or 0)
            if count:
                row.append(
                    _label(
                        f"已确认出现 {count} 次",
                        "diem-date-meta",
                    )
                )
            if not preview:
                row.append(
                    _button(
                        "确认 tag",
                        lambda group_id=int(tag.get("group_id") or 0): self._confirm_tag(
                            group_id
                        ),
                    )
                )
            panel.append(row)
        return panel

    def _merge_suggestions_panel(
        self, suggestions: list[dict[str, object]]
    ) -> Gtk.Widget:
        panel = _panel()
        panel.append(_section_title("AI 建议归组"))
        for suggestion in suggestions:
            suggestion_id = int(suggestion.get("id") or 0)
            row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            row.add_css_class("diem-tag-row")
            head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
            source_name = str(suggestion.get("source_name") or "未命名 tag")
            target_name = str(suggestion.get("target_name") or "未命名 tag")
            title = _label(
                f"{source_name} → {target_name}",
                "diem-tag-name",
                wrap=True,
            )
            title.set_hexpand(True)
            head.append(title)
            head.append(
                _button(
                    "合并",
                    lambda target=suggestion_id: self._accept_merge_suggestion(
                        target
                    ),
                    "diem-button-primary",
                )
            )
            head.append(
                _button(
                    "忽略",
                    lambda target=suggestion_id: self._dismiss_merge_suggestion(
                        target
                    ),
                )
            )
            row.append(head)
            reason = str(suggestion.get("reason") or "").strip()
            if reason:
                row.append(_label(reason, "diem-date-meta", wrap=True))
            panel.append(row)
        return panel

    def _day_is_sealed(self, day: date) -> bool:
        try:
            return self.store.is_sealed(day)
        except Exception:
            return False

    def _day_panel(
        self,
        day: date,
        summaries: list[dict[str, object]],
        *,
        sealed: bool = True,
    ) -> Gtk.Widget:
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        panel.add_css_class("diem-date-group")
        heading = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title = _label(_date_text(day), "diem-date-heading")
        title.set_hexpand(True)
        heading.append(title)
        heading.append(
            _button(
                "打开原文",
                lambda target=day: self._open_source(target),
            )
        )
        if sealed:
            heading.append(
                _button(
                    "确认当天",
                    lambda target=day: self._confirm_day(target),
                    "diem-button-primary",
                )
            )
        else:
            heading.append(_badge("预生成"))
        panel.append(heading)
        for summary in summaries:
            panel.append(self._summary_card(summary, sealed=sealed))
        return panel

    def _summary_card(
        self, summary: dict[str, object], *, sealed: bool = True
    ) -> Gtk.Widget:
        summary_id = int(summary.get("id") or 0)
        day = _item_day(summary)
        kind = str(summary.get("kind") or "")
        state = str(summary.get("state") or "pending")
        editing = sealed and self._editing_summary_id == summary_id
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        card.add_css_class("diem-summary-card")

        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        head.append(_label(_kind_label(kind), "diem-summary-kind"))
        if state == "confirmed":
            head.append(_badge("已确认", "confirmed"))
        elif sealed:
            head.append(_badge("待确认", "pending"))
        else:
            head.append(_badge("预生成", "pending"))
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        head.append(spacer)
        if sealed:
            if editing:
                head.append(_button("取消编辑", lambda: self._cancel_edit()))
            else:
                head.append(
                    _button(
                        "编辑",
                        lambda target=summary_id: self._edit_summary(target),
                    )
                )
            if state == "pending":
                head.append(
                    _button(
                        "确认总结",
                        lambda target=summary_id: self._confirm_summary(target),
                    )
                )
            else:
                head.append(
                    _button(
                        "设为待确认",
                        lambda target=summary_id: self._set_summary_state(
                            target, "pending"
                        ),
                    )
                )
            head.append(
                _button(
                    "删除",
                    lambda target=summary_id: self._delete_summary(target),
                    "diem-button-danger",
                )
            )
        card.append(head)

        if editing:
            card.append(self._summary_editor(summary_id, summary))
        else:
            body = str(summary.get("body") or "").strip() or "（总结正文待补全）"
            card.append(_label(body, "diem-summary-body", wrap=True))

        meta = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
        meta.append(_label(f"日期：{day.isoformat()}", "diem-date-meta"))
        meta.append(
            _label(
                f"来源：{_source_label(summary.get('source'))}",
                "diem-date-meta",
            )
        )
        card.append(meta)

        tags = summary.get("tags")
        if isinstance(tags, list) and tags:
            for tag in tags:
                if isinstance(tag, dict):
                    card.append(
                        self._link_row(summary_id, tag, sealed=sealed)
                    )
        if sealed:
            if self._tag_form_summary_id == summary_id:
                card.append(self._tag_form(summary_id))
            else:
                button_row = Gtk.Box(
                    orientation=Gtk.Orientation.HORIZONTAL,
                    spacing=6,
                )
                button_row.append(
                    _button(
                        "添加 tag",
                        lambda target=summary_id: self._open_tag_form(target),
                    )
                )
                card.append(button_row)
        return card

    def _summary_editor(
        self, summary_id: int, summary: dict[str, object]
    ) -> Gtk.Widget:
        editor = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        kind = str(summary.get("kind") or "event")
        kind_options = [SUMMARY_KIND_LABELS[key] for key in SUMMARY_KINDS]
        selected = (
            SUMMARY_KINDS.index(kind) if kind in SUMMARY_KINDS else 0
        )
        kind_dropdown = _dropdown(kind_options, selected)
        kind_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        kind_row.append(_label("类型", "diem-date-meta"))
        kind_row.append(kind_dropdown)
        editor.append(kind_row)

        text_view = Gtk.TextView()
        text_view.add_css_class("diem-editor")
        text_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        text_view.set_accepts_tab(False)
        text_view.get_buffer().set_text(str(summary.get("body") or ""))
        scroller = Gtk.ScrolledWindow()
        scroller.add_css_class("diem-editor-scroll")
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_min_content_height(86)
        scroller.set_child(text_view)
        editor.append(scroller)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        actions.append(
            _button(
                "保存",
                lambda: self._save_summary_edit(
                    summary_id, kind_dropdown, text_view
                ),
                "diem-button-primary",
            )
        )
        actions.append(_button("取消", lambda: self._cancel_edit()))
        editor.append(actions)
        return editor

    def _tag_form(self, summary_id: int) -> Gtk.Widget:
        form = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        form.add_css_class("diem-tag-form")
        entry = Gtk.Entry()
        entry.set_placeholder_text("新 tag 名称")
        entry.set_hexpand(True)
        form.append(entry)
        category_dropdown = _dropdown(
            [TAG_CATEGORY_LABELS[category] for category in TAG_CATEGORIES],
            0,
        )
        form.append(category_dropdown)
        form.append(
            _button(
                "添加",
                lambda: self._add_tag(summary_id, entry, category_dropdown),
                "diem-button-primary",
            )
        )
        form.append(_button("取消", lambda: self._cancel_tag_form()))
        return form

    def _link_row(
        self,
        summary_id: int,
        tag: dict[str, object],
        *,
        sealed: bool = True,
    ) -> Gtk.Widget:
        group_id = int(tag.get("group_id") or 0)
        tag_state = str(tag.get("tag_state") or "pending")
        link_state = str(tag.get("link_state") or "pending")
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        row.add_css_class("diem-tag-row")
        name = str(tag.get("name") or "未命名 tag")
        name_label = _label(name, "diem-tag-name")
        name_label.set_hexpand(True)
        row.append(name_label)
        row.append(
            _label(_category_label(tag.get("category")), "diem-kind")
        )
        row.append(
            _badge(
                "tag 已确认" if tag_state == "confirmed" else "tag 待确认",
                "confirmed" if tag_state == "confirmed" else "pending",
            )
        )
        row.append(
            _badge(
                "关联已确认" if link_state == "confirmed" else "关联待确认",
                "confirmed" if link_state == "confirmed" else "pending",
            )
        )
        if sealed:
            if tag_state == "pending":
                row.append(
                    _button(
                        "确认 tag",
                        lambda target=group_id: self._confirm_tag(target),
                    )
                )
            if link_state == "pending":
                row.append(
                    _button(
                        "确认关联",
                        lambda target=group_id: self._confirm_link(
                            summary_id, target
                        ),
                    )
                )
            else:
                row.append(
                    _button(
                        "设为待确认",
                        lambda target=group_id: self._set_link_state(
                            summary_id, target, "pending"
                        ),
                    )
                )
            row.append(
                _button(
                    "移除",
                    lambda target=group_id: self._remove_tag(
                        summary_id, target
                    ),
                )
            )
        return row

    def _candidates_panel(self, candidates: list[date]) -> Gtk.Widget:
        panel = _panel()
        panel.append(_section_title("待补全"))
        for day in candidates:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
            row.append(
                _label(_short_date_text(day, date.today()), "diem-entry-title")
            )
            spacer = Gtk.Box()
            spacer.set_hexpand(True)
            row.append(spacer)
            row.append(
                _button(
                    "打开原文",
                    lambda target=day: self._open_source(target),
                )
            )
            panel.append(row)
        return panel

    # ------------------------------------------------------------------
    # Tidy actions

    def _confirm_day(self, day: date) -> None:
        try:
            counts = self.store.confirm_day(day)
        except Exception as exc:
            self.host.notify(f"确认当天失败：{exc}")
            return
        self.host.notify(
            "已确认 {summaries} 条总结、{links} 条关联、{tags} 个 tag".format(
                summaries=int(counts.get("summaries") or 0),
                links=int(counts.get("links") or 0),
                tags=int(counts.get("tags") or 0),
            )
        )
        self.refresh()
        self._notify_changed()

    def _confirm_summary(self, summary_id: int) -> None:
        self._apply(
            lambda: self.store.set_summary_state(summary_id, "confirmed"),
            "总结已确认",
        )

    def _set_summary_state(self, summary_id: int, state: str) -> None:
        self._apply(
            lambda: self.store.set_summary_state(summary_id, state),
            "总结状态已更新",
        )

    def _confirm_tag(self, group_id: int) -> None:
        self._apply(
            lambda: self.store.confirm_tag(group_id),
            "tag 已确认",
        )

    def _confirm_link(self, summary_id: int, group_id: int) -> None:
        self._apply(
            lambda: self.store.confirm_link(summary_id, group_id),
            "关联已确认",
        )

    def _set_link_state(
        self, summary_id: int, group_id: int, state: str
    ) -> None:
        self._apply(
            lambda: self.store.set_summary_tag_state(
                summary_id, group_id, state
            ),
            "关联状态已更新",
        )

    def _remove_tag(self, summary_id: int, group_id: int) -> None:
        self._apply(
            lambda: self.store.remove_summary_tag(summary_id, group_id),
            "已移除关联",
        )

    def _delete_summary(self, summary_id: int) -> None:
        self._apply(
            lambda: self.store.delete_summary(summary_id),
            "已删除总结",
        )

    def _add_tag(
        self,
        summary_id: int,
        entry: Gtk.Entry,
        category_dropdown: Gtk.DropDown,
    ) -> None:
        name = entry.get_text().strip()
        category_index = _selected_index(category_dropdown)
        category = (
            TAG_CATEGORIES[category_index]
            if 0 <= category_index < len(TAG_CATEGORIES)
            else "theme"
        )
        try:
            added = self.store.add_summary_tag(
                summary_id, name, category, source="user"
            )
        except Exception as exc:
            self.host.notify(str(exc))
            return
        if not added:
            self.host.notify("这条总结已经关联了这个 tag")
            return
        self.host.notify("已添加 tag，等待确认")
        self._tag_form_summary_id = None
        self.refresh()
        self._notify_changed()

    def _edit_summary(self, summary_id: int) -> None:
        self._editing_summary_id = summary_id
        self._tag_form_summary_id = None
        self._render()

    def _cancel_edit(self) -> None:
        self._editing_summary_id = None
        self._render()

    def _save_summary_edit(
        self,
        summary_id: int,
        kind_dropdown: Gtk.DropDown,
        text_view: Gtk.TextView,
    ) -> None:
        kind_index = _selected_index(kind_dropdown)
        kind = (
            SUMMARY_KINDS[kind_index]
            if 0 <= kind_index < len(SUMMARY_KINDS)
            else "event"
        )
        buffer = text_view.get_buffer()
        body = buffer.get_text(
            buffer.get_start_iter(), buffer.get_end_iter(), False
        )
        try:
            changed = self.store.update_summary(
                summary_id, kind=kind, body=body
            )
        except Exception as exc:
            self.host.notify(str(exc))
            return
        self._editing_summary_id = None
        self.refresh()
        if changed:
            self.host.notify("总结已更新，并回到待确认")
            self._notify_changed()

    def _accept_merge_suggestion(self, suggestion_id: int) -> None:
        self._apply(
            lambda: self.store.resolve_tag_merge_suggestion(
                suggestion_id, accept=True
            ),
            "已合并 tag",
        )

    def _dismiss_merge_suggestion(self, suggestion_id: int) -> None:
        self._apply(
            lambda: self.store.resolve_tag_merge_suggestion(
                suggestion_id, accept=False
            ),
            "已忽略归组建议",
        )

    def _open_tag_form(self, summary_id: int) -> None:
        self._tag_form_summary_id = summary_id
        self._editing_summary_id = None
        self._render()

    def _cancel_tag_form(self) -> None:
        self._tag_form_summary_id = None
        self._render()

    def _apply(self, action: Callable[[], Any], success: str) -> None:
        try:
            action()
        except Exception as exc:
            self.host.notify(str(exc))
            return
        self.host.notify(success)
        self.refresh()
        self._notify_changed()


# ---------------------------------------------------------------------------
# 线索


class ThreadView(Gtk.Box):
    """Browse logical tags, their timelines and their history."""

    def __init__(
        self,
        store: DiaryStore,
        host: Any,
        open_source: Callable[[date], None],
        today: Callable[[], date],
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.store = store
        self.host = host
        self._open_source = open_source
        self._today = today
        self.add_css_class("diem-view-content")
        self.set_hexpand(True)
        self.set_vexpand(True)
        self._query = ""
        self._selected_group_id: int | None = None
        self._expanded_results: set[str] = set()
        self._suppress_search = False
        self._search_source = 0
        self._show_unused = False
        self._suppress_unused_toggle = False
        self._header = self._build_header()
        self._content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        self.append(self._header)
        self.append(self._content)
        self.connect("destroy", self._on_destroy)
        self._render_dynamic()

    def _build_header(self) -> Gtk.Widget:
        header = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        header.append(_view_head("线索"))
        self._search_entry = Gtk.SearchEntry()
        self._search_entry.set_placeholder_text("搜索")
        self._search_entry.set_hexpand(True)
        self._search_entry.connect("search-changed", self._on_search_changed)
        self._search_entry.connect("activate", self._on_search_activate)
        controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        controls.append(self._search_entry)
        self._unused_toggle = Gtk.CheckButton(label="包含闲置标签")
        self._unused_toggle.set_active(self._show_unused)
        self._unused_toggle.connect("toggled", self._on_unused_toggled)
        controls.append(self._unused_toggle)
        header.append(controls)
        return header

    # ------------------------------------------------------------------
    # State, snapshot and scrolling

    def refresh(self) -> None:
        self._sync_search_entry()
        self._render_dynamic()

    def snapshot(self) -> dict[str, object]:
        return {
            "query": self._query,
            "selected_group_id": self._selected_group_id,
            "expanded": sorted(self._expanded_results),
            "show_unused": self._show_unused,
            "scroll": self._current_scroll(),
        }

    def restore(self, snapshot: dict[str, object]) -> None:
        self._query = str(snapshot.get("query") or "")
        selected = snapshot.get("selected_group_id")
        self._selected_group_id = int(selected) if selected is not None else None
        expanded = snapshot.get("expanded")
        self._expanded_results = (
            {str(key) for key in expanded} if isinstance(expanded, list) else set()
        )
        self._show_unused = bool(snapshot.get("show_unused"))
        self._sync_unused_toggle()
        self._sync_search_entry()
        try:
            scroll = float(snapshot.get("scroll") or 0.0)
        except (TypeError, ValueError):
            scroll = 0.0
        self._render_dynamic(restore_scroll=scroll)

    def _sync_search_entry(self) -> None:
        if self._search_entry.get_text().strip() == self._query:
            return
        self._suppress_search = True
        self._search_entry.set_text(self._query)
        self._suppress_search = False

    def _cancel_search_timer(self) -> None:
        if self._search_source:
            GLib.source_remove(self._search_source)
            self._search_source = 0

    def _sync_unused_toggle(self) -> None:
        if self._suppress_unused_toggle:
            return
        self._suppress_unused_toggle = True
        self._unused_toggle.set_active(self._show_unused)
        self._suppress_unused_toggle = False

    def _on_unused_toggled(self, button: Gtk.CheckButton) -> None:
        if self._suppress_unused_toggle:
            return
        self._show_unused = bool(button.get_active())
        self._render_dynamic(reset_scroll=True)

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        if self._suppress_search:
            return
        query = entry.get_text().strip()
        if query == self._query:
            return
        self._query = query
        self._selected_group_id = None
        self._cancel_search_timer()
        self._search_source = GLib.timeout_add(180, self._apply_search)

    def _on_search_activate(self, entry: Gtk.SearchEntry) -> None:
        self._cancel_search_timer()
        self._query = entry.get_text().strip()
        self._selected_group_id = None
        self._render_dynamic(reset_scroll=True)

    def _apply_search(self) -> bool:
        self._search_source = 0
        self._render_dynamic(reset_scroll=True)
        return False

    def _find_scroller(self) -> Gtk.ScrolledWindow | None:
        widget: Gtk.Widget | None = self.get_parent()
        while widget is not None:
            if isinstance(widget, Gtk.ScrolledWindow):
                return widget
            widget = widget.get_parent()
        return None

    def _current_scroll(self) -> float:
        scroller = self._find_scroller()
        if scroller is None:
            return 0.0
        return float(scroller.get_vadjustment().get_value())

    def _restore_scroll(self, value: float) -> bool:
        scroller = self._find_scroller()
        if scroller is not None:
            scroller.get_vadjustment().set_value(value)
        return False

    def _render_dynamic(
        self,
        *,
        reset_scroll: bool = False,
        restore_scroll: float | None = None,
    ) -> None:
        scroller = self._find_scroller()
        keep: float | None = None
        if restore_scroll is not None:
            keep = restore_scroll
        elif not reset_scroll and scroller is not None:
            keep = float(scroller.get_vadjustment().get_value())
        clear(self._content)
        self._build_dynamic()
        if keep is not None and keep > 0:
            GLib.idle_add(self._restore_scroll, keep)

    def _on_destroy(self, _widget: Gtk.Widget) -> None:
        self._cancel_search_timer()

    def _open_tag(self, group_id: int) -> None:
        self._selected_group_id = group_id
        self._render_dynamic(reset_scroll=True)

    def _back_to_overview(self) -> None:
        self._selected_group_id = None
        self._render_dynamic(reset_scroll=True)

    def _toggle_result(self, key: str) -> None:
        if key in self._expanded_results:
            self._expanded_results.remove(key)
        else:
            self._expanded_results.add(key)
        self._render_dynamic()

    # ------------------------------------------------------------------
    # Dynamic content

    def _build_dynamic(self) -> None:
        if self._selected_group_id is not None:
            self._build_tag_detail(self._content, self._selected_group_id)
        elif self._query:
            self._build_search(self._content)
        else:
            self._build_overview(self._content)

    def _build_overview(self, parent: Gtk.Box) -> None:
        today = self._today()
        try:
            tags = self.store.list_tags(include_unused=self._show_unused)
            today_groups = self.store.day_tag_groups(today)
        except Exception as exc:
            self.host.notify(f"读取线索失败：{exc}")
            parent.append(_empty_card("线索读取失败", str(exc)))
            return

        if not tags and not today_groups:
            parent.append(_empty_card("暂无线索"))
            return

        if tags:
            panel = _panel()
            panel.append(_section_title("标签"))
            flow = _flow_box()
            for tag in tags:
                if not isinstance(tag, dict):
                    continue
                group_id = int(tag.get("group_id") or 0)
                name = str(tag.get("name") or "未命名 tag")
                category = _category_label(tag.get("category"))
                state = str(tag.get("state") or "pending")
                label_text = f"{name} · {category} · 已确认出现 {int(tag.get('occurrence_count') or 0)} 次"
                if state == "pending":
                    label_text = f"{name} · {category} · 待确认"
                button = Gtk.Button(label=label_text)
                button.add_css_class("diem-tag-pill")
                button.set_halign(Gtk.Align.START)
                button.connect(
                    "clicked",
                    lambda _button, target=group_id: self._open_tag(target),
                )
                flow.append(button)
            panel.append(flow)
            parent.append(panel)

        parent.append(_section_title("今天的线索"))
        if not today_groups:
            parent.append(_empty_card("今天还没有 tag"))
            return
        for group in today_groups:
            if not isinstance(group, dict):
                continue
            group_id = int(group.get("group_id") or 0)
            panel = self._line_panel(group, today)
            parent.append(panel)

    def _line_panel(
        self, group: dict[str, object], today: date
    ) -> Gtk.Widget:
        group_id = int(group.get("group_id") or 0)
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        panel.add_css_class("diem-line-panel")
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
        name = _label(str(group.get("name") or "未命名 tag"), "diem-line-title")
        name.set_hexpand(True)
        head.append(name)
        head.append(
            _label(_category_label(group.get("category")), "diem-kind")
        )
        if str(group.get("state") or "") == "pending":
            head.append(_badge("tag 待确认"))
        head.append(
            _label(
                f"已确认出现 {int(group.get('occurrence_count') or 0)} 次",
                "diem-date-meta",
            )
        )
        head.append(
            _button(
                "查看 tag 详情",
                lambda target=group_id: self._open_tag(target),
            )
        )
        panel.append(head)
        try:
            timeline = self.store.tag_timeline(group_id)
        except Exception as exc:
            self.host.notify(f"读取 tag 时间轴失败：{exc}")
            panel.append(_empty_hint(str(exc)))
            return panel
        _append_timeline(panel, timeline, today, self._open_source)
        return panel

    def _build_search(self, parent: Gtk.Box) -> None:
        try:
            result = self.store.search(
                self._query, include_unused=self._show_unused
            )
        except Exception as exc:
            self.host.notify(f"搜索失败：{exc}")
            parent.append(_empty_card("搜索失败", str(exc)))
            return
        parent.append(_section_title(f"搜索「{self._query}」"))
        tags = result.get("tags")
        tag_results = [
            item for item in tags if isinstance(item, dict)
        ] if isinstance(tags, list) else []
        parent.append(_section_title("tag"))
        if tag_results:
            for tag in tag_results:
                parent.append(self._search_tag_card(tag))
        else:
            parent.append(_empty_hint("没有匹配的 tag。"))

        summaries = result.get("summaries")
        summary_results = [
            item for item in summaries if isinstance(item, dict)
        ] if isinstance(summaries, list) else []
        parent.append(_section_title("总结条目"))
        if summary_results:
            for item in summary_results:
                parent.append(self._search_summary_card(item))
        else:
            parent.append(_empty_hint("没有匹配的总结条目。"))

    def _search_tag_card(self, tag: dict[str, object]) -> Gtk.Widget:
        group_id = int(tag.get("group_id") or 0)
        card = _panel()
        card.add_css_class("diem-result-card")
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
        name = _label(str(tag.get("name") or "未命名 tag"), "diem-tag-name")
        name.set_hexpand(True)
        head.append(name)
        head.append(
            _label(_category_label(tag.get("category")), "diem-kind")
        )
        if str(tag.get("state") or "") == "pending":
            head.append(_badge("待确认"))
        head.append(
            _button(
                "查看 tag 详情",
                lambda target=group_id: self._open_tag(target),
            )
        )
        card.append(head)
        aliases = tag.get("aliases")
        if isinstance(aliases, list) and aliases:
            card.append(
                _label(
                    "别名：" + "、".join(str(alias) for alias in aliases),
                    "diem-date-meta",
                    wrap=True,
                )
            )
        card.append(
            _label(
                f"已确认出现 {int(tag.get('occurrence_count') or 0)} 次",
                "diem-date-meta",
            )
        )
        match = tag.get("match")
        if isinstance(match, dict):
            reasons: list[str] = []
            if match.get("name"):
                reasons.append("名称/别名命中")
            if match.get("summary"):
                reasons.append("tag 总结命中")
            if reasons:
                card.append(
                    _label(" · ".join(reasons), "diem-date-meta")
                )
        return card

    def _search_summary_card(self, item: dict[str, object]) -> Gtk.Widget:
        day = _item_day(item)
        raw_id = item.get("id")
        summary_id = int(raw_id) if raw_id is not None else None
        key = self._summary_result_key(item)
        expanded = key in self._expanded_results
        card = _panel()
        card.add_css_class("diem-result-card")
        head = Gtk.Button()
        head.add_css_class("diem-result-head")
        header_content = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=7
        )
        header_content.append(
            _label(_date_text(day), "diem-result-date")
        )
        header_content.append(_label(_kind_label(item.get("kind")), "diem-kind"))
        if str(item.get("state") or "") == "pending":
            header_content.append(_badge("未确认"))
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        header_content.append(spacer)
        header_content.append(_label("收起" if expanded else "展开", "diem-date-meta"))
        head.set_child(header_content)
        head.connect(
            "clicked", lambda _button, target=key: self._toggle_result(target)
        )
        card.append(head)
        body = str(item.get("body") or "").strip()
        if not expanded:
            card.append(
                _label(
                    self._snippet(body) if body else "原文命中；尚未生成总结。",
                    "diem-result-snippet",
                    wrap=True,
                )
            )
            return card
        if body:
            card.append(_label(body, "diem-result-body", wrap=True))
        tags = item.get("tags")
        if isinstance(tags, list) and tags:
            tag_row = Gtk.FlowBox()
            tag_row.set_selection_mode(Gtk.SelectionMode.NONE)
            tag_row.set_column_spacing(5)
            tag_row.set_row_spacing(5)
            tag_row.set_max_children_per_line(6)
            for tag in tags:
                if not isinstance(tag, dict):
                    continue
                group_id = int(tag.get("group_id") or 0)
                name = str(tag.get("name") or "未命名 tag")
                label = name
                if str(tag.get("link_state") or "") == "pending":
                    label = f"{name} · 关联待确认"
                tag_button = Gtk.Button(label=label)
                tag_button.add_css_class("diem-tag-pill")
                tag_button.set_halign(Gtk.Align.START)
                tag_button.connect(
                    "clicked",
                    lambda _button, target=group_id: self._open_tag(target),
                )
                tag_row.append(tag_button)
            card.append(tag_row)
        match = item.get("match")
        if isinstance(match, dict):
            reasons = []
            if match.get("summary"):
                reasons.append("总结正文命中")
            if match.get("source"):
                reasons.append("原文命中")
            if reasons:
                card.append(_label(" · ".join(reasons), "diem-date-meta"))
        card.append(
            _button(
                "打开原文",
                lambda target=day: self._open_source(target),
            )
        )
        return card

    @staticmethod
    def _summary_result_key(item: dict[str, object]) -> str:
        raw_id = item.get("id")
        if raw_id is None:
            return f"source:{_item_day(item).isoformat()}"
        return f"summary:{int(raw_id)}"

    @staticmethod
    def _snippet(text: str) -> str:
        compact = " ".join(text.split())
        if len(compact) <= 160:
            return compact
        return compact[:160].rstrip() + "…"

    # ------------------------------------------------------------------
    # Tag detail and history

    def _build_tag_detail(self, parent: Gtk.Box, group_id: int) -> None:
        try:
            history = self.store.tag_history(group_id)
        except Exception as exc:
            self.host.notify(f"读取 tag 详情失败：{exc}")
            parent.append(
                _button("返回", self._back_to_overview)
            )
            parent.append(_empty_card("无法读取 tag 详情", str(exc)))
            return
        group = history.get("group")
        if not isinstance(group, dict):
            group = {}
        name = str(history.get("name") or group.get("name") or "未命名 tag")
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        top.append(_button("返回", self._back_to_overview))
        title = _label(name, "diem-tag-detail-title")
        title.set_hexpand(True)
        top.append(title)
        state = str(history.get("state") or group.get("state") or "")
        if state == "pending":
            top.append(_badge("tag 待确认"))
        elif state == "confirmed":
            top.append(_badge("已确认", "confirmed"))
        parent.append(top)
        parent.append(
            _label(
                f"{_category_label(history.get('category'))} · "
                f"已确认出现 {int(history.get('occurrence_count') or 0)} 次",
                "diem-date-meta",
            )
        )

        versions = history.get("versions")
        version_list = [
            version for version in versions if isinstance(version, dict)
        ] if isinstance(versions, list) else []
        parent.append(_section_title("当前 tag 总结"))
        current = history.get("current_tag_summary")
        if isinstance(current, dict):
            current_box = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL, spacing=5
            )
            current_box.add_css_class("diem-tag-summary")
            current_box.append(
                _label(
                    str(current.get("body") or ""),
                    "diem-tag-summary-body",
                    wrap=True,
                )
            )
            current_box.append(
                _label(
                    "来源 {count} 条 · 最后检查 {checked} 条 · {created}".format(
                        count=int(current.get("source_count") or 0),
                        checked=int(current.get("last_checked_count") or 0),
                        created=_timestamp_text(current.get("created_at")),
                    ),
                    "diem-date-meta",
                )
            )
            parent.append(current_box)
        else:
            parent.append(_empty_card("暂无 tag 总结"))

        if version_list:
            version_expander = Gtk.Expander()
            version_expander.add_css_class("diem-history-branch")
            version_expander.set_label_widget(
                _label(
                    f"版本历史 · {len(version_list)} 个版本",
                    "diem-fold-title",
                )
            )
            version_expander.set_expanded(False)
            version_box = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL, spacing=8
            )
            for version in version_list:
                item = Gtk.Box(
                    orientation=Gtk.Orientation.VERTICAL, spacing=3
                )
                item.add_css_class("diem-version-card")
                item.append(
                    _label(
                        str(version.get("body") or ""),
                        "diem-version-body",
                        wrap=True,
                    )
                )
                item.append(
                    _label(
                        "来源 {count} 条 · 最后检查 {checked} 条 · {created}".format(
                            count=int(version.get("source_count") or 0),
                            checked=int(version.get("last_checked_count") or 0),
                            created=_timestamp_text(version.get("created_at")),
                        ),
                        "diem-date-meta",
                    )
                )
                version_box.append(item)
            version_expander.set_child(version_box)
            parent.append(version_expander)

        parent.append(self._group_info(history, group_id))

        timeline = history.get("timeline")
        timeline_items = [
            item for item in timeline if isinstance(item, dict)
        ] if isinstance(timeline, list) else []
        parent.append(_section_title("时间轴"))
        _append_timeline(parent, timeline_items, self._today(), self._open_source)

        alias_branches = history.get("alias_branches")
        alias_list = [
            branch for branch in alias_branches if isinstance(branch, dict)
        ] if isinstance(alias_branches, list) else []
        children = history.get("children")
        child_list = [
            child for child in children if isinstance(child, dict)
        ] if isinstance(children, list) else []
        if alias_list or child_list:
            parent.append(_section_title("历史树"))
            for branch in alias_list:
                parent.append(self._alias_branch(branch))
            for child in child_list:
                parent.append(self._history_branch(child))

    def _group_info(self, history: dict[str, object], group_id: int) -> Gtk.Widget:
        panel = _panel()
        panel.append(_section_title("组播信息"))
        aliases = history.get("aliases")
        alias_names = []
        if isinstance(aliases, list):
            for alias in aliases:
                if isinstance(alias, dict):
                    alias_names.append(str(alias.get("name") or ""))
                else:
                    alias_names.append(str(alias))
        if alias_names:
            panel.append(
                _label(
                    "别名：" + "、".join(alias_names),
                    "diem-date-meta",
                    wrap=True,
                )
            )
        else:
            panel.append(_label("暂无别名", "diem-date-meta"))
        events = history.get("events")
        if isinstance(events, list) and events:
            for event in events:
                if isinstance(event, dict):
                    panel.append(
                        _label(
                            self._event_text(event),
                            "diem-history-event",
                            wrap=True,
                        )
                    )
        panel.append(self._management(group_id, history))
        return panel

    def _management(self, group_id: int, history: dict[str, object]) -> Gtk.Widget:
        expander = Gtk.Expander()
        expander.add_css_class("diem-history-branch")
        expander.set_label_widget(
            _label("管理这条线", "diem-fold-title")
        )
        expander.set_expanded(False)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        content.add_css_class("diem-management")
        current_name = str(history.get("name") or "")
        rename_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        rename_entry = Gtk.Entry()
        rename_entry.set_text(current_name)
        rename_entry.set_hexpand(True)
        rename_row.append(_label("改名", "diem-date-meta"))
        rename_row.append(rename_entry)
        rename_row.append(
            _button(
                "保存名称",
                lambda: self._rename_group(group_id, rename_entry),
            )
        )
        content.append(rename_row)

        category_options = [TAG_CATEGORY_LABELS[key] for key in TAG_CATEGORIES]
        current_category = str(history.get("category") or "theme")
        selected_category = (
            TAG_CATEGORIES.index(current_category)
            if current_category in TAG_CATEGORIES
            else 0
        )
        category_row = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=6
        )
        category_dropdown = _dropdown(category_options, selected_category)
        category_row.append(_label("分类", "diem-date-meta"))
        category_row.append(category_dropdown)
        category_row.append(
            _button(
                "应用分类",
                lambda: self._set_category(group_id, category_dropdown),
            )
        )
        content.append(category_row)

        state = str(history.get("state") or "")
        state_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        if state == "pending":
            state_row.append(
                _button(
                    "确认 tag",
                    lambda: self._confirm_tag(group_id),
                )
            )
        else:
            state_row.append(
                _button(
                    "设为待确认",
                    lambda: self._set_tag_state(group_id, "pending"),
                )
            )
        at_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        at_row.append(
            _button(
                "删除这条线",
                lambda: self._delete_group(group_id),
                "diem-button-danger",
            )
        )
        content.append(state_row)
        content.append(at_row)

        try:
            other_groups = [
                tag for tag in self.store.list_tags(include_unused=True)
                if isinstance(tag, dict)
                and int(tag.get("group_id") or 0) != group_id
            ]
        except Exception as exc:
            other_groups = []
            content.append(_empty_hint(f"读取可合并的 tag 失败：{exc}"))
        if other_groups:
            merge_options = [
                f"{tag.get('name')}（{int(tag.get('occurrence_count') or 0)}）"
                for tag in other_groups
            ]
            merge_row = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL, spacing=6
            )
            merge_dropdown = _dropdown(merge_options, 0)
            merge_row.append(_label("并入当前线", "diem-date-meta"))
            merge_row.append(merge_dropdown)
            merge_row.append(
                _button(
                    "合并",
                    lambda: self._merge_into(
                        group_id, merge_dropdown, other_groups
                    ),
                )
            )
            content.append(merge_row)
        expander.set_child(content)
        return expander

    def _alias_branch(self, branch: dict[str, object]) -> Gtk.Widget:
        expander = Gtk.Expander()
        expander.add_css_class("diem-history-branch")
        expander.set_label_widget(
            _label(
                f"旧名称 · {branch.get('name') or '未命名'}",
                "diem-fold-title",
            )
        )
        expander.set_expanded(False)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        joined = _timestamp_text(branch.get("joined_at"))
        left = branch.get("left_at")
        meta = f"加入于 {joined}"
        if left:
            meta += f" · 离开于 {_timestamp_text(left)}"
        content.append(_label(meta, "diem-date-meta"))
        timeline = branch.get("timeline")
        items = [
            item for item in timeline if isinstance(item, dict)
        ] if isinstance(timeline, list) else []
        _append_timeline(content, items, self._today(), self._open_source)
        expander.set_child(content)
        return expander

    def _history_branch(self, node: dict[str, object]) -> Gtk.Widget:
        expander = Gtk.Expander()
        expander.add_css_class("diem-history-branch")
        expander.set_label_widget(
            _label(
                f"历史来源 · {node.get('name') or '未命名'}",
                "diem-fold-title",
            )
        )
        expander.set_expanded(False)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        meta_parts = []
        if node.get("merged_at"):
            meta_parts.append(f"并入于 {_timestamp_text(node.get('merged_at'))}")
        if node.get("category"):
            meta_parts.append(f"分类：{_category_label(node.get('category'))}")
        if node.get("state"):
            meta_parts.append(
                "待确认" if str(node.get("state")) == "pending" else "已确认"
            )
        if meta_parts:
            content.append(_label(" · ".join(meta_parts), "diem-date-meta"))
        aliases = node.get("aliases")
        if isinstance(aliases, list) and aliases:
            alias_names = [
                str(alias.get("name") or "") if isinstance(alias, dict) else str(alias)
                for alias in aliases
            ]
            content.append(
                _label(
                    "旧名称：" + "、".join(alias_names),
                    "diem-date-meta",
                    wrap=True,
                )
            )
        snapshot = node.get("tag_summary")
        if isinstance(snapshot, dict):
            content.append(
                _label(
                    "旧 tag 总结快照",
                    "diem-date-meta",
                )
            )
            content.append(
                _label(
                    str(snapshot.get("body") or ""),
                    "diem-version-body",
                    wrap=True,
                )
            )
        events = node.get("events")
        if isinstance(events, list):
            for event in events:
                if isinstance(event, dict):
                    content.append(
                        _label(
                            self._event_text(event),
                            "diem-history-event",
                            wrap=True,
                        )
                    )
        timeline = node.get("timeline")
        items = [
            item for item in timeline if isinstance(item, dict)
        ] if isinstance(timeline, list) else []
        _append_timeline(content, items, self._today(), self._open_source)
        children = node.get("children")
        if isinstance(children, list):
            for child in children:
                if isinstance(child, dict):
                    content.append(self._history_branch(child))
        expander.set_child(content)
        return expander

    @staticmethod
    def _event_text(event: dict[str, object]) -> str:
        kind = str(event.get("event_type") or "")
        created = _timestamp_text(event.get("created_at"))
        if kind == "rename":
            return (
                f"改名：{event.get('old_name') or '—'} → "
                f"{event.get('new_name') or '—'} · {created}"
            )
        if kind == "category":
            return (
                "分类："
                f"{_category_label(event.get('old_category'))} → "
                f"{_category_label(event.get('new_category'))} · {created}"
            )
        return f"{kind} · {created}"

    # ------------------------------------------------------------------
    # Thread actions

    def _save_group_action(
        self,
        action: Callable[[], Any],
        success: str,
    ) -> None:
        try:
            action()
        except Exception as exc:
            self.host.notify(str(exc))
            return
        self.host.notify(success)
        self._render_dynamic(reset_scroll=True)

    def _rename_group(self, group_id: int, entry: Gtk.Entry) -> None:
        self._save_group_action(
            lambda: self.store.rename_tag(group_id, entry.get_text()),
            "tag 名称已更新",
        )

    def _set_category(
        self, group_id: int, dropdown: Gtk.DropDown
    ) -> None:
        index = _selected_index(dropdown)
        category = (
            TAG_CATEGORIES[index]
            if 0 <= index < len(TAG_CATEGORIES)
            else "theme"
        )
        self._save_group_action(
            lambda: self.store.set_tag_category(group_id, category),
            "tag 分类已更新",
        )

    def _set_tag_state(self, group_id: int, state: str) -> None:
        self._save_group_action(
            lambda: self.store.set_tag_state(group_id, state),
            "tag 状态已更新",
        )

    def _confirm_tag(self, group_id: int) -> None:
        self._save_group_action(
            lambda: self.store.confirm_tag(group_id),
            "tag 已确认",
        )

    def _merge_into(
        self,
        group_id: int,
        dropdown: Gtk.DropDown,
        other_groups: list[dict[str, object]],
    ) -> None:
        index = _selected_index(dropdown)
        if not (0 <= index < len(other_groups)):
            return
        source = int(other_groups[index].get("group_id") or 0)
        if not source:
            return
        self._save_group_action(
            lambda: self.store.merge_tags(source, group_id),
            "已将来源并入当前线",
        )

    def _delete_group(self, group_id: int) -> None:
        try:
            self.store.delete_tag(group_id)
        except Exception as exc:
            self.host.notify(str(exc))
            return
        self.host.notify("已删除这条线")
        self._selected_group_id = None
        self._render_dynamic(reset_scroll=True)


__all__ = ["TidyView", "ThreadView", "timeline_sections"]
