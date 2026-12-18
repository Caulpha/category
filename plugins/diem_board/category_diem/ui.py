"""Diem's native GTK4 diary page."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

from .dates import WEEKDAY_SHORT, month_grid, month_start, shift_month, weekday_name
from .store import DiarySealedError, DiaryStore
from .style import clear, ensure_css
from .views import EchoView, ThreadView, TidyView

_SIDEBAR_WIDTH = 252


class DiaryPage(Gtk.Box):
    """The diary page with four in-page views and a calendar/history rail.

    The top bar switches between 今天, 整理, 回声 and 线索.  The calendar and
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
        self._history_dates: list[date] = []
        self._view: Any | None = None
        self._view_name = "today"
        self._destroyed = False
        self._rollover_source = 0
        self._nav_buttons: dict[str, Gtk.Button] = {}
        self._view_host: Gtk.Box
        self._days_grid: Gtk.Grid
        self._history: Gtk.ListBox
        self._date_label: Gtk.Label
        self._mode_label: Gtk.Label
        self._month_label: Gtk.Label
        self._today_button: Gtk.Button
        self._seal_button: Gtk.Button
        self._seal_revealer: Gtk.Revealer
        self._stack: Gtk.Stack
        self._tidy_badge: Gtk.Label
        self._tidy_view: TidyView
        self._echo_view: EchoView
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
        self._tidy_view = TidyView(self.store, self.host, self._open_source)
        self._stack.add_named(self._scroll(self._tidy_view), "tidy")
        self._echo_view = EchoView(
            self.store, self.host, self._open_source, lambda: self._today
        )
        self._stack.add_named(self._scroll(self._echo_view), "echo")
        self._thread_view = ThreadView()
        self._stack.add_named(self._scroll(self._thread_view), "thread")
        self.append(self._stack)
        self._update_nav_active()

    def _build_topbar(self) -> Gtk.Widget:
        topbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        topbar.add_css_class("diem-topbar")

        brand = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        brand.set_valign(Gtk.Align.CENTER)
        name = Gtk.Label(label="回声", xalign=0)
        name.add_css_class("diem-brand-name")
        subtitle = Gtk.Label(label="DIEM · 日记", xalign=0)
        subtitle.add_css_class("diem-brand-sub")
        brand.append(name)
        brand.append(subtitle)
        topbar.append(brand)

        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        topbar.append(spacer)

        nav = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        nav.set_valign(Gtk.Align.CENTER)
        for view_name, text, tooltip in (
            ("today", "今天", "今天"),
            ("tidy", "整理", "待你确认的候选词与总结词"),
            ("echo", "回声", "被触发时才出现的回声"),
            ("thread", "线索", "被触发时才浮现的线索"),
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
            button.set_tooltip_text(tooltip)
            button.connect(
                "clicked", lambda _button, target=view_name: self._switch_view(target)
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
        kicker = Gtk.Label(label="TODAY · 封存", xalign=0)
        kicker.add_css_class("diem-kicker")
        header.append(kicker)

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
        self._today_button.set_tooltip_text("回到今天的日记")
        self._today_button.connect("clicked", self._go_today)
        row.append(self._today_button)

        self._seal_button = Gtk.Button(label="封存")
        self._seal_button.add_css_class("diem-button")
        self._seal_button.set_visible(False)
        self._seal_button.set_tooltip_text("封存之后不可修改")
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
        sidebar.set_vexpand(True)

        month_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        previous = Gtk.Button(label="‹")
        previous.add_css_class("diem-nav")
        previous.set_tooltip_text("上个月")
        previous.connect("clicked", lambda _button: self._shift_month(-1))
        self._month_label = Gtk.Label()
        self._month_label.add_css_class("diem-month")
        self._month_label.set_hexpand(True)
        self._month_label.set_halign(Gtk.Align.CENTER)
        following = Gtk.Button(label="›")
        following.add_css_class("diem-nav")
        following.set_tooltip_text("下个月")
        following.connect("clicked", lambda _button: self._shift_month(1))
        today_button = Gtk.Button(label="今天")
        today_button.add_css_class("diem-today-button")
        today_button.set_tooltip_text("回到今天的日记")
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

        self._history = Gtk.ListBox()
        self._history.add_css_class("diem-list")
        self._history.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self._history.set_activate_on_single_click(True)
        self._history.connect("row-activated", self._on_history_activated)
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)
        scroller.set_child(self._history)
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
        self._build_month_days()
        self._build_history()
        self._refresh_nav_badge()

    def _refresh_nav_badge(self) -> None:
        try:
            count = self.store.pending_count()
        except Exception:
            self._tidy_badge.set_visible(False)
            return
        self._tidy_badge.set_text(str(count))
        self._tidy_badge.set_visible(count > 0)

    def _build_month_days(self) -> None:
        clear(self._days_grid)
        for index, day in enumerate(month_grid(self._month)):
            row, column = divmod(index, 7)
            self._days_grid.attach(self._day_button(day), column, row, 1, 1)

    def _day_button(self, day: date) -> Gtk.Widget:
        marked = day in self._marked
        editable = self._is_editable(day)
        allowed = editable or marked
        button = Gtk.Button()
        button.add_css_class("diem-day")
        if day.month != self._month.month or day.year != self._month.year:
            button.add_css_class("diem-day-other")
        if day == self._today:
            button.add_css_class("diem-day-today")
        if day == self._selected:
            button.add_css_class("diem-day-selected")
        button.set_hexpand(True)
        button.set_sensitive(allowed)

        overlay = Gtk.Overlay()
        number = Gtk.Label(label=str(day.day))
        number.set_halign(Gtk.Align.START)
        number.set_valign(Gtk.Align.START)
        number.set_margin_start(4)
        number.set_margin_top(2)
        overlay.set_child(number)
        if marked:
            mark = Gtk.Label()
            mark.set_markup("<small>✓</small>")
            mark.add_css_class("diem-day-mark")
            mark.set_halign(Gtk.Align.END)
            mark.set_valign(Gtk.Align.END)
            mark.set_margin_end(2)
            mark.set_margin_bottom(1)
            overlay.add_overlay(mark)
        button.set_child(overlay)

        if editable:
            button.set_tooltip_text(
                "今天 · 编辑" if day == self._today else "昨天 · 编辑"
            )
        elif marked:
            button.set_tooltip_text("浏览（只读）")
        if allowed:
            button.connect("clicked", lambda _button, target=day: self._open_day(target))
        return button

    def _build_history(self) -> None:
        self._history.remove_all()
        if not self._history_dates:
            empty = Gtk.ListBoxRow()
            empty.set_selectable(False)
            empty.set_activatable(False)
            label = Gtk.Label(label="还没有历史日记", xalign=0)
            label.add_css_class("diem-empty")
            empty.set_child(label)
            self._history.append(empty)
            return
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
        elif self._view_name == "echo":
            self._echo_view.refresh()
        elif self._view_name == "thread":
            self._thread_view.refresh()
        return True

    # ------------------------------------------------------------------
    # View switching and editing rules

    def _switch_view(self, name: str) -> bool:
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
        if name == "tidy":
            self._tidy_view.refresh()
        elif name == "echo":
            self._echo_view.refresh()
        elif name == "thread":
            self._thread_view.refresh()
        self._stack.set_visible_child_name(name)
        self._view_name = name
        self._update_nav_active()
        if name == "today":
            self._refresh_sidebar()
            self._update_header(self._is_editable(self._selected))
        return True

    def _update_nav_active(self) -> None:
        for name, button in self._nav_buttons.items():
            if name == self._view_name:
                button.add_css_class("active")
            else:
                button.remove_css_class("active")

    def _open_source(self, day: date) -> None:
        if self._view_name != "today" and not self._switch_view("today"):
            return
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
        if not (self._is_editable(day) or day in self._marked):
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
            self._notify_error("这篇日记不存在")
            self._refresh_sidebar()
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
        self._view = view
        self._view_host.append(view)
        self._selected = day
        if self._month.year != day.year or self._month.month != day.month:
            self._month = month_start(day)
        self._update_header(editable)
        self._refresh_sidebar()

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
            if day == self._today - timedelta(days=1):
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
            self.store.seal(day)
        except Exception as exc:
            self.host.notify(f"封存失败：{exc}")
            return
        self._seal_revealer.set_reveal_child(False)
        self._switch_to(day)
        self.host.notify(f"已封存 {day.month}月{day.day}日的日记")

    def _on_view_saved(self, day: date) -> None:
        try:
            self.store.sync_from_cache(day)
        except Exception as exc:
            self.host.notify(f"保存日记到数据库失败：{exc}")
        if not self._destroyed:
            self._refresh_sidebar()

    def _show_message(self, message: str) -> None:
        clear(self._view_host)
        label = Gtk.Label(label=message, xalign=0, wrap=True)
        label.add_css_class("diem-message")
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

    def _on_destroy(self, _widget: Gtk.Widget) -> None:
        if self._rollover_source:
            GLib.source_remove(self._rollover_source)
            self._rollover_source = 0
        self._destroyed = True


__all__ = ["DiaryPage"]
