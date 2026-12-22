"""Diem's native GTK4 diary page."""

from __future__ import annotations

import threading
from dataclasses import replace
from datetime import date, timedelta
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib, Gtk

from .dates import WEEKDAY_SHORT, month_grid, month_start, shift_month, weekday_name
from .generation import (
    AISettings,
    GenerationService,
    PLUGIN_NAME,
    SETTING_ENABLED,
)
from .model import DiaryValidationError
from .store import DiarySealedError, DiaryStore
from .style import clear, ensure_css
from .views import ThreadView, TidyView

_SIDEBAR_WIDTH = 252


class DiaryPage(Gtk.Box):
    """The diary page with three in-page views and a calendar/history rail.

    The top bar switches between 今天, 整理 and 线索.  The calendar and
    non-empty history list belong to 今天; older non-empty days open there in
    a read-only rendering.  Switching away from a dirty 今天 view first tries
    to save it, and refuses the switch if the editor has not finished saving.
    """

    def __init__(
        self,
        page_context: Any,
        *,
        store: DiaryStore | None = None,
        today: date | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.context = page_context
        self.host = page_context.host
        self._refresh_theme_css()
        self.store = store if store is not None else DiaryStore()
        self._today = today or date.today()
        self._selected = self._today
        self._month = month_start(self._today)
        self._marked: set[date] = set()
        self._event_days: set[date] = set()
        self._history_dates: list[date] = []
        self._dialogs: list[Gtk.Window] = []
        self._view: Any | None = None
        self._view_name = "today"
        self._destroyed = False
        self._rollover_source = 0
        self._ai_running = False
        self._ai_pending = False
        self._ai_retry_source = 0
        self._ai_failure_count = 0
        self._ai_state = "disabled"
        self._ai_message = ""
        self._ai_mode = "auto"
        self._nav_buttons: dict[str, Gtk.Button] = {}
        self._navigation_history: list[
            tuple[str, dict[str, object] | None]
        ] = []
        self._view_host: Gtk.Box
        self._days_grid: Gtk.Grid
        self._history: Gtk.ListBox
        self._history_separator: Gtk.Separator
        self._history_scroller: Gtk.ScrolledWindow
        self._event_title: Gtk.Label
        self._event_list: Gtk.Box
        self._event_scroller: Gtk.ScrolledWindow
        self._date_label: Gtk.Label
        self._mode_label: Gtk.Label
        self._month_label: Gtk.Label
        self._today_button: Gtk.Button
        self._back_button: Gtk.Button
        self._seal_button: Gtk.Button
        self._seal_revealer: Gtk.Revealer
        self._stack: Gtk.Stack
        self._tidy_badge: Gtk.Label
        self._tidy_view: TidyView
        self._thread_view: ThreadView

        self.add_css_class("diem-page")
        self.set_hexpand(True)
        self.set_vexpand(True)
        self.connect("destroy", self._on_destroy)

        load_error = ""
        try:
            self.store.ensure_ready()
            self.store.seal_due(self._today)
        except Exception as exc:
            load_error = f"无法打开日记数据库：{exc}"
        self._build_page()
        if load_error:
            self._show_message(load_error)
            return
        if self.store.last_error:
            self.host.notify(self.store.last_error)
        self._switch_to(self._today)
        if today is None:
            self._rollover_source = GLib.timeout_add_seconds(
                60, self._check_day_rollover
            )
        self._schedule_ai()

    def _theme_name(self) -> str:
        return str(getattr(self.host, "theme", "light"))

    def _theme_tokens(self) -> dict[str, str]:
        getter = getattr(self.host, "theme_tokens", None)
        if callable(getter):
            try:
                return dict(getter())
            except Exception:
                return {}
        return {}

    def _refresh_theme_css(self) -> None:
        ensure_css(self._theme_tokens(), self._theme_name())

    def apply_theme(self) -> None:
        self._refresh_theme_css()

    # ------------------------------------------------------------------
    # Page construction

    def _build_page(self) -> None:
        self.append(self._build_topbar())

        self._stack = Gtk.Stack()
        self._stack.set_hexpand(True)
        self._stack.set_vexpand(True)
        self._stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)

        self._stack.add_named(self._build_today(), "today")
        self._tidy_view = TidyView(
            self.store,
            self.host,
            self._open_source,
            on_changed=self._on_tidy_changed,
            ai_enabled=self._current_ai_enabled(),
            on_ai_toggle=self._on_ai_toggle,
            on_retidy=self._retidy_previews,
        )
        self._stack.add_named(self._scroll(self._tidy_view), "tidy")
        self._thread_view = ThreadView(
            self.store, self.host, self._open_source, lambda: self._today
        )
        self._stack.add_named(self._scroll(self._thread_view), "thread")
        self.append(self._stack)
        self._update_nav_active()

    def _build_topbar(self) -> Gtk.Widget:
        topbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        topbar.add_css_class("diem-topbar")

        name = Gtk.Label(label="Diem", xalign=0)
        name.add_css_class("diem-brand-name")
        name.set_valign(Gtk.Align.CENTER)
        topbar.append(name)

        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        topbar.append(spacer)

        nav = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        nav.set_valign(Gtk.Align.CENTER)
        for view_name, text in (
            ("today", "今天"),
            ("tidy", "整理"),
            ("thread", "线索"),
        ):
            if view_name == "tidy":
                button = Gtk.Button()
                child = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
                child.append(Gtk.Label(label=text))
                badge = Gtk.Label(label="0")
                badge.add_css_class("diem-tab-badge")
                badge.set_visible(False)
                child.append(badge)
                button.set_child(child)
                self._tidy_badge = badge
            else:
                button = Gtk.Button(label=text)
            button.add_css_class("diem-tab")
            button.set_valign(Gtk.Align.CENTER)
            button.connect(
                "clicked",
                lambda _button, target=view_name: self._on_nav_clicked(target),
            )
            nav.append(button)
            self._nav_buttons[view_name] = button
        topbar.append(nav)
        return topbar

    def _scroll(self, child: Gtk.Widget) -> Gtk.Widget:
        scroller = Gtk.ScrolledWindow()
        scroller.add_css_class("diem-view-scroll")
        scroller.set_hexpand(True)
        scroller.set_vexpand(True)
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_child(child)
        return scroller

    def _build_today(self) -> Gtk.Widget:
        today_page = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        today_page.add_css_class("diem-today")
        today_page.set_hexpand(True)
        today_page.set_vexpand(True)

        main = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        main.set_hexpand(True)
        main.set_vexpand(True)
        main.append(self._build_today_header())
        main.append(self._build_seal_confirm())
        self._view_host = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self._view_host.set_hexpand(True)
        self._view_host.set_vexpand(True)
        main.append(self._view_host)
        today_page.append(main)
        today_page.append(self._build_sidebar())
        self._update_header(self._is_editable(self._selected))
        return today_page

    def _build_today_header(self) -> Gtk.Widget:
        header = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        header.add_css_class("diem-today-header")

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self._date_label = Gtk.Label(xalign=0)
        self._date_label.add_css_class("diem-today-date")
        self._mode_label = Gtk.Label(xalign=0)
        self._mode_label.add_css_class("diem-mode")
        row.append(self._date_label)
        row.append(self._mode_label)

        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        row.append(spacer)

        self._today_button = Gtk.Button(label="回到今天")
        self._today_button.add_css_class("diem-button")
        self._today_button.set_visible(False)
        self._today_button.connect("clicked", self._go_today)
        row.append(self._today_button)

        self._back_button = Gtk.Button(label="返回")
        self._back_button.add_css_class("diem-button")
        self._back_button.set_visible(False)
        self._back_button.connect("clicked", self._go_back)
        row.append(self._back_button)

        self._seal_button = Gtk.Button(label="封存")
        self._seal_button.add_css_class("diem-button")
        self._seal_button.set_visible(False)
        self._seal_button.connect("clicked", self._ask_seal)
        row.append(self._seal_button)

        header.append(row)
        return header

    def _build_seal_confirm(self) -> Gtk.Widget:
        revealer = Gtk.Revealer()
        revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        revealer.set_transition_duration(160)
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        bar.add_css_class("diem-seal-confirm")
        label = Gtk.Label(
            label="封存后这篇日记将不可修改。确定封存昨天的日记吗？",
            xalign=0,
            wrap=True,
        )
        label.add_css_class("diem-seal-confirm-label")
        label.set_hexpand(True)
        bar.append(label)

        cancel = Gtk.Button(label="取消")
        cancel.add_css_class("diem-button")
        cancel.connect("clicked", self._cancel_seal)
        bar.append(cancel)

        confirm = Gtk.Button(label="确定封存")
        confirm.add_css_class("diem-button")
        confirm.add_css_class("diem-button-primary")
        confirm.connect("clicked", self._confirm_seal)
        bar.append(confirm)

        revealer.set_child(bar)
        revealer.set_reveal_child(False)
        self._seal_revealer = revealer
        return revealer

    def _build_sidebar(self) -> Gtk.Widget:
        sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        sidebar.add_css_class("diem-sidebar")
        sidebar.set_size_request(_SIDEBAR_WIDTH, -1)
        sidebar.set_hexpand(False)
        sidebar.set_vexpand(True)

        month_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        previous = Gtk.Button(label="‹")
        previous.add_css_class("diem-nav")
        previous.connect("clicked", lambda _button: self._shift_month(-1))
        self._month_label = Gtk.Label()
        self._month_label.add_css_class("diem-month")
        self._month_label.set_hexpand(True)
        self._month_label.set_halign(Gtk.Align.CENTER)
        following = Gtk.Button(label="›")
        following.add_css_class("diem-nav")
        following.connect("clicked", lambda _button: self._shift_month(1))
        today_button = Gtk.Button(label="今天")
        today_button.add_css_class("diem-today-button")
        today_button.connect("clicked", self._go_today)
        month_bar.append(previous)
        month_bar.append(self._month_label)
        month_bar.append(following)
        month_bar.append(today_button)
        sidebar.append(month_bar)

        weekdays = Gtk.Grid()
        weekdays.set_column_homogeneous(True)
        weekdays.set_column_spacing(2)
        for column, text in enumerate(WEEKDAY_SHORT):
            label = Gtk.Label(label=text, xalign=0.5)
            label.add_css_class("diem-weekday")
            label.set_hexpand(True)
            label.set_halign(Gtk.Align.CENTER)
            weekdays.attach(label, column, 0, 1, 1)
        sidebar.append(weekdays)

        self._days_grid = Gtk.Grid()
        self._days_grid.set_column_homogeneous(True)
        self._days_grid.set_row_homogeneous(True)
        self._days_grid.set_column_spacing(2)
        self._days_grid.set_row_spacing(2)
        sidebar.append(self._days_grid)

        sidebar.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))

        event_section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        event_section.add_css_class("diem-event-section")
        event_head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._event_title = Gtk.Label(xalign=0)
        self._event_title.add_css_class("diem-event-heading")
        self._event_title.set_hexpand(True)
        event_head.append(self._event_title)
        add_event = Gtk.Button(label="添加事件")
        add_event.add_css_class("diem-button")
        add_event.add_css_class("diem-event-add")
        add_event.connect("clicked", self._add_event_clicked)
        event_head.append(add_event)
        event_section.append(event_head)
        self._event_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        event_scroller = Gtk.ScrolledWindow()
        event_scroller.set_policy(
            Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC
        )
        event_scroller.set_propagate_natural_height(True)
        event_scroller.set_max_content_height(230)
        event_scroller.set_child(self._event_list)
        event_scroller.set_visible(False)
        self._event_scroller = event_scroller
        event_section.append(event_scroller)
        sidebar.append(event_section)

        self._history_separator = Gtk.Separator(
            orientation=Gtk.Orientation.HORIZONTAL
        )
        self._history_separator.set_visible(False)
        sidebar.append(self._history_separator)

        self._history = Gtk.ListBox()
        self._history.add_css_class("diem-list")
        self._history.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self._history.set_activate_on_single_click(True)
        self._history.connect("row-activated", self._on_history_activated)
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)
        scroller.set_child(self._history)
        scroller.set_visible(False)
        self._history_scroller = scroller
        sidebar.append(scroller)
        return sidebar

    # ------------------------------------------------------------------
    # Calendar and history rail

    def _refresh_sidebar(self) -> None:
        self._month_label.set_text(f"{self._month.year}年{self._month.month}月")
        try:
            self._marked = self.store.nonempty_dates()
            self._history_dates = self.store.history_dates(self._today)
        except Exception as exc:
            self._marked = set()
            self._history_dates = []
            self.host.notify(f"读取日记列表失败：{exc}")
        try:
            days = month_grid(self._month)
            self._event_days = self.store.calendar_event_dates(days[0], days[-1])
        except Exception:
            self._event_days = set()
        self._build_month_days()
        self._refresh_event_list()
        self._build_history()
        self._refresh_nav_badge()

    def _refresh_event_list(self) -> None:
        self._event_title.set_text(
            f"{self._selected.month}月{self._selected.day}日 · 日程"
        )
        clear(self._event_list)
        try:
            events = self.store.calendar_events(self._selected)
        except Exception as exc:
            self._event_scroller.set_visible(False)
            self.host.notify(f"读取日程失败：{exc}")
            return
        if not events:
            self._event_scroller.set_visible(False)
            return
        self._event_scroller.set_visible(True)
        for event in events:
            self._event_list.append(self._event_card(event))

    def _event_card(self, event: dict[str, object]) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        card.add_css_class("diem-event")
        title = Gtk.Label(label=str(event["title"]), xalign=0, wrap=True)
        title.add_css_class("diem-event-title")
        card.append(title)

        start = str(event.get("start_time") or "")
        end = str(event.get("end_time") or "")
        if start and end:
            time_text = f"{start}–{end}"
        elif start:
            time_text = start
        else:
            time_text = "全天"
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        meta = Gtk.Label(label=time_text, xalign=0)
        meta.add_css_class("diem-event-meta")
        meta.set_hexpand(True)
        row.append(meta)
        edit = Gtk.Button(label="编辑")
        edit.add_css_class("diem-event-action")
        edit.connect(
            "clicked",
            lambda _button, item=event: self._open_event_dialog(
                self._event_day(item), item
            ),
        )
        row.append(edit)
        delete = Gtk.Button(label="删除")
        delete.add_css_class("diem-event-action")
        delete.add_css_class("diem-event-action-danger")
        delete.connect(
            "clicked",
            lambda _button, item=event: self._confirm_delete_event(item),
        )
        row.append(delete)
        card.append(row)

        note = str(event.get("note") or "").strip()
        if note:
            note_label = Gtk.Label(label=note, xalign=0, wrap=True)
            note_label.add_css_class("diem-event-note")
            card.append(note_label)
        return card

    @staticmethod
    def _event_day(event: dict[str, object]) -> date:
        value = event.get("day")
        return value if isinstance(value, date) else date.fromisoformat(str(value))

    def _add_event_clicked(self, _button: Gtk.Button | None = None) -> None:
        self._open_event_dialog(self._selected)

    def _confirm_delete_event(
        self,
        event: dict[str, object],
        *,
        parent: Gtk.Window | None = None,
        on_deleted: Any | None = None,
    ) -> None:
        window = self._new_dialog("删除事件", 360, parent=parent)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.add_css_class("diem-dialog")
        box.set_margin_top(14)
        box.set_margin_bottom(14)
        box.set_margin_start(16)
        box.set_margin_end(16)
        window.set_child(box)
        message = Gtk.Label(
            label=f"确定删除“{event.get('title', '')}”吗？",
            xalign=0,
            wrap=True,
        )
        box.append(message)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        buttons.append(spacer)
        cancel = Gtk.Button(label="取消")
        cancel.add_css_class("diem-button")
        cancel.connect("clicked", lambda _button: window.close())
        buttons.append(cancel)
        confirm = Gtk.Button(label="删除")
        confirm.add_css_class("diem-button")
        confirm.add_css_class("diem-button-danger")
        buttons.append(confirm)

        def delete() -> None:
            try:
                self.store.delete_calendar_event(int(event["id"]))
            except Exception as exc:
                self.host.notify(f"删除事件失败：{exc}")
                return
            window.close()
            if callable(on_deleted):
                on_deleted()
            self._refresh_sidebar()

        confirm.connect("clicked", lambda _button: delete())
        box.append(buttons)
        window.set_default_widget(cancel)
        window.present()

    def _open_event_dialog(
        self,
        day: date,
        event: dict[str, object] | None = None,
    ) -> None:
        window = self._new_dialog("编辑事件" if event else "添加事件", 430)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.add_css_class("diem-dialog")
        box.set_margin_top(14)
        box.set_margin_bottom(14)
        box.set_margin_start(16)
        box.set_margin_end(16)
        window.set_child(box)

        heading = Gtk.Label(
            label=f"{day.year}年{day.month}月{day.day}日 {weekday_name(day)}",
            xalign=0,
        )
        heading.add_css_class("diem-dialog-title")
        box.append(heading)

        title_entry = Gtk.Entry()
        title_entry.set_text(str(event.get("title", "")) if event else "")
        box.append(self._dialog_field("标题", title_entry, required=True))

        time_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        start_entry = Gtk.Entry()
        start_entry.set_width_chars(8)
        start_entry.set_text(
            str(event.get("start_time", "")) if event else ""
        )
        end_entry = Gtk.Entry()
        end_entry.set_width_chars(10)
        end_entry.set_text(str(event.get("end_time", "")) if event else "")
        time_row.append(self._dialog_field("开始", start_entry))
        time_row.append(self._dialog_field("结束", end_entry))
        box.append(time_row)

        note_view = Gtk.TextView()
        note_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        note_view.set_accepts_tab(False)
        note_buffer = note_view.get_buffer()
        if event:
            note_buffer.set_text(str(event.get("note", "")))
        note_scroller = Gtk.ScrolledWindow()
        note_scroller.add_css_class("diem-dialog-note")
        note_scroller.set_policy(
            Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC
        )
        note_scroller.set_min_content_height(72)
        note_scroller.set_max_content_height(130)
        note_scroller.set_child(note_view)
        box.append(self._dialog_field("备注", note_scroller))

        error_label = Gtk.Label(xalign=0, wrap=True)
        error_label.add_css_class("diem-dialog-error")
        error_label.set_visible(False)
        box.append(error_label)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        if event is not None:
            remove = Gtk.Button(label="删除事件")
            remove.add_css_class("diem-button")
            remove.add_css_class("diem-button-danger")
            remove.connect(
                "clicked",
                lambda _button: self._confirm_delete_event(
                    event,
                    parent=window,
                    on_deleted=window.close,
                ),
            )
            buttons.append(remove)
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        buttons.append(spacer)
        cancel = Gtk.Button(label="取消")
        cancel.add_css_class("diem-button")
        cancel.connect("clicked", lambda _button: window.close())
        buttons.append(cancel)
        save = Gtk.Button(label="保存")
        save.add_css_class("diem-button")
        save.add_css_class("diem-button-primary")
        buttons.append(save)

        def submit(_button: Gtk.Button | None = None) -> None:
            error_label.set_visible(False)
            buffer = note_view.get_buffer()
            note = buffer.get_text(
                buffer.get_start_iter(), buffer.get_end_iter(), False
            )
            try:
                if event is None:
                    self.store.add_calendar_event(
                        day,
                        title_entry.get_text(),
                        start_time=start_entry.get_text(),
                        end_time=end_entry.get_text(),
                        note=note,
                    )
                else:
                    self.store.update_calendar_event(
                        int(event["id"]),
                        title=title_entry.get_text(),
                        start_time=start_entry.get_text(),
                        end_time=end_entry.get_text(),
                        note=note,
                    )
            except DiaryValidationError as exc:
                error_label.set_text(str(exc))
                error_label.set_visible(True)
                return
            except Exception as exc:
                error_label.set_text(f"保存失败：{exc}")
                error_label.set_visible(True)
                return
            window.close()
            self._refresh_sidebar()

        save.connect("clicked", submit)
        title_entry.connect("activate", lambda _entry: submit())
        start_entry.connect("activate", lambda _entry: submit())
        end_entry.connect("activate", lambda _entry: submit())
        box.append(buttons)
        window.set_default_widget(save)
        title_entry.grab_focus()
        window.present()

    def _dialog_field(
        self,
        label_text: str,
        widget: Gtk.Widget,
        *,
        required: bool = False,
    ) -> Gtk.Widget:
        field = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        label = Gtk.Label(xalign=0)
        label.set_markup(
            f"<small>{label_text}{' *' if required else ''}</small>"
        )
        label.add_css_class("diem-dialog-label")
        field.append(label)
        widget.set_hexpand(True)
        field.append(widget)
        return field

    def _new_dialog(
        self,
        title: str,
        width: int = 420,
        *,
        parent: Gtk.Window | None = None,
    ) -> Gtk.Window:
        window = Gtk.Window()
        window.set_title(title)
        window.set_modal(True)
        window.set_default_size(width, -1)
        target = parent if isinstance(parent, Gtk.Window) else self.get_root()
        if isinstance(target, Gtk.Window):
            window.set_transient_for(target)
        window.connect("close-request", self._forget_dialog)
        escape = Gtk.EventControllerKey()
        escape.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)

        def close_on_escape(
            _controller: Gtk.EventControllerKey,
            keyval: int,
            _keycode: int,
            _state: Gdk.ModifierType,
        ) -> bool:
            if keyval == Gdk.KEY_Escape:
                window.close()
                return True
            return False

        escape.connect("key-pressed", close_on_escape)
        window.add_controller(escape)
        self._dialogs.append(window)
        return window

    def _forget_dialog(self, window: Gtk.Window) -> bool:
        if window in self._dialogs:
            self._dialogs.remove(window)
        return False

    def _refresh_nav_badge(self) -> None:
        try:
            count = self.store.pending_count()
        except Exception:
            self._tidy_badge.set_visible(False)
            return
        self._tidy_badge.set_text(str(count))
        self._tidy_badge.set_visible(count > 0)

    # ------------------------------------------------------------------
    # Optional background AI generation

    def _set_ai_status(self, state: str, message: str) -> None:
        self._ai_state = state
        self._ai_message = message
        if self._destroyed:
            return
        try:
            self._tidy_view.set_ai_status(state, message)
        except Exception:
            pass

    def _read_ai_settings(self) -> AISettings:
        getter = getattr(self.host, "plugin_settings", None)
        if not callable(getter):
            raise RuntimeError("宿主未提供插件设置")
        return AISettings.from_mapping(getter(PLUGIN_NAME) or {})

    def _current_ai_enabled(self) -> bool:
        try:
            return self._read_ai_settings().enabled
        except Exception:
            return False

    def _cancel_ai_retry(self) -> None:
        if self._ai_retry_source:
            GLib.source_remove(self._ai_retry_source)
            self._ai_retry_source = 0

    def _on_ai_toggle(self, enabled: bool) -> None:
        if self._destroyed:
            return
        self.host.update_plugin_settings(
            PLUGIN_NAME, {SETTING_ENABLED: bool(enabled)}
        )
        if enabled:
            self._schedule_ai()
            return
        self._cancel_ai_retry()
        self._ai_pending = False
        if not self._ai_running:
            self._set_ai_status("disabled", "")

    def _retidy_previews(self) -> None:
        if self._destroyed:
            return
        if self._ai_running:
            self.host.notify("AI 整理正在进行中")
            return
        try:
            settings = self._read_ai_settings()
        except Exception as exc:
            self.host.notify(f"读取 AI 设置失败：{exc}")
            return
        manual = replace(settings, enabled=True)
        if not manual.available:
            self.host.notify("请先在 Diem 设置中填写 API 地址和模型")
            return
        try:
            service = GenerationService(self.store, manual)
        except Exception as exc:
            self.host.notify(f"重新整理启动失败：{exc}")
            return
        self._cancel_ai_retry()
        self._start_ai_job(service, mode="preview", message="重新整理中…")

    def _start_ai_job(
        self,
        service: GenerationService,
        *,
        mode: str,
        message: str,
    ) -> None:
        self._ai_running = True
        self._ai_pending = False
        self._ai_mode = mode
        self._set_ai_status("running", message)

        def worker() -> None:
            report: dict[str, object] | None = None
            error = ""
            try:
                if mode == "preview":
                    report = service.retidy_previews()
                else:
                    report = service.run_once()
            except Exception as exc:
                # Remote generation is optional.  A provider error must never
                # interrupt editing or confirming diary content.
                error = str(exc) or exc.__class__.__name__
            GLib.idle_add(self._on_ai_finished, error, report)

        threading.Thread(
            target=worker,
            name="diem-generation",
            daemon=True,
        ).start()

    def _schedule_ai(self) -> None:
        if self._destroyed:
            return
        try:
            settings = self._read_ai_settings()
        except Exception as exc:
            self._cancel_ai_retry()
            self._ai_pending = False
            self._set_ai_status("failed", f"读取 AI 设置失败：{exc}")
            return
        if not settings.enabled or not settings.available:
            self._cancel_ai_retry()
            self._ai_pending = False
            self._set_ai_status("disabled", "")
            return
        if self._ai_running:
            self._ai_pending = True
            return
        if self._ai_retry_source:
            self._ai_pending = True
            return
        try:
            service = GenerationService(self.store, settings)
        except Exception as exc:
            self._set_ai_status("failed", f"AI 整理启动失败：{exc}")
            return
        self._start_ai_job(service, mode="auto", message="整理中…")

    def _on_ai_finished(
        self,
        error: str = "",
        report: dict[str, object] | None = None,
    ) -> bool:
        self._ai_running = False
        mode = self._ai_mode
        if self._destroyed:
            return False
        errors: list[str] = []
        if error:
            errors.append(error)
        elif report:
            raw_errors = report.get("errors")
            if isinstance(raw_errors, list):
                errors.extend(
                    str(item)
                    for item in raw_errors
                    if str(item).strip()
                )
        if errors:
            message = errors[0].strip() or "提供者返回错误"
            if len(message) > 180:
                message = message[:177] + "..."
            if mode == "preview":
                prefix = (
                    f"重新整理有 {len(errors)} 项失败"
                    if len(errors) > 1
                    else "重新整理失败"
                )
                self._set_ai_status("failed", f"{prefix}：{message}")
            else:
                self._ai_failure_count += 1
                delay = min(60 * (2 ** (self._ai_failure_count - 1)), 300)
                prefix = (
                    f"AI 整理有 {len(errors)} 项失败"
                    if len(errors) > 1
                    else "AI 整理失败"
                )
                self._set_ai_status(
                    "failed",
                    f"{prefix}：{message}；约 {delay} 秒后自动重试",
                )
                self._cancel_ai_retry()
                self._ai_retry_source = GLib.timeout_add_seconds(
                    delay, self._retry_ai
                )
        else:
            self._ai_failure_count = 0
            self._set_ai_status("idle", "")
        self._refresh_nav_badge()
        if self._view_name == "tidy":
            try:
                self._tidy_view.refresh_if_idle()
            except Exception:
                pass
        if self._ai_pending and (not errors or mode == "preview"):
            self._ai_pending = False
            self._schedule_ai()
        return False

    def _retry_ai(self) -> bool:
        self._ai_retry_source = 0
        if self._destroyed:
            return False
        self._schedule_ai()
        return False

    def _on_tidy_changed(self) -> None:
        self._refresh_nav_badge()
        self._schedule_ai()

    def _build_month_days(self) -> None:
        clear(self._days_grid)
        for index, day in enumerate(month_grid(self._month)):
            row, column = divmod(index, 7)
            self._days_grid.attach(self._day_button(day), column, row, 1, 1)

    def _day_button(self, day: date) -> Gtk.Widget:
        marked = day in self._marked
        has_events = day in self._event_days
        button = Gtk.Button()
        button.add_css_class("diem-day")
        if day.month != self._month.month or day.year != self._month.year:
            button.add_css_class("diem-day-other")
        if day == self._today:
            button.add_css_class("diem-day-today")
        if day == self._selected:
            button.add_css_class("diem-day-selected")
        button.set_hexpand(True)
        button.set_sensitive(True)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        content.set_halign(Gtk.Align.CENTER)
        content.set_valign(Gtk.Align.CENTER)
        number = Gtk.Label(label=str(day.day))
        number.add_css_class("diem-day-number")
        number.set_halign(Gtk.Align.CENTER)
        content.append(number)

        marks = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        marks.set_halign(Gtk.Align.CENTER)
        marks.set_size_request(-1, 10)
        if marked:
            mark = Gtk.Label(label="✓")
            mark.add_css_class("diem-day-mark")
            marks.append(mark)
        if has_events:
            event_dot = Gtk.Label(label="●")
            event_dot.add_css_class("diem-day-event-dot")
            marks.append(event_dot)
        content.append(marks)
        button.set_child(content)

        button.connect("clicked", lambda _button, target=day: self._open_day(target))
        return button

    def _build_history(self) -> None:
        self._history.remove_all()
        if not self._history_dates:
            self._history_separator.set_visible(False)
            self._history_scroller.set_visible(False)
            return
        self._history_separator.set_visible(True)
        self._history_scroller.set_visible(True)
        for day in self._history_dates:
            row = Gtk.ListBoxRow()
            row.add_css_class("diem-entry")
            content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            title_text = (
                f"{day.month}月{day.day}日"
                if day.year == self._today.year
                else f"{day.year}年{day.month}月{day.day}日"
            )
            title = Gtk.Label(label=title_text, xalign=0)
            title.add_css_class("diem-entry-title")
            subtitle = Gtk.Label(
                label=(
                    "昨天"
                    if day == self._today - timedelta(days=1)
                    else weekday_name(day)
                ),
                xalign=0,
            )
            subtitle.add_css_class("diem-entry-sub")
            content.append(title)
            content.append(subtitle)
            row.set_child(content)
            self._history.append(row)
        if self._selected in self._history_dates:
            index = self._history_dates.index(self._selected)
            row = self._history.get_row_at_index(index)
            if row is not None:
                self._history.select_row(row)

    def _on_history_activated(self, _listbox: Gtk.ListBox, row: Gtk.ListBoxRow) -> None:
        index = row.get_index()
        if 0 <= index < len(self._history_dates):
            self._open_day(self._history_dates[index])

    def _shift_month(self, delta: int) -> None:
        self._month = shift_month(self._month, delta)
        self._refresh_sidebar()

    def _go_today(self, _button: Gtk.Button | None = None) -> None:
        self._seal_revealer.set_reveal_child(False)
        today = date.today()
        changed = today != self._today
        self._today = today
        self._month = month_start(today)
        self._refresh_sidebar()
        self._open_day(today, force=changed)
        try:
            self.store.seal_due(today)
        except Exception as exc:
            self.host.notify(f"更新封存状态失败：{exc}")
        self._refresh_sidebar()

    def _check_day_rollover(self) -> bool:
        """Advance the page when the local date changes while it stays open."""

        if self._destroyed:
            return False
        today = date.today()
        if today == self._today:
            return True
        if self.dirty:
            try:
                self.save()
            except Exception as exc:
                self.host.notify(f"保存当前日记失败：{exc}")
            if self.dirty:
                return True
        try:
            self.store.seal_due(today)
        except Exception as exc:
            self.host.notify(f"更新封存状态失败：{exc}")
            return True
        self._today = today
        self._seal_revealer.set_reveal_child(False)
        selected = self._selected
        editable = self._is_editable(selected)
        current_read_only = bool(getattr(self._view, "read_only", not editable))
        if current_read_only != (not editable):
            self._switch_to(selected)
        else:
            self._update_header(editable)
        self._refresh_sidebar()
        if self._view_name == "tidy":
            self._tidy_view.refresh()
        elif self._view_name == "thread":
            self._thread_view.refresh()
        self._update_back_button()
        self._schedule_ai()
        return True

    # ------------------------------------------------------------------
    # View switching and editing rules

    def _on_nav_clicked(self, name: str) -> None:
        self._navigation_history.clear()
        self._switch_view(name)
        self._update_back_button()

    def _switch_view(self, name: str, *, refresh: bool = True) -> bool:
        if name == self._view_name:
            return True
        if self._view_name == "today" and self.dirty:
            try:
                self.save()
            except Exception as exc:
                self.host.notify(f"保存当前日记失败：{exc}")
            if self.dirty:
                self.host.notify("正在保存当前日记，请稍后再切换")
                return False
        self._seal_revealer.set_reveal_child(False)
        if refresh:
            if name == "tidy":
                self._tidy_view.refresh()
            elif name == "thread":
                self._thread_view.refresh()
        self._stack.set_visible_child_name(name)
        self._view_name = name
        self._update_nav_active()
        if name == "today":
            self._refresh_sidebar()
            self._update_header(self._is_editable(self._selected))
        self._update_back_button()
        return True

    def _update_back_button(self) -> None:
        if self._view_name == "today" and self._navigation_history:
            origin = self._navigation_history[-1][0]
            self._back_button.set_label(
                "返回线索" if origin == "thread" else "返回整理"
            )
            self._back_button.set_visible(True)
        else:
            self._back_button.set_visible(False)

    def _go_back(self, _button: Gtk.Button | None = None) -> None:
        if not self._navigation_history:
            return
        origin, snapshot = self._navigation_history.pop()
        if not self._switch_view(origin, refresh=False):
            self._navigation_history.append((origin, snapshot))
            self._update_back_button()
            return
        if origin == "thread":
            if snapshot is not None:
                self._thread_view.restore(snapshot)
            else:
                self._thread_view.refresh()
        elif origin == "tidy":
            self._tidy_view.refresh()
        self._update_back_button()

    def _update_nav_active(self) -> None:
        for name, button in self._nav_buttons.items():
            if name == self._view_name:
                button.add_css_class("active")
            else:
                button.remove_css_class("active")

    def _open_source(self, day: date) -> None:
        origin = self._view_name
        if origin == "today":
            self._open_day(day)
            return
        snapshot = (
            self._thread_view.snapshot() if origin == "thread" else None
        )
        if not self._switch_view("today"):
            return
        self._navigation_history.append((origin, snapshot))
        self._update_back_button()
        self._open_day(day)

    def _is_editable(self, day: date) -> bool:
        if day not in (self._today, self._today - timedelta(days=1)):
            return False
        try:
            return not self.store.is_sealed(day)
        except Exception:
            return False

    def _open_day(self, day: date, *, force: bool = False) -> None:
        if not force and day == self._selected and self._view is not None:
            return
        self._seal_revealer.set_reveal_child(False)
        if self.dirty:
            try:
                self.save()
            except Exception as exc:
                self.host.notify(f"保存当前日记失败：{exc}")
            if self.dirty:
                self.host.notify("正在保存当前日记，请稍后再切换")
                return
        self._switch_to(day)

    def _switch_to(self, day: date) -> None:
        editable = self._is_editable(day)
        try:
            path = (
                self.store.ensure_day(day)
                if editable
                else self.store.materialize(day)
            )
        except DiarySealedError as exc:
            self._notify_error(f"无法编辑这篇日记：{exc}")
            return
        except Exception as exc:
            self._notify_error(f"无法读取日记数据库：{exc}")
            return
        if path is None:
            self._show_empty_day(day)
            return
        try:
            view = self.host.embed_multae(
                str(path),
                read_only=not editable,
                lock_title=True,
                show_editor=editable,
                on_saved=lambda target=day: self._on_view_saved(target),
            )
        except Exception as exc:
            self._notify_error(f"无法打开日记：{exc}")
            return
        self._remove_view()
        self._view = view
        self._view_host.append(view)
        self._selected = day
        if self._month.year != day.year or self._month.month != day.month:
            self._month = month_start(day)
        self._update_header(editable)
        self._refresh_sidebar()

    def _remove_view(self) -> None:
        old = self._view
        if old is not None:
            self._view = None
            self._view_host.remove(old)
            cleanup = getattr(old, "cleanup_webviews", None)
            if callable(cleanup):
                try:
                    cleanup()
                except Exception:
                    pass
        else:
            clear(self._view_host)

    def _show_empty_day(self, day: date) -> None:
        self._remove_view()
        self._selected = day
        if self._month.year != day.year or self._month.month != day.month:
            self._month = month_start(day)
        self._show_message(
            "这一天还没有日记。",
            empty=True,
        )
        self._refresh_sidebar()
        self._update_header(False)

    def _update_header(self, editable: bool) -> None:
        day = self._selected
        self._date_label.set_text(
            f"{day.year}年{day.month}月{day.day}日 {weekday_name(day)}"
        )
        if editable:
            if day == self._today:
                mode = "今天 · 编辑"
            elif day == self._today - timedelta(days=1):
                mode = "昨天 · 编辑"
            else:
                mode = "编辑"
        else:
            mode = "只读"
            if day not in self._marked:
                mode = "无日记"
            elif day == self._today - timedelta(days=1):
                try:
                    if self.store.is_sealed(day):
                        mode = "昨天 · 已封存"
                except Exception:
                    pass
        self._mode_label.set_text(mode)
        self._today_button.set_visible(day != self._today)
        sealable = (
            editable
            and day == self._today - timedelta(days=1)
            and self._view_name == "today"
        )
        self._seal_button.set_visible(sealable)
        if not sealable:
            self._seal_revealer.set_reveal_child(False)
        self._update_back_button()

    def _ask_seal(self, _button: Gtk.Button | None = None) -> None:
        if not self._seal_button.get_visible():
            return
        self._seal_revealer.set_reveal_child(True)

    def _cancel_seal(self, _button: Gtk.Button | None = None) -> None:
        self._seal_revealer.set_reveal_child(False)

    def _confirm_seal(self, _button: Gtk.Button | None = None) -> None:
        day = self._selected
        if (
            day != self._today - timedelta(days=1)
            or not self._is_editable(day)
        ):
            self._seal_revealer.set_reveal_child(False)
            return
        if self.dirty:
            try:
                self.save()
            except Exception as exc:
                self.host.notify(f"保存当前日记失败：{exc}")
            if self.dirty:
                self.host.notify("正在保存当前日记，请稍后再封存")
                return
        try:
            sealed = self.store.seal(day)
            state = self.store.state_for(day)
        except Exception as exc:
            self.host.notify(f"封存失败：{exc}")
            return
        self._seal_revealer.set_reveal_child(False)
        if state is None:
            self._show_empty_day(day)
            return
        self._switch_to(day)
        if sealed:
            self.host.notify(f"已封存 {day.month}月{day.day}日的日记")
            self._schedule_ai()

    def _on_view_saved(self, day: date) -> None:
        try:
            self.store.sync_from_cache(day)
        except Exception as exc:
            self.host.notify(f"保存日记到数据库失败：{exc}")
        if not self._destroyed:
            self._refresh_sidebar()
            self._schedule_ai()

    def _show_message(self, message: str, *, empty: bool = False) -> None:
        clear(self._view_host)
        label = Gtk.Label(
            label=message,
            xalign=0.5 if empty else 0,
            wrap=True,
        )
        label.add_css_class("diem-empty-day" if empty else "diem-message")
        if empty:
            label.set_hexpand(True)
            label.set_valign(Gtk.Align.CENTER)
            label.set_vexpand(True)
        self._view_host.append(label)

    def _notify_error(self, message: str) -> None:
        self.host.notify(message)
        if self._view is None and self._view_host.get_first_child() is None:
            self._show_message(message)

    # ------------------------------------------------------------------
    # PageDocument protocol used by the window's save/close paths

    @property
    def dirty(self) -> bool:
        view = self._view
        return bool(getattr(view, "dirty", False)) if view is not None else False

    def save(self) -> None:
        view = self._view
        if view is not None:
            view.save()

    # PageViewControls: let the application's Ctrl+E/Ctrl+Q shortcuts reach
    # the embedded multae view while Diem is the current plugin page.

    def toggle_editor(self) -> bool:
        if self._view_name != "today" or self._view is None:
            return False
        if not self._is_editable(self._selected):
            return False
        toggle = getattr(self._view, "_toggle_editor_expanded", None)
        if not callable(toggle):
            return False
        toggle()
        return True

    def toggle_preview(self) -> bool:
        if self._view_name != "today" or self._view is None:
            return False
        toggle = getattr(self._view, "_toggle_preview_expanded", None)
        if not callable(toggle):
            return False
        toggle()
        return True

    def _on_destroy(self, _widget: Gtk.Widget) -> None:
        if self._rollover_source:
            GLib.source_remove(self._rollover_source)
            self._rollover_source = 0
        self._cancel_ai_retry()
        self._destroyed = True
        for window in list(self._dialogs):
            window.close()
        self._dialogs.clear()


__all__ = ["DiaryPage"]
