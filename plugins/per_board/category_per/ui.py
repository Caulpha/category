"""Native GTK4 page for the per planner.

This replaces the old WebKit embedding: every control, view, drag target and
dialog is a real GTK widget.  The page keeps per's data format and behavior,
while inheriting Category's global font provider through ordinary widgets.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

from .model import (  # noqa: E402
    KIND_LABEL,
    PART_LABEL,
    WD,
    Model,
    add_days,
    days_waiting,
    dow_of,
    fmt_date,
    iso_week,
    month_of,
    shift_month,
    today_str,
    week_start_of,
    year_of,
)
from .readplan import ReadplanClient  # noqa: E402
from .store import StorageError, Store  # noqa: E402

_TABS = (
    ("week", "周"),
    ("day", "日"),
    ("month", "月"),
    ("year", "年"),
    ("progress", "进度"),
    ("reading", "阅读"),
    ("diary", "日记"),
    ("none", "无期限"),
    ("pending", "搁置"),
)
_KIND_ORDER = ("block", "day", "week", "month", "year", "prog", "none", "soon")
_PART_ORDER = ("am", "pm", "ev")
# Give the seven-day grid enough room and keep the right sidebar compact.
_SIDEBAR_DEFAULT_WIDTH = 320
_SIDEBAR_MIN_WIDTH = 260
_WEEK_VIEW_MIN_WIDTH = 600

_CSS = """
.per-root { background: #fbfbf9; color: #1c1c1a; }
.per-header { background: #ffffff; border-bottom: 1px solid #e2e2dc; padding: 8px 12px; }
.per-tab { background: transparent; border: 1px solid transparent; border-radius: 5px; padding: 4px 10px; color: #8a8a83; }
.per-tab.on { background: #eef4f0; color: #2f6f4f; border-color: #d7e6dd; font-weight: 600; }
.per-button { background: #ffffff; border: 1px solid #e2e2dc; border-radius: 5px; padding: 4px 9px; }
.per-button.on { background: #eef4f0; border-color: #d7e6dd; color: #2f6f4f; }
.per-button.primary { background: #eef4f0; border-color: #d7e6dd; color: #2f6f4f; font-weight: 600; }
.per-button.danger { color: #a33; }
.per-flat { background: transparent; border: none; padding: 0; }
.per-view { padding: 12px 14px; }
.per-sidebar { background: #fcfcfa; border-left: 1px solid #e2e2dc; padding: 12px; }
.per-hint { color: #8a8a83; }
.per-sec { color: #1c1c1a; font-weight: 600; }
.per-sep { background: #e2e2dc; min-height: 1px; }
.per-grid { background: #ffffff; border: 1px solid #e2e2dc; border-radius: 6px; }
.per-grid-header { background: #fafaf7; padding: 4px; border-right: 1px solid #e2e2dc; border-bottom: 1px solid #e2e2dc; }
.per-grid-cell { min-height: 54px; padding: 4px; border-right: 1px solid #e2e2dc; border-bottom: 1px solid #e2e2dc; }
.per-grid-cell.blocked { background: #f1f1ec; }
.per-grid-cell.editable { background: #fffaf0; }
.per-row-label { background: #fafaf7; color: #8a8a83; padding: 6px; }
.per-chip { background: #ffffff; border: 1px solid #e2e2dc; border-radius: 4px; padding: 2px 5px; }
.per-chip.sel { background: #eef4f0; border-color: #2f6f4f; }
.per-chip.done { background: #fcfcfa; color: #9a9a92; }
.per-chip.dropped { background: #fcfcfa; color: #b5b5ad; }
.per-chip.pending { border-style: dashed; color: #9a9a92; }
.per-chip.prog { border-left: 3px solid #2f6f4f; }
.per-chip.occ { border-left: 3px solid #7aa38d; }
.per-chip.read { border-left: 3px solid #6f83a8; }
.per-chip.dragging { opacity: 0.45; }
.per-badge { color: #2f6f4f; padding-left: 4px; }
.per-card { background: #ffffff; border: 1px solid #e2e2dc; border-radius: 6px; padding: 10px 12px; }
.per-actionbar { background: #fafaf7; border-top: 1px solid #e2e2dc; padding: 6px 12px; }
.per-nonebar { background: #fcfcfa; border-top: 1px solid #e2e2dc; padding: 5px 12px; }
.per-footer { background: #ffffff; border-top: 1px solid #e2e2dc; padding: 5px 12px; color: #8a8a83; }
.per-entry { border: 1px solid #e2e2dc; border-radius: 5px; padding: 4px 7px; background: #ffffff; }
.per-error { color: #a33; }
.per-diary { background: #ffffff; border: 1px solid #e2e2dc; border-radius: 6px; padding: 8px; }
.per-stat { background: #ffffff; border: 1px solid #e2e2dc; border-radius: 6px; padding: 7px 9px; }
.per-rp-title { font-weight: 700; }
.per-rp-kicker { color: #8a8a83; }
.per-rp-question { font-weight: 600; }
.per-rp-stage-current { background: #eef4f0; border-radius: 4px; }
"""

_css_provider: Gtk.CssProvider | None = None


def _ensure_css() -> None:
    global _css_provider
    if _css_provider is not None:
        return
    display = Gdk.Display.get_default()
    if display is None:
        return
    provider = Gtk.CssProvider()
    provider.load_from_data(_CSS, -1)
    Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    _css_provider = provider


def _clear(container: Gtk.Widget) -> None:
    child = container.get_first_child()
    while child is not None:
        following = child.get_next_sibling()
        container.remove(child)
        child = following


def _label(
    text: str,
    *,
    css: str = "",
    wrap: bool = False,
    selectable: bool = False,
    ellipsize: bool = False,
    xalign: float = 0.0,
) -> Gtk.Label:
    widget = Gtk.Label(label=text, xalign=xalign)
    if wrap:
        widget.set_wrap(True)
        widget.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
    if selectable:
        widget.set_selectable(True)
    if ellipsize:
        widget.set_ellipsize(Pango.EllipsizeMode.END)
        widget.set_max_width_chars(26)
    if css:
        widget.add_css_class(css)
    return widget


def _button(
    text: str,
    callback: Callable[[], None],
    *,
    css: str = "per-button",
    tooltip: str = "",
) -> Gtk.Button:
    widget = Gtk.Button(label=text)
    if css:
        widget.add_css_class(css)
    if tooltip:
        widget.set_tooltip_text(tooltip)
    widget.connect("clicked", lambda _button: callback())
    return widget


def _spacer() -> Gtk.Box:
    widget = Gtk.Box()
    widget.set_hexpand(True)
    return widget


def _separator() -> Gtk.Separator:
    separator = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
    return separator


def _sidebar_width_for(total_width: int) -> int:
    """Return the sidebar width that keeps room for the full week grid."""
    available = total_width - _WEEK_VIEW_MIN_WIDTH
    return max(_SIDEBAR_MIN_WIDTH, min(_SIDEBAR_DEFAULT_WIDTH, available))


def _format_minutes(value: Any) -> str:
    try:
        minutes = max(0, round(float(value or 0)))
    except (TypeError, ValueError):
        minutes = 0
    if minutes < 60:
        return f"{minutes}m"
    hours, remainder = divmod(minutes, 60)
    return f"{hours}h{remainder}m" if remainder else f"{hours}h"


def _format_seconds(value: Any) -> str:
    try:
        seconds = max(0, round(float(value or 0)))
    except (TypeError, ValueError):
        seconds = 0
    if seconds < 60:
        return f"{seconds}s"
    minutes, remainder = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m{remainder}s" if remainder else f"{minutes}m"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h{minutes}m" if minutes else f"{hours}h"


def _format_when(value: str) -> str:
    if not value:
        return ""
    try:
        from .model import local_dt
        moment = local_dt(value)
    except Exception:
        return ""
    if moment is None:
        return ""
    return f"{moment:%Y-%m-%d %H:%M}"


class PerPage(Gtk.Box):
    def __init__(self, page_context: Any = None) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class("per-root")
        self._context = page_context
        self.host = getattr(page_context, "host", None)
        self.store = Store()
        self.model = Model()
        self.view = "week"
        self.anchor = today_str()
        self.selected_id: str | None = None
        self.avail_mode = False
        self.done_open = False
        self.open_groups: set[str] = set()
        self.drag_id: str | None = None
        self._message_timeout = 0
        self._dialogs: list[Gtk.Window] = []
        self._reading_client = ReadplanClient()
        self._reading: dict[str, Any] | None = None
        self._reading_busy = False
        self._reading_error = ""
        self._reading_flash = ""
        self._reading_draft = ""
        self._reading_draft_id: str | None = None
        self._reading_question_id: str | None = None
        self._diary_day: str | None = None
        self._diary_loading = False
        self._diary_timer = 0
        self._diary_status: Gtk.Label | None = None
        self._diary_buffer: Gtk.TextBuffer | None = None
        _ensure_css()
        self._build_ui()
        self._load()
        self.connect("unmap", self._on_unmap)
        self._install_shortcuts()

    def _on_unmap(self, *_args: object) -> None:
        """Flush the diary when the page leaves the window or closes."""
        self._flush_diary()

    def _install_shortcuts(self) -> None:
        controller = Gtk.EventControllerKey()
        controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        controller.connect("key-pressed", self._on_page_key)
        self.add_controller(controller)

    def _on_page_key(
        self,
        _controller: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        state: Gdk.ModifierType,
    ) -> bool:
        if keyval == Gdk.KEY_Escape:
            if self.selected_id is not None:
                self._clear_selection()
                return True
            return False
        focused = None
        root = self.get_root()
        if isinstance(root, Gtk.Window):
            focused = root.get_focus()
        typing = isinstance(focused, (Gtk.Entry, Gtk.TextView))
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        shift = bool(state & Gdk.ModifierType.SHIFT_MASK)
        if ctrl and not shift and keyval in (Gdk.KEY_z, Gdk.KEY_Z) and not typing:
            self._undo()
            return True
        return False

    # -- construction ----------------------------------------------------

    def _build_ui(self) -> None:
        _clear(self)
        self._header = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        self._header.add_css_class("per-header")
        self.append(self._header)
        self._build_header()

        self._paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        self._paned.set_vexpand(True)
        self._paned.set_hexpand(True)
        self.append(self._paned)

        self._view_scroll = Gtk.ScrolledWindow()
        self._view_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self._view_scroll.set_vexpand(True)
        self._view_root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self._view_root.add_css_class("per-view")
        self._view_scroll.set_child(self._view_root)
        self._paned.set_start_child(self._view_scroll)

        self._sidebar_scroll = Gtk.ScrolledWindow()
        self._sidebar_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._sidebar_scroll.set_size_request(_SIDEBAR_MIN_WIDTH, -1)
        self._sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self._sidebar.add_css_class("per-sidebar")
        self._sidebar_scroll.set_child(self._sidebar)
        self._paned.set_end_child(self._sidebar_scroll)
        self._paned.set_resize_start_child(True)
        self._paned.set_shrink_start_child(False)
        self._paned.set_shrink_end_child(False)
        self._paned.connect("notify::max-position", self._on_paned_bounds)
        self._paned.connect("notify::min-position", self._on_paned_bounds)
        self._make_drop_target(
            self._sidebar,
            lambda: ("week", iso_week(self.anchor), ""),
        )

        self._actionbar_scroll = Gtk.ScrolledWindow()
        self._actionbar_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        self._actionbar_scroll.set_propagate_natural_height(True)
        self._actionbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._actionbar.add_css_class("per-actionbar")
        self._actionbar_scroll.set_child(self._actionbar)
        self.append(self._actionbar_scroll)

        self._nonebar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._nonebar.add_css_class("per-nonebar")
        self._none_items = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        self._none_items.set_hexpand(True)
        self._nonebar.append(_label("无期限", css="per-hint"))
        self._nonebar.append(self._none_items)
        self.append(self._nonebar)
        self._make_drop_target(self._nonebar, lambda: ("none", "", ""))

        self._footer = _label("", css="per-footer")
        self._footer.set_hexpand(True)
        self.append(self._footer)

    def _on_paned_bounds(self, *_args: object) -> None:
        self._apply_paned_split()

    def _apply_paned_split(self) -> None:
        width = self._paned.get_width()
        if width <= 0:
            return
        position = max(0, width - _sidebar_width_for(width))
        if self._paned.get_position() != position:
            self._paned.set_position(position)

    def _build_header(self) -> None:
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=3)
        self._header.append(top)
        tabs = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=1)
        self._tab_buttons: dict[str, Gtk.Button] = {}
        for key, label in _TABS:
            button = _button(label, lambda k=key: self._select_tab(k), css="per-tab")
            self._tab_buttons[key] = button
            tabs.append(button)
        top.append(tabs)
        top.append(_spacer())
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        self._add_button = _button("＋ 条目", self._open_add_dialog, css="per-button", tooltip="新增一个条目")
        self._avail_button = _button("课表", self._toggle_avail, css="per-button", tooltip="开关某天某段的可用块")
        self._undo_button = _button("撤销", self._undo, css="per-button", tooltip="撤销上一步（Ctrl+Z）")
        self._export_button = _button("导出", self._export_data, css="per-button", tooltip="导出 data.json")
        self._import_button = _button("导入", self._import_data, css="per-button", tooltip="导入 data.json")
        self._knowledge_button = _button("知识", self._open_knowledge, css="per-button", tooltip="打开本地知识服务")
        for widget in (
            self._add_button,
            self._avail_button,
            self._undo_button,
            self._export_button,
            self._import_button,
            self._knowledge_button,
        ):
            actions.append(widget)
        top.append(actions)

        nav = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        self._header.append(nav)
        self._nav_prev = _button("‹", lambda: self._shift(-1), css="per-button", tooltip="上一段")
        self._nav_next = _button("›", lambda: self._shift(1), css="per-button", tooltip="下一段")
        self._anchor_label = _label("", css="per-sec")
        self._anchor_label.set_hexpand(True)
        self._anchor_label.set_xalign(0.0)
        self._today_button = _button("今天", self._go_today, css="per-button")
        self._message_label = _label("", css="per-hint", ellipsize=True)
        nav.append(self._nav_prev)
        nav.append(self._anchor_label)
        nav.append(self._nav_next)
        nav.append(self._today_button)
        nav.append(_spacer())
        nav.append(self._message_label)

    def _load(self) -> bool:
        try:
            self.store.initialize()
            data = self.store.load()
            self.model = Model(data)
        except StorageError as exc:
            self._show_error(str(exc))
            return False
        except Exception as exc:
            self._show_error(f"无法载入 per：{exc}")
            return False
        self._render()
        return True

    def _show_error(self, message: str) -> None:
        _clear(self)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_halign(Gtk.Align.CENTER)
        box.set_valign(Gtk.Align.CENTER)
        box.set_vexpand(True)
        box.set_hexpand(True)
        title = _label("per 无法载入", css="per-sec")
        title.add_css_class("per-rp-title")
        detail = _label(message, wrap=True, selectable=True)
        detail.add_css_class("per-error")
        box.append(title)
        box.append(detail)

        def retry() -> None:
            _clear(self)
            self._build_ui()
            self._load()

        box.append(_button("重试", retry))
        self.append(box)

    # -- state and persistence ------------------------------------------

    def _commit(self, message: str = "") -> None:
        ok = self.store.save(self.model.data)
        if not ok:
            self._set_message("保存失败：" + self.store.last_error)
        elif message:
            self._set_message(message)
        self._render()

    def _set_message(self, text: str) -> None:
        if self._message_timeout:
            GLib.source_remove(self._message_timeout)
            self._message_timeout = 0
        self._message_label.set_text(text)
        if text:
            self._message_timeout = GLib.timeout_add(
                5000, self._clear_message
            )

    def _clear_message(self) -> bool:
        self._message_timeout = 0
        if self._message_label is not None:
            self._message_label.set_text("")
        return False

    def _selected(self) -> dict[str, Any] | None:
        return self.model.by_id(self.selected_id)

    def _select(self, item_id: str) -> None:
        if self.view == "reading":
            return
        if self.avail_mode:
            self.avail_mode = False
        self.selected_id = item_id if self.selected_id != item_id else None
        self._render()

    def _rendered_anchor(self) -> str:
        return self.anchor

    # -- render ----------------------------------------------------------

    def _render(self) -> None:
        if self.model is None:
            return
        self._render_tabs()
        self._render_nav()
        self._render_view()
        self._render_sidebar()
        self._render_nonebar()
        self._render_actionbar()
        self._render_footer()
        self._update_controls()

    def _render_tabs(self) -> None:
        for key, button in self._tab_buttons.items():
            if key == self.view:
                button.add_css_class("on")
            else:
                button.remove_css_class("on")
        self._avail_button.set_sensitive(self.view == "week" or not self.avail_mode)
        if self.avail_mode:
            self._avail_button.add_css_class("on")
        else:
            self._avail_button.remove_css_class("on")

    def _render_nav(self) -> None:
        view = self.view
        if view == "week":
            start = week_start_of(self.anchor)
            text = f"{start} ~ {add_days(start, 6)}  ·  {iso_week(start)}"
        elif view in ("day", "diary"):
            text = f"{self.anchor}  周{WD[dow_of(self.anchor)]}"
        elif view == "month":
            text = month_of(self.anchor)
        elif view == "year":
            text = year_of(self.anchor) + " 年"
        elif view == "progress":
            text = "进度目标"
        elif view == "reading":
            title = ((self._reading or {}).get("plan") or {}).get("title") or ""
            text = "阅读 · " + title if title else "阅读"
        elif view == "pending":
            text = "搁置"
        else:
            text = "无期限"
        self._anchor_label.set_text(text)
        no_nav = view in ("reading", "pending")
        self._nav_prev.set_sensitive(not no_nav)
        self._nav_next.set_sensitive(not no_nav)
        self._today_button.set_sensitive(not no_nav and view != "none")

    def _render_view(self) -> None:
        _clear(self._view_root)
        self._view_scroll.set_visible(True)
        if self.view == "reading":
            self._render_reading()
        elif self.view == "week":
            self._render_week()
        elif self.view == "day":
            self._render_day()
        elif self.view == "month":
            self._render_list(
                lambda item: item["kind"] == "month" and item["value"] == month_of(self.anchor)
                and item["state"] != "pending",
                "这个月没有条目",
            )
        elif self.view == "year":
            self._render_list(
                lambda item: item["kind"] == "year" and item["value"] == year_of(self.anchor)
                and item["state"] != "pending",
                "今年没有条目",
            )
        elif self.view == "diary":
            self._render_diary()
        elif self.view == "progress":
            self._render_progress()
        elif self.view == "pending":
            self._render_pending()
        else:
            self._render_list(
                lambda item: item["state"] == "open"
                and (item["kind"] == "none" or (item["kind"] == "prog" and item.get("ptype") == "none")),
                "无期限是空的",
            )

    def _render_sidebar(self) -> None:
        _clear(self._sidebar)
        visible = self.view != "reading"
        self._sidebar.set_visible(visible)
        if not visible:
            return
        # Soon
        self._soon_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        self._soon_box.append(_label("近期待排", css="per-sec"))
        soon_items = self.model.soon_items()
        self._soon_box.append(_label(f"{len(soon_items)} 条" if soon_items else "空", css="per-hint"))
        self._make_drop_target(self._soon_box, self._soon_drop_target)
        for item in soon_items:
            chip = self._chip(item)
            content = chip.get_child()
            if isinstance(content, Gtk.Box):
                days = days_waiting(item.get("created") or "")
                content.append(_label(f"等了 {days} 天" if days else "今天", css="per-badge"))
            self._soon_box.append(chip)
        soon_add = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self._soon_entry = Gtk.Entry()
        self._soon_entry.set_placeholder_text("近期要做，但还说不准哪天…")
        self._soon_entry.set_hexpand(True)
        self._soon_entry.connect("activate", lambda _entry: self._add_soon_quick())
        soon_add.append(self._soon_entry)
        soon_add.append(_button("＋", self._add_soon_quick, tooltip="加入近期待排"))
        self._soon_box.append(soon_add)
        if self.selected_id:
            self._soon_box.append(
                _label(
                    "已选中：拖到格子 = 定到那天；拖到「本周待排」= 这周做",
                    css="per-hint",
                    wrap=True,
                )
            )
        self._sidebar.append(self._soon_box)
        self._sidebar.append(_separator())

        # This week's pool.
        self._pool_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        self._pool_box.append(_label("本周待排", css="per-sec"))
        week = iso_week(self.anchor)
        progs, occs, weeks = self.model.pool_items(week)
        if not (progs or occs or weeks):
            self._pool_box.append(_label("空", css="per-hint"))
        for item in progs + occs + weeks:
            self._pool_box.append(self._chip(item))
        if self.selected_id:
            self._pool_box.append(
                _label("已选中：拖到格子，或点格子落下去", css="per-hint", wrap=True)
            )
        self._sidebar.append(self._pool_box)

    def _soon_drop_target(self) -> tuple[str, str, str] | None:
        item = self.model.by_id(self.drag_id)
        if item is None or item["kind"] in ("prog", "occ"):
            return None
        return ("soon", "", "")

    def _render_nonebar(self) -> None:
        _clear(self._none_items)
        items = self.model.none_items()
        if not items:
            self._none_items.append(
                _label("空 —— 把条目拖到这里就放进无期限", css="per-hint")
            )
            return
        for item in items:
            self._none_items.append(self._chip(item))

    def _render_actionbar(self) -> None:
        _clear(self._actionbar)
        item = self._selected()
        if item is None:
            self._actionbar.append(
                _label("点任意条目选中它，动作在这里；Esc 取消选择。", css="per-hint")
            )
            return
        self._actionbar.append(_label(item.get("action") or "", css="per-sec", ellipsize=True))
        coordinate = self.model.coord_of(item)
        if item.get("state") == "pending":
            coordinate = "搁置 · " + coordinate
        if coordinate:
            self._actionbar.append(_label(coordinate, css="per-hint"))

        def add(label: str, callback: Callable[[], None], css: str = "per-button", tooltip: str = "") -> None:
            self._actionbar.append(_button(label, callback, css=css, tooltip=tooltip))

        if item.get("state") == "open":
            if item["kind"] == "prog":
                add("记一次", lambda: self._increment_prog(1), tooltip="累计 +1")
                add("记多次…", self._increment_prog_prompt, tooltip="输入正整数")
                add("改计法…", lambda: self._open_adjust_dialog(item["id"]), tooltip="改单位或调累计")
            elif item["kind"] == "occ":
                add("✓ 完成", lambda: self._complete_occ(item["id"], 1))
                add("加数量…", self._complete_occ_prompt, tooltip="输入正整数")
            else:
                add("✓ 完成", lambda: self._done_item(item["id"]))
            if item["kind"] in ("block", "day", "week", "month", "year"):
                unit = {
                    "block": ("前一天", "后一天"),
                    "day": ("前一天", "后一天"),
                    "week": ("前一周", "后一周"),
                    "month": ("前一月", "后一月"),
                    "year": ("前一年", "后一年"),
                }[item["kind"]]
                add("← " + unit[0], lambda: self._shift_item(item["id"], -1))
                add("→ " + unit[1], lambda: self._shift_item(item["id"], 1))
            if item["kind"] == "soon":
                add(
                    "放进待排",
                    lambda: self._move_soon_to_week(item["id"]),
                    tooltip="放进当前这一周的待排，回头再定哪天",
                )
            if item["kind"] != "occ":
                add("✎ 改", lambda: self._open_edit_dialog(item["id"]), tooltip="改时间/内容")
            add("⏸ 暂缓", lambda: self._pend_item(item["id"]), tooltip="收进搁置，之后可恢复")
            add("✕ 放弃", lambda: self._drop_item(item["id"]), css="per-button danger")
        else:
            add("↺ 恢复", lambda: self._resume_item(item["id"]))
        if self.model.is_reading_ref(item):
            add("打开阅读", self._open_reading, tooltip="跳到阅读页")
        add("取消选择", self._clear_selection, tooltip="Esc")

    def _render_footer(self) -> None:
        open_count, counts = self.model.counts_for_footer()
        label = [f"未完成 {open_count} 条", " ｜ ".join(f"{name} {count}" for name, count in counts)]
        label.append("存储：文件 data.json")
        if self.store.last_error:
            label.append("⚠ " + self.store.last_error)
        self._footer.set_text(" ｜ ".join(label))

    def _update_controls(self) -> None:
        top = self.model.undo_stack[-1] if self.model.undo_stack else None
        self._undo_button.set_sensitive(top is not None)
        self._undo_button.set_tooltip_text(f"撤销：{top['label']}（Ctrl+Z）" if top else "没有可撤销的操作")
        self._avail_button.set_sensitive(self.view == "week" or not self.avail_mode)
        self._actionbar_scroll.set_visible(self.view != "reading")

    # -- navigation and toolbar actions ----------------------------------

    def _select_tab(self, key: str) -> None:
        if key == "reading":
            self._open_reading()
            return
        self._flush_diary()
        self.view = key
        self.selected_id = None
        if key == "diary":
            self._diary_day = None
        self._render()

    def _shift(self, direction: int) -> None:
        if self.view == "reading":
            return
        self._flush_diary()
        if self.view == "week":
            self.anchor = add_days(self.anchor, 7 * direction)
        elif self.view in ("day", "diary"):
            self.anchor = add_days(self.anchor, direction)
        elif self.view == "month":
            self.anchor = shift_month(self.anchor, direction) + "-01"
        elif self.view == "year":
            self.anchor = f"{int(year_of(self.anchor)) + direction:04d}-01-01"
        self._render()

    def _go_today(self) -> None:
        self._flush_diary()
        self.anchor = today_str()
        self._render()

    def _toggle_avail(self) -> None:
        self.avail_mode = not self.avail_mode
        self.selected_id = None
        if self.avail_mode and self.view != "week":
            self.view = "week"
        self._render()

    def _undo(self) -> None:
        label = self.model.undo()
        if label is None:
            self._set_message("没有可撤销的操作")
            return
        self.selected_id = None
        self._commit(f"撤销：{label}")

    def _open_knowledge(self) -> None:
        try:
            Gio.AppInfo.launch_default_for_uri("http://127.0.0.1:8765", None)
        except Exception as exc:
            self._set_message(f"无法打开知识服务：{exc}")

    def _clear_selection(self) -> None:
        self.selected_id = None
        self._render()

    # -- chips and drag/drop --------------------------------------------

    def _chip(self, item: dict[str, Any], *, wrap: bool = False) -> Gtk.Button:
        button = Gtk.Button()
        button.add_css_class("per-chip")
        button.add_css_class("per-flat")
        button.set_has_frame(False)
        if item.get("state") and item["state"] != "open":
            button.add_css_class(item["state"])
        if item["kind"] in ("prog", "occ"):
            button.add_css_class(item["kind"])
        if self.model.is_reading_ref(item):
            button.add_css_class("read")
        if item.get("id") == self.selected_id:
            button.add_css_class("sel")
        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        action = _label(
            item.get("action") or "",
            wrap=wrap,
            ellipsize=not wrap,
        )
        if wrap:
            action.set_hexpand(True)
        content.append(action)
        content.set_hexpand(True)
        button.set_child(content)
        if self.model.is_reading_ref(item):
            content.append(_label("读", css="per-badge"))
        badge = ""
        if item["kind"] == "prog":
            total = self.model.prog_total(item["id"])
            badge = f"{total}/{item['target']}" if item.get("target") else f"累计 {total}"
        elif item["kind"] == "occ":
            badge = "+" + str(item.get("inc") if item.get("state") == "done" else 1)
        if badge:
            content.append(_label(badge, css="per-badge"))
        tip = item.get("action") or ""
        if item.get("kind") == "occ" and item.get("week") and not item.get("date"):
            tip += "\n本周 +1，还没落到某天；拖到格子就定到那天"
        if self.model.is_reading_ref(item):
            tip += "\n来自阅读计划；双击打开阅读页"
        button.set_tooltip_text(tip)
        button.connect("clicked", lambda _button: self._select(item["id"]))
        if self.model.is_reading_ref(item):
            click = Gtk.GestureClick()
            click.set_button(Gdk.BUTTON_PRIMARY)
            click.connect(
                "pressed",
                lambda _gesture, presses, _x, _y: self._open_reading() if presses == 2 else None,
            )
            button.add_controller(click)
        if item.get("state") == "open":
            self._make_draggable(button, item["id"])
        return button

    def _make_draggable(self, widget: Gtk.Widget, item_id: str) -> None:
        source = Gtk.DragSource.new()
        source.set_actions(Gdk.DragAction.MOVE)
        source.connect("prepare", self._drag_prepare, item_id)
        source.connect("drag-begin", self._drag_begin, widget)
        source.connect("drag-end", self._drag_end, widget)
        widget.add_controller(source)

    def _drag_prepare(self, _source: Gtk.DragSource, _x: float, _y: float, item_id: str) -> Gdk.ContentProvider:
        self.drag_id = item_id
        return Gdk.ContentProvider.new_for_bytes(
            "text/plain;charset=utf-8", GLib.Bytes.new(item_id.encode("utf-8"))
        )

    def _drag_begin(self, _source: Gtk.DragSource, _drag: Gdk.Drag, widget: Gtk.Widget) -> None:
        widget.add_css_class("dragging")

    def _drag_end(self, _source: Gtk.DragSource, _drag: Gdk.Drag, widget: Gtk.Widget) -> None:
        widget.remove_css_class("dragging")
        self.drag_id = None

    def _make_drop_target(
        self, widget: Gtk.Widget, resolver: Callable[[], tuple[str, str, str] | None]
    ) -> None:
        target = Gtk.DropTarget.new(str, Gdk.DragAction.MOVE)

        def accept(_target: Gtk.DropTarget, _drop: Gdk.Drop) -> bool:
            return self.drag_id is not None and resolver() is not None

        def drop(
            _target: Gtk.DropTarget, value: str, _x: float, _y: float
        ) -> bool:
            return self._handle_drop(value, resolver)

        target.connect("accept", accept)
        target.connect("drop", drop)
        widget.add_controller(target)

    def _handle_drop(
        self, value: str, resolver: Callable[[], tuple[str, str, str] | None]
    ) -> bool:
        item_id = self.drag_id or str(value or "")
        if not item_id:
            return False
        spec = resolver()
        self.drag_id = None
        if spec is None:
            return False
        kind, target, part = spec
        changed = self.model.drop_on(item_id, kind, target, part)
        self.selected_id = None
        if changed:
            self._commit()
        else:
            self._render()
        return True

    def _assign_to_cell(self, day: str, part: str) -> None:
        item = self._selected()
        if item is None or part == "__day" or item["kind"] not in ("week", "prog"):
            return
        self.model.assign_to(item["id"], day, part)
        self.selected_id = None
        self._commit()

    def _move_soon_to_week(self, item_id: str) -> None:
        self.model.drop_on(item_id, "week", iso_week(self.anchor), "")
        self.selected_id = None
        self._commit()

    # -- item actions ----------------------------------------------------

    def _done_item(self, item_id: str) -> None:
        self.model.done_item(item_id)
        self.selected_id = None
        self._commit()

    def _drop_item_confirm(self, item_id: str) -> None:
        self.model.drop_item(item_id)
        self.selected_id = None
        self._commit()

    def _drop_item(self, item_id: str) -> None:
        self._drop_item_confirm(item_id)

    def _pend_item(self, item_id: str) -> None:
        self.model.pend_item(item_id)
        self.selected_id = None
        self._commit()

    def _resume_item(self, item_id: str) -> None:
        self.model.resume_item(item_id)
        self.selected_id = None
        self._commit()

    def _shift_item(self, item_id: str, direction: int) -> None:
        self.model.shift_item(item_id, direction)
        self._commit()

    def _increment_prog(self, amount: int) -> None:
        item = self._selected()
        if item is None:
            return
        self.model.manual_increment(item["id"], amount)
        self.selected_id = None
        self._commit()

    def _increment_prog_prompt(self) -> None:
        item = self._selected()
        if item is None:
            return

        def apply(text: str) -> None:
            try:
                amount = int(text)
            except ValueError:
                self._set_message("请输入正整数")
                return
            if amount <= 0:
                self._set_message("请输入正整数")
                return
            self.model.manual_increment(item["id"], amount)
            self.selected_id = None
            self._commit()

        self._prompt("加多少？", "这次累计增加多少", "1", apply)

    def _complete_occ(self, item_id: str, inc: int) -> None:
        if self.model.complete_occ(item_id, inc):
            self.selected_id = None
            self._commit()

    def _complete_occ_prompt(self) -> None:
        item = self._selected()
        if item is None:
            return

        def apply(text: str) -> None:
            try:
                amount = int(text)
            except ValueError:
                self._set_message("请输入正整数")
                return
            if amount <= 0:
                self._set_message("请输入正整数")
                return
            self._complete_occ(item["id"], amount)

        self._prompt("这次加多少？", "实例完成的增量", "1", apply)

    def _add_soon_quick(self) -> None:
        action = self._soon_entry.get_text().strip() if hasattr(self, "_soon_entry") else ""
        if not action:
            return
        try:
            self.model.add_item({"action": action, "kind": "soon"})
        except ValueError as exc:
            self._set_message(str(exc))
            return
        self._soon_entry.set_text("")
        self._commit()

    def _open_reading(self) -> None:
        self._flush_diary()
        self.view = "reading"
        self.selected_id = None
        self._reading_error = ""
        self._render()
        self._load_reading(False)

    # -- week / day / list views ----------------------------------------

    def _section_head(self, title: str, meta: str = "") -> Gtk.Box:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
        row.append(_label(title, css="per-sec"))
        if meta:
            row.append(_label(meta, css="per-hint"))
        return row

    def _week_row_label(self, text: str) -> Gtk.Label:
        return _label(text, css="per-row-label")

    def _week_grid(self) -> tuple[Gtk.Grid, Gtk.SizeGroup]:
        grid = Gtk.Grid()
        grid.add_css_class("per-grid")
        grid.set_hexpand(True)
        grid.set_column_spacing(1)
        grid.set_row_spacing(1)
        group = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        return grid, group

    def _attach_week_header(
        self,
        grid: Gtk.Grid,
        group: Gtk.SizeGroup,
        labels: Gtk.SizeGroup,
        row: int,
        start: str,
    ) -> None:
        label = self._week_row_label("")
        labels.add_widget(label)
        grid.attach(label, 0, row, 1, 1)
        for index in range(7):
            day = add_days(start, index)
            cell = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            cell.add_css_class("per-grid-header")
            cell.set_hexpand(True)
            term = _label(
                f"周{WD[index]}" + (" · 今天" if day == today_str() else ""),
                css="per-hint",
            )
            date = _label(day[5:], css="per-sec")
            cell.append(term)
            cell.append(date)
            group.add_widget(cell)
            grid.attach(cell, index + 1, row, 1, 1)

    def _attach_week_row(
        self,
        grid: Gtk.Grid,
        group: Gtk.SizeGroup,
        labels: Gtk.SizeGroup,
        row: int,
        label: str,
        cells: list[Gtk.Widget],
    ) -> None:
        row_label = self._week_row_label(label)
        labels.add_widget(row_label)
        grid.attach(row_label, 0, row, 1, 1)
        for index, cell in enumerate(cells, start=1):
            group.add_widget(cell)
            grid.attach(cell, index, row, 1, 1)

    def _week_cell(
        self,
        day: str,
        part: str,
        *,
        done: bool = False,
        entries: list[dict[str, Any]] | None = None,
    ) -> Gtk.Box:
        cell = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        cell.add_css_class("per-grid-cell")
        cell.set_hexpand(True)
        is_part = part in _PART_ORDER
        blocked = is_part and not self.model.has_block(day, part)
        if blocked:
            cell.add_css_class("blocked")
        if self.avail_mode and is_part:
            cell.add_css_class("editable")
        if not done and self.avail_mode and is_part:
            cell.set_tooltip_text("点击切换这段是否有可用时间")
            cell.append(_label("无块" if blocked else "可用", css="per-hint"))
            gesture = Gtk.GestureClick()
            gesture.connect(
                "released",
                lambda _gesture, _n, _x, _y, d=day, p=part: self._toggle_available(d, p),
            )
            cell.add_controller(gesture)
            return cell
        if not done:
            spec = ("day", day, "") if part == "__day" else ("block", day, part)
            self._make_drop_target(cell, lambda s=spec: s)
            selected = self._selected()
            if (
                not self.avail_mode
                and selected is not None
                and is_part
                and selected["kind"] in ("week", "prog")
            ):
                cell.append(
                    _button(
                        "＋ 选中项",
                        lambda d=day, p=part: self._assign_to_cell(d, p),
                        css="per-button",
                        tooltip="把选中的本周条目或进度目标落到这里",
                    )
                )

        if done:
            for entry in entries or []:
                if entry.get("type") == "group":
                    cell.append(self._agg_chip(entry["group"], wrap=True))
                else:
                    cell.append(self._chip(entry["item"], wrap=True))
            return cell

        if part == "__day":
            items = self.model.items_day(day) + self.model.occs_at(day, "")
        else:
            items = self.model.items_at(day, part) + self.model.occs_at(day, part)
        if not items and not self.avail_mode:
            cell.append(_label("—" if blocked else "空", css="per-hint"))
        for item in items:
            cell.append(self._chip(item, wrap=True))
        return cell

    def _toggle_available(self, day: str, part: str) -> None:
        self.model.toggle_block(day, part)
        self.selected_id = None
        self._commit()

    def _agg_chip(self, group: dict[str, Any], *, wrap: bool = False) -> Gtk.Widget:
        wrapper = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        button = Gtk.Button()
        button.add_css_class("per-chip")
        button.add_css_class("per-flat")
        button.set_has_frame(False)
        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        action = _label(
            group.get("action") or "目标",
            wrap=wrap,
            ellipsize=not wrap,
        )
        if wrap:
            action.set_hexpand(True)
        content.append(action)
        content.set_hexpand(True)
        button.set_child(content)
        content.append(_label("+" + str(group.get("total") or 0), css="per-badge"))
        key = str(group.get("key") or "")
        button.set_tooltip_text("同一目标这一段完成了多次；点开看明细")
        button.connect("clicked", lambda _button, k=key: self._toggle_group(k))
        wrapper.append(button)
        if key in self.open_groups:
            detail = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            for part_entry in group.get("parts") or []:
                item = part_entry.get("item") or {}
                detail.append(
                    _button(
                        f"{part_entry.get('hhmm') or ''} +{item.get('inc') or 0}",
                        lambda i=item.get("id"): self._select(i),
                        css="per-button",
                        tooltip="选中这次完成记录，可在动作栏恢复",
                    )
                )
            wrapper.append(detail)
        return wrapper

    def _toggle_group(self, key: str) -> None:
        if key in self.open_groups:
            self.open_groups.remove(key)
        else:
            self.open_groups.add(key)
        self._render()

    def _render_week(self) -> None:
        start = week_start_of(self.anchor)
        self._view_root.append(
            self._section_head("未完成", f"本周 {self.model.open_week_count(start)} 条")
        )
        label_group = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        grid, group = self._week_grid()
        self._attach_week_header(grid, group, label_group, 0, start)
        rows = (("__day", "不定段"), ("am", "上午"), ("pm", "下午"), ("ev", "晚上"))
        for row, (part, label) in enumerate(rows, start=1):
            cells = [self._week_cell(add_days(start, index), part) for index in range(7)]
            self._attach_week_row(grid, group, label_group, row, label, cells)
        self._view_root.append(grid)
        if self.avail_mode:
            self._view_root.append(
                _label(
                    "课表模式：点击格子切换那天那段有没有可用时间；再点一次「课表」退出。",
                    css="per-hint",
                    wrap=True,
                )
            )
        else:
            self._view_root.append(
                _label(
                    "拖到任意格子就改归属；点条目选中后，动作用下方那一条。",
                    css="per-hint",
                    wrap=True,
                )
            )
        data = self.model.done_week_data(start)
        toggle = Gtk.Button()
        toggle.add_css_class("per-flat")
        toggle.set_has_frame(False)
        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        content.append(_label("▸ " if not self.done_open else "▾ ", css="per-hint"))
        content.append(_label("已完成", css="per-sec"))
        content.append(_label(f"本周 {data['count']} 次", css="per-hint"))
        toggle.set_child(content)
        toggle.set_halign(Gtk.Align.START)
        toggle.set_tooltip_text("收起已完成为" if self.done_open else "展开已完成（默认折叠）")
        toggle.connect("clicked", lambda _button: self._toggle_done())
        self._view_root.append(toggle)
        if self.done_open:
            self._view_root.append(
                _label(
                    "按完成时刻归上午 / 下午 / 晚上；同一目标同一段只显示一个计数。点计数看明细，点明细选中后可恢复。",
                    css="per-hint",
                    wrap=True,
                )
            )
            done_grid, done_group = self._week_grid()
            self._attach_week_header(done_grid, done_group, label_group, 0, start)
            for row, (part, label) in enumerate(
                (("am", "上午"), ("pm", "下午"), ("ev", "晚上")), start=1
            ):
                cells = []
                for index in range(7):
                    day = add_days(start, index)
                    entries = (data["cells"].get(day) or {}).get(part) or []
                    cells.append(self._week_cell(day, part, done=True, entries=entries))
                self._attach_week_row(done_grid, done_group, label_group, row, label, cells)
            self._view_root.append(done_grid)

    def _toggle_done(self) -> None:
        self.done_open = not self.done_open
        self._render()

    def _render_day(self) -> None:
        rows = (("am", "上午"), ("pm", "下午"), ("ev", "晚上"), ("__day", "不定段"))
        for part, label in rows:
            blocked = part in _PART_ORDER and not self.model.has_block(self.anchor, part)
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            row.add_css_class("per-card")
            row.append(_label(label + (" · 无块" if blocked else ""), css="per-hint"))
            content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            content.set_hexpand(True)
            spec = ("day", self.anchor, "") if part == "__day" else ("block", self.anchor, part)
            self._make_drop_target(row, lambda s=spec: s)
            if part == "__day":
                items = self.model.items_day(self.anchor) + self.model.occs_at(self.anchor, "")
            else:
                items = self.model.items_at(self.anchor, part) + self.model.occs_at(self.anchor, part)
            if not items:
                content.append(_label("—" if blocked else "空", css="per-hint"))
            for item in items:
                content.append(self._chip(item))
            row.append(content)
            self._view_root.append(row)

    def _render_list(
        self, predicate: Callable[[dict[str, Any]], bool], empty_text: str
    ) -> None:
        items = [item for item in self.model.items if predicate(item)]
        items.sort(
            key=lambda item: (
                str(item.get("value") or ""),
                str(item.get("created") or ""),
            )
        )
        if not items:
            self._view_root.append(_label(empty_text, css="per-hint", wrap=True))
            return
        for item in items:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            row.add_css_class("per-card")
            meta = item.get("value") or KIND_LABEL.get(item.get("kind") or "", "")
            row.append(_label(str(meta), css="per-hint"))
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            box.set_hexpand(True)
            box.append(self._chip(item))
            parent = self.model.by_id(item.get("parent"))
            if parent is not None:
                box.append(_label("↳ " + str(parent.get("action") or ""), css="per-hint"))
            row.append(box)
            self._view_root.append(row)

    def _render_progress(self) -> None:
        progs = [
            item
            for item in self.model.items
            if item["kind"] == "prog" and item["state"] == "open"
        ]
        pending_count = sum(
            1 for item in self.model.items
            if item["kind"] == "prog" and item["state"] == "pending"
        )
        if pending_count:
            self._view_root.append(
                _label(
                    f"另有 {pending_count} 个进度目标已暂缓，去「搁置」里恢复。",
                    css="per-hint",
                    wrap=True,
                )
            )
        if not progs:
            self._view_root.append(
                _label(
                    "还没有进度目标。点「+ 条目」，粒度选「进度目标」。",
                    css="per-hint",
                    wrap=True,
                )
            )
            return
        for prog in progs:
            total = self.model.prog_total(prog["id"])
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
            card.add_css_class("per-card")
            head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            head.append(_label(prog.get("action") or "", css="per-sec"))
            target = prog.get("target")
            unit = str(prog.get("unit") or "")
            if target:
                progress_text = f"{total} / {target}" + (f" {unit}" if unit else "")
            else:
                progress_text = f"累计 {total}" + (f" {unit}" if unit else "")
            meta = _label(progress_text, css="per-hint")
            meta.set_hexpand(True)
            meta.set_xalign(1.0)
            head.append(meta)
            card.append(head)
            if target:
                bar = Gtk.ProgressBar()
                bar.set_fraction(min(1.0, max(0.0, total / target)))
                bar.set_show_text(False)
                card.append(bar)
            bits = []
            quota = prog.get("quota") or 0
            if quota:
                bits.append(f"本周 {self.model.prog_week_count(prog['id'])}/{quota} 次")
            wait_week = iso_week(today_str())
            waiting = self.model.open_week_occ_count(prog["id"], wait_week)
            if waiting:
                bits.append(f"本周待做 {waiting} 次")
            if prog.get("ptype") == "week" and prog.get("value"):
                bits.append(f"排期 {prog.get('value')}")
            else:
                bits.append("排期 无期限（可在「改」里设）")
            card.append(_label(" · ".join(bits), css="per-hint", wrap=True))
            buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
            buttons.append(
                _button(
                    "记一次",
                    lambda i=prog["id"]: self._increment_prog(i),
                    tooltip="默认 +1",
                )
            )
            buttons.append(
                _button(
                    "改计法",
                    lambda i=prog["id"]: self._open_adjust_dialog(i),
                    tooltip="改单位或累计",
                )
            )
            buttons.append(
                _button(
                    "改",
                    lambda i=prog["id"]: self._open_edit_dialog(i),
                    tooltip="改目标/单位/每周次",
                )
            )
            buttons.append(
                _button(
                    "⏸ 暂缓",
                    lambda i=prog["id"]: self._pend_item(i),
                    tooltip="从进度页和底部「无期限」栏收起，之后在「搁置」里恢复",
                )
            )
            card.append(buttons)
            last_adj = self.model.latest_adjustment(prog["id"])
            if last_adj and (
                last_adj.get("note")
                or (last_adj.get("unitFrom") or "") != (last_adj.get("unitTo") or "")
            ):
                card.append(
                    _label(
                        "计法变更 "
                        + str(last_adj.get("date") or "")
                        + "：「"
                        + str(last_adj.get("unitFrom") or "空")
                        + "」→「"
                        + str(last_adj.get("unitTo") or "空")
                        + "」"
                        + (("，" + str(last_adj.get("note"))) if last_adj.get("note") else ""),
                        css="per-hint",
                        wrap=True,
                    )
                )
            if target and total >= target:
                card.append(_label("已达成，可以归档（✕ 放弃）", css="per-hint"))
            self._view_root.append(card)

    def _render_pending(self) -> None:
        items = self.model.pending_items()
        items.sort(key=lambda item: str(item.get("created") or ""))
        self._view_root.append(
            self._section_head("搁置", f"{len(items)} 条" if items else "")
        )
        self._view_root.append(
            _label(
                "暂缓的条目不会出现在周/日表、待排、「本周待排」和底部「无期限」栏；坐标都保留着，点「恢复」就回到原来的位置。",
                css="per-hint",
                wrap=True,
            )
        )
        if not items:
            self._view_root.append(
                _label(
                    "搁置区是空的。选中任意条目，在下方动作栏点「⏸ 暂缓」就会收进来。",
                    css="per-hint",
                    wrap=True,
                )
            )
            return
        for item in items:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            row.add_css_class("per-card")
            row.append(_label(self.model.coord_of(item), css="per-hint"))
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            box.set_hexpand(True)
            box.append(self._chip(item))
            row.append(box)
            row.append(
                _button(
                    "恢复",
                    lambda i=item["id"]: self._resume_item(i),
                    tooltip="放回原来位置",
                )
            )
            self._view_root.append(row)

    # -- dialogs ---------------------------------------------------------

    def _make_dialog(self, title: str, width: int = 480) -> tuple[Gtk.Window, Gtk.Box]:
        window = Gtk.Window()
        window.set_title(title)
        window.set_modal(True)
        window.set_default_size(width, -1)
        root = self.get_root()
        if isinstance(root, Gtk.Window):
            window.set_transient_for(root)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(14)
        box.set_margin_end(14)
        window.set_child(box)

        def forget(_window: Gtk.Window) -> bool:
            if window in self._dialogs:
                self._dialogs.remove(window)
            return False

        window.connect("close-request", forget)
        escape = Gtk.EventControllerKey()
        escape.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)

        def close_on_escape(
            _controller: Gtk.EventControllerKey,
            keyval: int,
            _keycode: int,
            _state: Gdk.ModifierType,
        ) -> bool:
            if keyval == Gdk.KEY_Escape:
                self._close_dialog(window)
                return True
            return False

        escape.connect("key-pressed", close_on_escape)
        window.add_controller(escape)
        self._dialogs.append(window)
        return window, box

    def _close_dialog(self, window: Gtk.Window) -> None:
        if window in self._dialogs:
            self._dialogs.remove(window)
        window.close()

    def _form_row(self, title: str, field: Gtk.Widget) -> Gtk.Box:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        label = _label(title, css="per-hint")
        label.set_size_request(96, -1)
        field.set_hexpand(True)
        row.append(label)
        row.append(field)
        return row

    def _parent_combo(self, exclude_id: str | None, current: str = "") -> Gtk.ComboBoxText:
        combo = Gtk.ComboBoxText()
        combo.append("__none__", "（无父条目）")
        for item in self.model.items:
            if item["state"] != "open" or item["kind"] == "occ" or item["id"] == exclude_id:
                continue
            label = f"[{KIND_LABEL.get(item['kind'], '')}] {str(item.get('action') or '')[:24]}"
            combo.append(item["id"], label)
        combo.set_active_id(current if current else "__none__")
        return combo

    def _open_add_dialog(self) -> None:
        self._open_item_dialog(None)

    def _open_edit_dialog(self, item_id: str) -> None:
        self._open_item_dialog(item_id)

    def _open_item_dialog(self, item_id: str | None) -> None:
        item = self.model.by_id(item_id) if item_id else None
        if item_id and (item is None or item["kind"] == "occ"):
            return
        window, box = self._make_dialog("改条目" if item else "新增条目")
        box.append(_label("条目内容", css="per-sec"))

        initial_kind = item["kind"] if item else "block"
        action_entry = Gtk.Entry()
        action_entry.set_text(str(item.get("action") or "") if item else "")
        action_entry.set_placeholder_text("要做的事")
        kind_combo = Gtk.ComboBoxText()
        for kind in _KIND_ORDER:
            if kind == "occ":
                continue
            kind_combo.append(kind, KIND_LABEL.get(kind, kind))
        kind_combo.set_active_id(initial_kind)

        hints = {
            "week": iso_week(self.anchor),
            "month": month_of(self.anchor),
            "year": year_of(self.anchor),
        }
        date_entry = Gtk.Entry()
        if item and item["kind"] in ("block", "day"):
            date_entry.set_text(str(item.get("value") or ""))
        else:
            date_entry.set_text(self.anchor)
        date_entry.set_placeholder_text("YYYY-MM-DD")
        part_combo = Gtk.ComboBoxText()
        for part in _PART_ORDER:
            part_combo.append(part, PART_LABEL[part])
        part_combo.set_active_id(
            str(item.get("part") or "am") if item and item.get("part") in PART_LABEL else "am"
        )
        value_entry = Gtk.Entry()
        value_entry.set_placeholder_text("2026-W43 / 2026-11 / 2026")
        if item and item["kind"] in ("week", "month", "year"):
            value_entry.set_text(str(item.get("value") or ""))
        target_entry = Gtk.Entry()
        target_entry.set_placeholder_text("目标数（空=无穷）")
        if item and item.get("target"):
            target_entry.set_text(str(item.get("target")))
        unit_entry = Gtk.Entry()
        unit_entry.set_placeholder_text("单位")
        unit_entry.set_text(str(item.get("unit") or "") if item else "")
        quota_entry = Gtk.Entry()
        quota_entry.set_placeholder_text("每周次数（0=不设）")
        if item and item.get("quota"):
            quota_entry.set_text(str(item.get("quota")))
        sched_entry = Gtk.Entry()
        sched_entry.set_placeholder_text("排期 2026-W43（空=无期限）")
        if item and item["kind"] == "prog" and item.get("ptype") == "week":
            sched_entry.set_text(str(item.get("value") or ""))
        parent_combo = self._parent_combo(
            item.get("id") if item else None, str(item.get("parent") or "") if item else ""
        )

        box.append(self._form_row("动作", action_entry))
        box.append(self._form_row("粒度", kind_combo))
        date_row = self._form_row("日期", date_entry)
        part_row = self._form_row("时段", part_combo)
        value_row = self._form_row("时间", value_entry)
        box.append(date_row)
        box.append(part_row)
        box.append(value_row)
        prog_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        prog_box.append(self._form_row("目标", target_entry))
        prog_box.append(self._form_row("单位", unit_entry))
        prog_box.append(self._form_row("每周次数", quota_entry))
        prog_box.append(self._form_row("排期", sched_entry))
        box.append(prog_box)
        box.append(self._form_row("父条目", parent_combo))
        error_label = _label("", css="per-error", wrap=True)
        box.append(error_label)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.append(_spacer())
        buttons.append(_button("取消", lambda: self._close_dialog(window)))
        buttons.append(_button("保存" if item else "加入", lambda: submit(), css="per-button primary"))
        box.append(buttons)

        last_kind = [initial_kind]

        def sync_kind(*_args: Any) -> None:
            kind = str(kind_combo.get_active_id() or "block")
            date_row.set_visible(kind in ("block", "day"))
            part_row.set_visible(kind == "block")
            value_row.set_visible(kind in ("week", "month", "year"))
            prog_box.set_visible(kind == "prog")
            if kind != last_kind[0]:
                last_kind[0] = kind
                if kind in ("week", "month", "year"):
                    value_entry.set_text(hints.get(kind, ""))

        def submit(*_args: Any) -> None:
            action = action_entry.get_text().strip()
            kind = str(kind_combo.get_active_id() or "block")
            parent = str(parent_combo.get_active_id() or "")
            if parent == "__none__":
                parent = ""
            fields: dict[str, Any] = {"action": action, "kind": kind, "parent": parent}
            if kind == "prog":
                schedule = sched_entry.get_text().strip()
                fields.update(
                    value=schedule,
                    ptype="week" if schedule else "none",
                    target=target_entry.get_text().strip() or None,
                    unit=unit_entry.get_text().strip(),
                    quota=quota_entry.get_text().strip() or 0,
                )
            elif kind == "block":
                fields.update(
                    value=date_entry.get_text().strip(),
                    part=str(part_combo.get_active_id() or "am"),
                )
            elif kind == "day":
                fields.update(value=date_entry.get_text().strip(), part="")
            elif kind in ("week", "month", "year"):
                fields.update(value=value_entry.get_text().strip(), part="")
            else:
                fields.update(value="", part="")
            try:
                if item is None:
                    self.model.add_item(fields)
                else:
                    self.model.update_item(item["id"], fields)
            except ValueError as exc:
                error_label.set_text(str(exc))
                return
            self._close_dialog(window)
            self._commit()

        kind_combo.connect("changed", sync_kind)
        action_entry.connect("activate", lambda _entry: submit())
        action_entry.grab_focus()
        sync_kind()
        window.present()

    def _open_adjust_dialog(self, item_id: str) -> None:
        prog = self.model.by_id(item_id)
        if prog is None or prog["kind"] != "prog":
            return
        current = self.model.prog_total(item_id)
        window, box = self._make_dialog("改计法")
        box.append(_label(str(prog.get("action") or ""), css="per-sec"))
        box.append(
            _label(
                f"当前累计 {current}" + (f" {prog.get('unit')}" if prog.get("unit") else ""),
                css="per-hint",
            )
        )
        total_entry = Gtk.Entry()
        total_entry.set_text(str(current))
        total_entry.set_placeholder_text("新的累计值（非负整数）")
        unit_entry = Gtk.Entry()
        unit_entry.set_text(str(prog.get("unit") or ""))
        note_entry = Gtk.Entry()
        note_entry.set_placeholder_text("备注（可选，如：改单位）")
        box.append(self._form_row("累计", total_entry))
        box.append(self._form_row("单位", unit_entry))
        box.append(self._form_row("备注", note_entry))
        error_label = _label("", css="per-error", wrap=True)
        box.append(error_label)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.append(_spacer())
        buttons.append(_button("取消", lambda: self._close_dialog(window)))

        def submit(*_args: Any) -> None:
            try:
                changed = self.model.adjust_prog(
                    item_id,
                    int(total_entry.get_text().strip() or "0"),
                    unit_entry.get_text().strip(),
                    note_entry.get_text().strip(),
                )
            except ValueError as exc:
                error_label.set_text(str(exc))
                return
            self._close_dialog(window)
            if changed:
                self._commit()

        buttons.append(_button("保存", submit, css="per-button primary"))
        box.append(buttons)
        total_entry.connect("activate", lambda _entry: submit())
        total_entry.grab_focus()
        window.present()

    def _prompt(
        self,
        title: str,
        hint: str,
        initial: str,
        callback: Callable[[str], None],
    ) -> None:
        window, box = self._make_dialog(title, width=380)
        box.append(_label(hint, css="per-hint", wrap=True))
        entry = Gtk.Entry()
        entry.set_text(initial or "")
        entry.set_activates_default(True)
        box.append(entry)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.append(_spacer())

        def submit(*_args: Any) -> None:
            value = entry.get_text()
            self._close_dialog(window)
            callback(value)

        buttons.append(_button("取消", lambda: self._close_dialog(window)))
        buttons.append(_button("确定", submit, css="per-button primary"))
        box.append(buttons)
        entry.connect("activate", lambda _entry: submit())
        entry.grab_focus()
        window.present()

    # -- reading ---------------------------------------------------------

    def _load_reading(self, start: bool) -> None:
        if self._reading_busy:
            return
        self._reading_busy = True
        self._reading_error = ""
        self._render()

        def work() -> None:
            data: dict[str, Any] | None = None
            error = ""
            try:
                data = self._reading_client.start() if start else self._reading_client.status()
            except Exception as exc:
                error = str(exc)
            GLib.idle_add(self._reading_done, data, error, False)

        threading.Thread(target=work, daemon=True).start()

    def _reading_done(
        self,
        data: dict[str, Any] | None,
        error: str,
        clear_flash: bool = True,
    ) -> bool:
        self._reading_busy = False
        if error:
            self._reading_error = error
        elif data is not None:
            self._reading = data
            current = data.get("current") or None
            if current and current.get("id") != self._reading_draft_id:
                self._reading_draft_id = str(current.get("id") or "")
                self._reading_draft = str(current.get("answer") or "")
            elif not current:
                self._reading_draft_id = None
                self._reading_draft = ""
        if clear_flash:
            self._reading_flash = ""
        self._render()
        return False

    def _reading_action(
        self, *, force: bool = False, skip: bool = False, reason: str = ""
    ) -> None:
        if self._reading_busy:
            return
        current = (self._reading or {}).get("current") or None
        if current is None:
            return
        item_id = str(current.get("id") or "")
        self._reading_busy = True
        self._reading_error = ""
        self._reading_flash = ""
        self._render()

        def work() -> None:
            data: dict[str, Any] | None = None
            error = ""
            try:
                if skip:
                    data = self._reading_client.skip(item_id, reason)
                else:
                    data = self._reading_client.answer(
                        item_id, self._reading_draft, force=force, reason=reason
                    )
            except Exception as exc:
                error = str(exc)
            GLib.idle_add(self._reading_done, data, error, True)

        threading.Thread(target=work, daemon=True).start()

    def _schedule_reading(self, current: dict[str, Any]) -> None:
        plan = (self._reading or {}).get("plan") or {}
        plan_id = str(plan.get("id") or "")
        item_id = str(current.get("id") or "")
        title = str(current.get("title") or "")
        if not plan_id or not item_id:
            return
        added = self.model.schedule_reading(plan_id, item_id, title, iso_week(self.anchor))
        if added is None:
            self._reading_flash = "这一项已经在看板上了"
            self._render()
            return
        self._reading_flash = "已排到本周：" + title
        self._commit()

    def _render_reading(self) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self._view_root.append(box)
        if self._reading_error:
            error_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            error_box.append(_label(self._reading_error, css="per-error", wrap=True))
            error_box.append(_button("重试", lambda: self._load_reading(False)))
            box.append(error_box)
        if self._reading is None:
            box.append(
                _label(
                    "正在读取阅读计划…" if self._reading_busy else "还没有读到阅读计划。",
                    css="per-hint",
                )
            )
            return
        reading = self._reading
        plan = reading.get("plan") or {}
        stats = reading.get("stats") or {}
        total = int(stats.get("total") or 0)
        done = int(stats.get("done") or 0)
        skipped = int(stats.get("skipped") or 0)
        head = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        title = _label(str(plan.get("title") or "阅读计划"), css="per-sec")
        title.add_css_class("per-rp-title")
        head.append(title)
        if plan.get("goal"):
            head.append(_label(str(plan.get("goal")), css="per-hint", wrap=True))
        progress = Gtk.ProgressBar()
        progress.set_hexpand(True)
        progress.set_fraction(min(1.0, max(0.0, (done + skipped) / max(1, total))))
        progress.set_show_text(False)
        head.append(progress)
        head.append(
            _label(
                f"{done}/{total} 完成 · {_format_minutes(stats.get('remaining'))} 剩余",
                css="per-hint",
            )
        )
        box.append(head)

        cards = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        cards.set_homogeneous(True)
        for label, value in (
            ("完成", f"{done}/{total}"),
            ("已投入", _format_seconds(stats.get("spent"))),
            ("预计总时", _format_minutes(stats.get("estimated"))),
            ("跳过", str(skipped)),
        ):
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            card.add_css_class("per-stat")
            card.append(_label(value, css="per-sec"))
            card.append(_label(label, css="per-hint"))
            cards.append(card)
        box.append(cards)
        if self._reading_flash:
            box.append(_label(self._reading_flash, css="per-sec", wrap=True))

        current = reading.get("current") or None
        if current is None:
            done_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            done_card.add_css_class("per-card")
            done_card.append(_label("这个计划已经全部完成", css="per-sec"))
            done_card.append(
                _label(
                    "阅读记录在 readplan 的状态里；可以回看导出的复盘页。",
                    css="per-hint",
                    wrap=True,
                )
            )
            box.append(done_card)
        else:
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            card.add_css_class("per-card")
            kicker = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            kicker.add_css_class("per-rp-kicker")
            stage = f"第 {current.get('stage_index')} 段 · {current.get('stage_title')}"
            kicker.append(_label(stage))
            kicker.append(_label(f"预计 {_format_minutes(current.get('est_min'))}"))
            if current.get("seconds"):
                kicker.append(_label(f"已投入 {_format_seconds(current.get('seconds'))}"))
            if current.get("shown_at"):
                kicker.append(_label(f"计时从 {_format_when(str(current.get('shown_at')))}"))
            card.append(kicker)
            title_label = _label(str(current.get("title") or ""), css="per-sec", wrap=True)
            title_label.add_css_class("per-rp-title")
            card.append(title_label)
            if current.get("why"):
                card.append(_label(str(current.get("why")), css="per-hint", wrap=True))
            files = current.get("files") or []
            if isinstance(files, str):
                files = [files]
            if files:
                file_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                for item_file in files:
                    file_row.append(_label(str(item_file), css="per-hint", selectable=True))
                card.append(file_row)
            if current.get("deliverable"):
                card.append(
                    _label("产出：" + str(current.get("deliverable")), css="per-hint", wrap=True)
                )
            question = str(current.get("question") or "")
            if question:
                qlabel = _label(question, css="per-sec", wrap=True)
                qlabel.add_css_class("per-rp-question")
                card.append(qlabel)
                card.append(_label("写一句你自己的答案；空着不能完成。", css="per-hint"))
            else:
                card.append(_label("这一项没有必答问题，读完直接标记完成。", css="per-hint"))

            submit_button = _button(
                "提交答案" if question else "标记完成",
                lambda: self._reading_action(),
                css="per-button primary",
            )
            submit_button.set_sensitive(
                not self._reading_busy and (not question or bool(self._reading_draft.strip()))
            )
            if question:
                draft_view = Gtk.TextView()
                draft_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
                draft_buffer = Gtk.TextBuffer()
                draft_buffer.set_text(self._reading_draft or "")
                draft_view.set_buffer(draft_buffer)
                draft_scroll = Gtk.ScrolledWindow()
                draft_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
                draft_scroll.set_min_content_height(76)
                draft_scroll.set_child(draft_view)
                card.append(draft_scroll)

                def draft_changed(buffer: Gtk.TextBuffer) -> None:
                    self._reading_draft = buffer.get_text(
                        buffer.get_start_iter(), buffer.get_end_iter(), True
                    )
                    submit_button.set_sensitive(
                        not self._reading_busy and bool(self._reading_draft.strip())
                    )

                draft_buffer.connect("changed", draft_changed)

            actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
            start_button = _button(
                "重新计时" if current.get("shown_at") else "开始",
                lambda: self._load_reading(True),
                tooltip="重置这一项的计时起点",
            )
            start_button.set_sensitive(not self._reading_busy)
            actions.append(start_button)
            actions.append(submit_button)
            schedule_button = _button(
                "排到本周",
                lambda c=current: self._schedule_reading(c),
                tooltip="在看板的当前周加一条阅读块，不复制阅读状态",
            )
            schedule_button.set_sensitive(not self._reading_busy)
            actions.append(schedule_button)
            force_button = _button(
                "强制完成",
                lambda c=current: self._prompt(
                    "不回答的理由：",
                    "先跳过问题，之后补",
                    "先跳过问题，之后补",
                    lambda reason: self._reading_action(force=True, reason=reason),
                ),
                css="per-button danger",
            )
            force_button.set_sensitive(not self._reading_busy)
            actions.append(force_button)
            skip_button = _button(
                "跳过",
                lambda: self._prompt(
                    "为什么跳过这一项？",
                    "读过了 / 不需要",
                    "读过了 / 不需要",
                    lambda reason: self._skip_reading(reason),
                ),
                css="per-button danger",
            )
            skip_button.set_sensitive(not self._reading_busy)
            actions.append(skip_button)
            card.append(actions)
            if current.get("answer"):
                card.append(
                    _label(str(current.get("answer")), css="per-hint", wrap=True, selectable=True)
                )
            box.append(card)

        stages = reading.get("stages") or []
        if stages:
            stages_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            stages_card.add_css_class("per-card")
            stages_card.append(_label("阶段", css="per-hint"))
            for stage_data in stages:
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                if stage_data.get("current"):
                    row.add_css_class("per-rp-stage-current")
                row.append(_label(str(stage_data.get("index") or ""), css="per-hint"))
                name = _label(str(stage_data.get("title") or ""), css="per-sec")
                name.set_hexpand(True)
                row.append(name)
                meta = f"{stage_data.get('done', 0)}/{stage_data.get('total', 0)} · {_format_seconds(stage_data.get('seconds'))}"
                if stage_data.get("skipped"):
                    meta += " · 跳过 " + str(stage_data.get("skipped"))
                row.append(_label(meta, css="per-hint"))
                stages_card.append(row)
            box.append(stages_card)
        box.append(
            _label("阅读状态由 readplan 管理；看板只调用它，不另存一份。", css="per-hint", wrap=True)
        )

    def _skip_reading(self, reason: str) -> None:
        reason = reason.strip()
        if not reason:
            self._set_message("跳过需要一个理由")
            return
        self._reading_action(skip=True, reason=reason)

    # -- diary -----------------------------------------------------------

    def _render_diary(self) -> None:
        day = self.anchor
        if self._diary_day != day:
            self._flush_diary()
            self._load_diary(day)
        wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        head.append(_label("一天一个文件，随时回来改。Ctrl+S 立刻写盘。", css="per-hint"))
        status = _label("", css="per-hint")
        status.set_hexpand(True)
        status.set_xalign(1.0)
        self._diary_status = status
        head.append(status)
        wrap.append(head)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.set_min_content_height(420)
        scroll.set_vexpand(True)
        text_view = Gtk.TextView()
        text_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        text_view.set_buffer(self._diary_buffer)
        text_view.set_hexpand(True)
        text_view.set_vexpand(True)
        controller = Gtk.EventControllerKey()
        controller.connect("key-pressed", self._diary_key_pressed)
        text_view.add_controller(controller)
        scroll.set_child(text_view)
        wrap.append(scroll)
        wrap.append(
            _label(
                "文件：" + str(self.store.diary_dir / f"{day}.md"),
                css="per-hint",
                selectable=True,
            )
        )
        self._view_root.append(wrap)
        text_view.grab_focus()

    def _load_diary(self, day: str) -> None:
        error = ""
        try:
            text = self.store.read_diary(day)
        except StorageError as exc:
            text = ""
            error = str(exc)
        self._diary_loading = True
        self._diary_day = day
        self._diary_saved_text = text
        buffer = Gtk.TextBuffer()
        buffer.set_text(text)
        buffer.connect("changed", self._on_diary_changed)
        self._diary_buffer = buffer
        self._diary_loading = False
        if error:
            self._set_message(error)

    def _on_diary_changed(self, _buffer: Gtk.TextBuffer) -> None:
        if self._diary_loading:
            return
        if self._diary_status is not None:
            self._diary_status.set_text("保存中…")
        if self._diary_timer:
            GLib.source_remove(self._diary_timer)
        self._diary_timer = GLib.timeout_add(600, self._diary_timeout)

    def _diary_timeout(self) -> bool:
        self._diary_timer = 0
        self._flush_diary()
        return False

    def _diary_text(self) -> str:
        buffer = self._diary_buffer
        if buffer is None:
            return ""
        return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)

    def _save_diary_now(self, day: str | None = None) -> bool:
        target = day or self._diary_day
        if not target:
            return False
        text = self._diary_text()
        try:
            self.store.write_diary(target, text)
        except StorageError as exc:
            if self._diary_status is not None:
                self._diary_status.set_text("保存失败：" + str(exc))
            return False
        self._diary_saved_text = text
        if self._diary_status is not None:
            self._diary_status.set_text("已保存 " + time.strftime("%H:%M:%S"))
        return True

    def _flush_diary(self) -> None:
        if self._diary_timer:
            GLib.source_remove(self._diary_timer)
            self._diary_timer = 0
        if self._diary_day is None or self._diary_buffer is None:
            return
        if self._diary_text() == self._diary_saved_text:
            return
        self._save_diary_now(self._diary_day)

    def _diary_key_pressed(
        self,
        _controller: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        state: Gdk.ModifierType,
    ) -> bool:
        if state & Gdk.ModifierType.CONTROL_MASK and keyval in (Gdk.KEY_s, Gdk.KEY_S):
            self._flush_diary()
            return True
        return False

    # -- import / export -------------------------------------------------

    def _export_data(self) -> None:
        dialog = Gtk.FileDialog()
        dialog.set_title("导出 per 数据")
        dialog.set_initial_name(f"now-{today_str()}.json")
        root = self.get_root()
        parent = root if isinstance(root, Gtk.Window) else None
        self._file_dialog = dialog

        def done(file_dialog: Gtk.FileDialog, result: Any) -> None:
            try:
                target = file_dialog.save_finish(result)
            except GLib.Error:
                return
            path = target.get_path() if target is not None else None
            if not path:
                self._set_message("导出需要选择本地文件")
                return
            try:
                Path(path).write_text(
                    json.dumps(self.model.data, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
            except OSError as exc:
                self._set_message("导出失败：" + str(exc))
                return
            self._set_message("已导出：" + path)

        dialog.save(parent, None, done)

    def _import_data(self) -> None:
        dialog = Gtk.FileDialog()
        dialog.set_title("导入 per 数据")
        root = self.get_root()
        parent = root if isinstance(root, Gtk.Window) else None
        self._file_dialog = dialog

        def done(file_dialog: Gtk.FileDialog, result: Any) -> None:
            try:
                source = file_dialog.open_finish(result)
            except GLib.Error:
                return
            path = source.get_path() if source is not None else None
            if not path:
                self._set_message("导入需要选择本地文件")
                return
            try:
                raw = json.loads(Path(path).read_text(encoding="utf-8"))
                if not isinstance(raw, dict) or raw.get("version") != 1 or not isinstance(raw.get("items"), list):
                    raise ValueError("格式不对")
                imported = Model(raw).data
            except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
                self._set_message("导入失败：" + str(exc))
                return
            self.model.snapshot("导入数据")
            self.model.data = imported
            self._commit("已导入")

        dialog.open(parent, None, done)
