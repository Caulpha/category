"""GTK page for the simple_todo plugin."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gtk  # noqa: E402

from .model import (  # noqa: E402
    DATED_KINDS,
    FILTERS,
    FILTER_LABELS,
    KIND_LABELS,
    STATE_LABELS,
    TodoError,
    TodoStore,
    default_value,
    describe,
)

FILTER_KEYS = list(FILTERS)
ADD_KINDS = ("soon", "day", "week", "month", "year", "none")
ADD_KIND_LABELS = [KIND_LABELS[kind] for kind in ADD_KINDS]
ADVICE = {
    "day": "YYYY-MM-DD",
    "week": "YYYY-Www",
    "month": "YYYY-MM",
    "year": "YYYY",
}


class TodoPage(Gtk.Box):
    def __init__(self, page_context) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self._page_context = page_context
        self._store = TodoStore()
        self._filter = "open"
        self._edit_window: Gtk.Window | None = None

        self.set_margin_top(16)
        self.set_margin_bottom(16)
        self.set_margin_start(18)
        self.set_margin_end(18)

        self.append(self._build_header())
        self.append(self._build_add_form())
        self.append(self._build_filters())
        self.append(self._build_list())
        self.append(self._build_status())

        controller = Gtk.EventControllerKey()
        controller.connect("key-pressed", self._on_key)
        self.add_controller(controller)

        if self._store.error:
            self._set_status(self._store.error, error=True)
        self._render()

    # ------------------------------------------------------------------ build

    def _build_header(self) -> Gtk.Widget:
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        title_box.set_hexpand(True)
        title = Gtk.Label(label="Simple Todo")
        title.add_css_class("title-3")
        title.set_xalign(0)
        subtitle = Gtk.Label(
            label="动作 + 时间；轻量版 per。任务保存在插件自己的 JSON 文件里。"
        )
        subtitle.add_css_class("dim-label")
        subtitle.set_xalign(0)
        subtitle.set_wrap(True)
        subtitle.set_max_width_chars(60)
        title_box.append(title)
        title_box.append(subtitle)
        header.append(title_box)

        self._undo_button = Gtk.Button(label="撤销")
        self._undo_button.add_css_class("flat")
        self._undo_button.set_valign(Gtk.Align.START)
        self._undo_button.connect("clicked", self._on_undo)
        header.append(self._undo_button)
        return header

    def _build_add_form(self) -> Gtk.Widget:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        outer.set_margin_top(2)
        outer.set_margin_bottom(2)

        self._text_entry = Gtk.Entry()
        self._text_entry.set_placeholder_text("要做什么？")
        self._text_entry.set_hexpand(True)
        self._text_entry.connect("activate", self._on_add)
        outer.append(self._text_entry)

        controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        kind_label = Gtk.Label(label="时间")
        kind_label.add_css_class("dim-label")
        controls.append(kind_label)

        self._kind_dropdown = Gtk.DropDown.new_from_strings(ADD_KIND_LABELS)
        self._kind_dropdown.set_selected(ADD_KINDS.index("soon"))
        controls.append(self._kind_dropdown)

        self._value_entry = Gtk.Entry()
        self._value_entry.set_width_chars(15)
        self._value_entry.set_visible(False)
        self._value_entry.connect("activate", self._on_add)
        controls.append(self._value_entry)

        add = Gtk.Button(label="加入")
        add.add_css_class("suggested-action")
        add.set_tooltip_text("回车也可以加入；近期任务不占日期")
        add.connect("clicked", self._on_add)
        controls.append(add)
        controls.set_hexpand(True)
        outer.append(controls)

        self._kind_dropdown.connect("notify::selected", self._on_kind_changed)
        return outer

    def _build_filters(self) -> Gtk.Widget:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        label = Gtk.Label(label="视图")
        label.add_css_class("dim-label")
        row.append(label)
        self._filter_dropdown = Gtk.DropDown.new_from_strings(
            [FILTER_LABELS[key] for key in FILTER_KEYS]
        )
        self._filter_dropdown.set_selected(FILTER_KEYS.index("open"))
        self._filter_dropdown.connect("notify::selected", self._on_filter_changed)
        row.append(self._filter_dropdown)
        outer.append(row)

        self._counts = Gtk.Label()
        self._counts.add_css_class("dim-label")
        self._counts.set_xalign(0)
        self._counts.set_wrap(True)
        outer.append(self._counts)
        return outer

    def _build_list(self) -> Gtk.Widget:
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)
        scroller.set_hexpand(True)
        self._list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self._list_box.set_halign(Gtk.Align.FILL)
        self._list_box.set_hexpand(True)
        scroller.set_child(self._list_box)
        return scroller

    def _build_status(self) -> Gtk.Widget:
        self._status = Gtk.Label()
        self._status.set_xalign(0)
        self._status.add_css_class("dim-label")
        self._status.set_wrap(True)
        return self._status

    # ---------------------------------------------------------------- helpers

    def _selected_kind(self) -> str:
        return ADD_KINDS[self._kind_dropdown.get_selected()]

    def _set_status(self, message: str, *, error: bool = False) -> None:
        self._status.set_text(message)
        if error:
            self._status.add_css_class("error")
        else:
            self._status.remove_css_class("error")

    def _clear_list(self) -> None:
        child = self._list_box.get_first_child()
        while child is not None:
            self._list_box.remove(child)
            child = self._list_box.get_first_child()

    def _render(self) -> None:
        counts = self._store.counts()
        self._counts.set_text(
            f"待办 {counts['open']} · 近期 {counts['soon']} · "
            f"本周 {counts['week']} · 搁置 {counts['pending']}"
        )
        if self._store.undo_label:
            self._undo_button.set_sensitive(True)
            self._undo_button.set_tooltip_text(f"撤销：{self._store.undo_label}")
        else:
            self._undo_button.set_sensitive(False)
            self._undo_button.set_tooltip_text("没有可撤销的操作")

        self._clear_list()
        items = self._store.visible(self._filter)
        if not items:
            empty = Gtk.Label(label="这里没有任务。")
            empty.add_css_class("dim-label")
            empty.set_xalign(0)
            empty.set_halign(Gtk.Align.START)
            empty.set_margin_top(24)
            empty.set_margin_bottom(24)
            empty.set_margin_start(8)
            self._list_box.append(empty)
            return
        for item in items:
            self._list_box.append(self._build_row(item))

    def _build_row(self, item: dict) -> Gtk.Widget:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row.add_css_class("card")
        row.set_hexpand(True)
        row.set_margin_top(3)
        row.set_margin_bottom(3)
        row.set_margin_start(8)
        row.set_margin_end(6)

        check = Gtk.CheckButton()
        check.set_active(item["state"] == "done")
        check.set_sensitive(item["state"] in ("open", "done"))
        check.set_valign(Gtk.Align.START)
        check.set_tooltip_text("完成 / 恢复")
        check.connect("toggled", self._on_check, item["id"])
        row.append(check)

        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text_box.set_hexpand(True)
        title = Gtk.Label(label=item["text"])
        title.set_xalign(0)
        title.set_wrap(True)
        title.set_hexpand(True)
        if item["state"] in ("done", "dropped"):
            title.set_opacity(0.55)
        meta = Gtk.Label(label=describe(item))
        meta.set_xalign(0)
        meta.add_css_class("dim-label")
        text_box.append(title)
        text_box.append(meta)
        row.append(text_box)

        menu = Gtk.MenuButton()
        menu.set_icon_name("view-more-symbolic")
        menu.add_css_class("flat")
        menu.set_valign(Gtk.Align.START)
        menu.set_tooltip_text("任务操作")
        menu.set_popover(self._build_row_menu(item))
        row.append(menu)
        return row

    def _build_row_menu(self, item: dict) -> Gtk.Popover:
        popover = Gtk.Popover()
        menu = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        menu.set_margin_top(4)
        menu.set_margin_bottom(4)
        menu.set_margin_start(4)
        menu.set_margin_end(4)

        def add_action(label: str, callback) -> None:
            button = Gtk.Button(label=label)
            button.add_css_class("flat")
            button.set_halign(Gtk.Align.FILL)
            button.connect("clicked", lambda _b: (popover.popdown(), callback()))
            menu.append(button)

        add_action("编辑…", lambda: self._open_edit(item["id"]))
        if item["state"] == "open":
            add_action("暂缓", lambda: self._change_state(item["id"], "pending"))
            add_action("放弃", lambda: self._change_state(item["id"], "dropped"))
        else:
            add_action("恢复", lambda: self._change_state(item["id"], "open"))
        add_action("删除", lambda: self._delete(item["id"]))
        popover.set_child(menu)
        return popover

    # ---------------------------------------------------------------- actions

    def _on_kind_changed(self, dropdown, _param) -> None:
        kind = ADD_KINDS[dropdown.get_selected()]
        dated = kind in DATED_KINDS
        self._value_entry.set_visible(dated)
        if dated:
            self._value_entry.set_text(default_value(kind))
            advice = ADVICE.get(kind, "")
            self._value_entry.set_placeholder_text(advice)
        else:
            self._value_entry.set_text("")

    def _on_filter_changed(self, dropdown, _param) -> None:
        self._filter = FILTER_KEYS[dropdown.get_selected()]
        self._render()

    def _on_add(self, _widget=None) -> None:
        kind = self._selected_kind()
        value = self._value_entry.get_text() if kind in DATED_KINDS else ""
        try:
            item = self._store.add(self._text_entry.get_text(), kind, value)
        except TodoError as exc:
            self._set_status(str(exc), error=True)
            return
        self._text_entry.set_text("")
        self._text_entry.grab_focus()
        self._render()
        self._set_status(f"已加入：{item['text']}")

    def _on_check(self, button: Gtk.CheckButton, item_id: str) -> None:
        item = self._store.get(item_id)
        if item is None:
            return
        target = "done" if button.get_active() else "open"
        if item["state"] == target:
            return
        try:
            self._store.set_state(item_id, target)
        except TodoError as exc:
            self._set_status(str(exc), error=True)
            button.set_active(item["state"] == "done")
            return
        self._render()
        self._set_status("已完成" if target == "done" else "已恢复")

    def _change_state(self, item_id: str, state: str) -> None:
        try:
            self._store.set_state(item_id, state)
        except TodoError as exc:
            self._set_status(str(exc), error=True)
            return
        self._render()
        self._set_status(STATE_LABELS.get(state, state))

    def _delete(self, item_id: str) -> None:
        try:
            text = self._store.delete(item_id)
        except TodoError as exc:
            self._set_status(str(exc), error=True)
            return
        self._render()
        self._set_status(f"已删除：{text}")

    def _on_undo(self, _button=None) -> None:
        try:
            label = self._store.undo()
        except TodoError as exc:
            self._set_status(str(exc), error=True)
            return
        self._render()
        self._set_status(f"已撤销：{label}")

    def _on_key(self, _controller, keyval, _keycode, state) -> bool:
        if keyval == Gdk.KEY_z and state & Gdk.ModifierType.CONTROL_MASK:
            self._on_undo()
            return True
        return False

    def _open_edit(self, item_id: str) -> None:
        item = self._store.get(item_id)
        if item is None:
            return
        if self._edit_window is not None:
            self._edit_window.present()
            return

        window = Gtk.Window()
        window.set_title("编辑任务")
        window.set_modal(True)
        window.set_default_size(460, 220)
        root = self.get_root()
        if isinstance(root, Gtk.Window):
            window.set_transient_for(root)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        outer.set_margin_top(14)
        outer.set_margin_bottom(14)
        outer.set_margin_start(14)
        outer.set_margin_end(14)

        text = Gtk.Entry()
        text.set_text(item["text"])
        text.set_hexpand(True)
        outer.append(Gtk.Label(label="任务", xalign=0))
        outer.append(text)

        time_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        kind = Gtk.DropDown.new_from_strings(ADD_KIND_LABELS)
        kind.set_selected(ADD_KINDS.index(item["kind"]))
        value = Gtk.Entry()
        value.set_width_chars(15)
        value.set_text(item["value"])
        dated = item["kind"] in DATED_KINDS
        value.set_visible(dated)
        time_row.append(Gtk.Label(label="时间", xalign=0))
        time_row.append(kind)
        time_row.append(value)
        outer.append(time_row)

        error = Gtk.Label()
        error.add_css_class("error")
        error.set_xalign(0)
        error.set_visible(False)
        outer.append(error)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label="取消")
        save = Gtk.Button(label="保存")
        save.add_css_class("suggested-action")
        buttons.append(cancel)
        buttons.append(save)
        outer.append(buttons)
        window.set_child(outer)

        def sync_time(_dropdown=None, _param=None) -> None:
            selected = ADD_KINDS[kind.get_selected()]
            is_dated = selected in DATED_KINDS
            value.set_visible(is_dated)
            if is_dated and not value.get_text().strip():
                value.set_text(default_value(selected))
                value.set_placeholder_text(ADVICE.get(selected, ""))

        kind.connect("notify::selected", sync_time)

        def close(_widget=None) -> None:
            self._edit_window = None
            window.destroy()

        def save_item(_widget=None) -> None:
            try:
                self._store.update(
                    item_id,
                    text=text.get_text(),
                    kind=ADD_KINDS[kind.get_selected()],
                    value=value.get_text(),
                )
            except TodoError as exc:
                error.set_text(str(exc))
                error.set_visible(True)
                return
            close()
            self._render()
            self._set_status("已保存")

        cancel.connect("clicked", close)
        save.connect("clicked", save_item)
        text.connect("activate", save_item)
        window.connect("destroy", lambda _w: setattr(self, "_edit_window", None))
        self._edit_window = window
        window.present()
        text.grab_focus()


def build_page(page_context) -> Gtk.Widget:
    return TodoPage(page_context)


__all__ = ["TodoPage", "build_page"]
