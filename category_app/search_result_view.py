"""GTK result flows: chips, entity chips and collapsible sections.

The search page still prepares data and owns batch state; this builder owns
the repetitive widget construction and the chip click/right-click wiring.
"""

from __future__ import annotations

from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

Handler = Callable[[], None]
EntityEntry = tuple[str, list[str], Handler, str | None, str | None, int | None]
ChipEntry = tuple[str, Handler, str | None]


class ResultFlow:
    def __init__(
        self,
        target: Gtk.Box,
        *,
        tip_for_tag: Callable[[int, str], str],
        is_batch_mode: Callable[[], bool],
        chip_buttons: dict[tuple[str, int], Gtk.Button],
        batch_order: list[tuple[str, int]],
        batch_keys: set[tuple[str, int]],
        on_toggle_chip: Callable[[Gtk.Button, str, int], None],
        on_menu: Callable[[Gtk.Button, str, int, str], None],
        section_state: dict[str, bool],
    ) -> None:
        self.target = target
        self.tip_for_tag = tip_for_tag
        self.is_batch_mode = is_batch_mode
        self.chip_buttons = chip_buttons
        self.batch_order = batch_order
        self.batch_keys = batch_keys
        self.on_toggle_chip = on_toggle_chip
        self.on_menu = on_menu
        self.section_state = section_state

    def chips(self, entries: list[ChipEntry], container: Gtk.Widget | None = None) -> None:
        container = self.target if container is None else container
        if not entries:
            return
        flow = Gtk.FlowBox()
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_max_children_per_line(8)
        flow.set_column_spacing(4)
        flow.set_row_spacing(4)
        flow.set_margin_start(4)
        flow.set_margin_end(4)
        for entry in entries:
            label, handler = entry[0], entry[1]
            tip = entry[2] if len(entry) > 2 else None
            btn = Gtk.Button(label=label)
            btn.add_css_class("chip")
            btn.add_css_class("flat")
            btn.set_halign(Gtk.Align.START)
            if tip:
                btn.set_tooltip_text(tip)
            btn.connect("clicked", lambda _b, h=handler: h())
            flow.append(btn)
        container.append(flow)

    def entity_chips(
        self, entries: list[EntityEntry], container: Gtk.Widget | None = None
    ) -> None:
        container = self.target if container is None else container
        if not entries:
            return
        flow = Gtk.FlowBox()
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_max_children_per_line(8)
        flow.set_column_spacing(4)
        flow.set_row_spacing(4)
        flow.set_margin_start(4)
        flow.set_margin_end(4)
        for entry in entries:
            name, badges, handler = entry[0], entry[1], entry[2]
            tip = entry[3] if len(entry) > 3 else None
            btn = Gtk.Button()
            btn.add_css_class("chip")
            btn.add_css_class("flat")
            btn.set_halign(Gtk.Align.START)
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            box.append(Gtk.Label(label=name))
            for badge in badges:
                label = Gtk.Label(label=badge)
                label.add_css_class("match-badge")
                box.append(label)
            btn.set_child(box)
            if tip:
                btn.set_tooltip_text(tip)
            kind = entry[4] if len(entry) > 4 else None
            entity_id = entry[5] if len(entry) > 5 else None

            def activate(_b, h=handler, k=kind, i=entity_id, b=btn):
                if self.is_batch_mode() and k and i is not None:
                    self.on_toggle_chip(b, str(k), int(i))
                else:
                    h()

            btn.connect("clicked", activate)
            if kind and entity_id is not None:
                key = (str(kind), int(entity_id))
                self.chip_buttons[key] = btn
                if key in self.batch_keys:
                    self.batch_order.append(key)
                right = Gtk.GestureClick()
                right.set_button(3)
                right.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
                right.connect(
                    "pressed",
                    lambda _g, _n, _x, _y, b=btn, k=kind, i=entity_id, n=name: (
                        self.on_menu(b, k, int(i), n)
                    ),
                )
                btn.add_controller(right)
            flow.append(btn)
        container.append(flow)

    def section(
        self,
        key: str,
        title: str,
        count: int,
        builder: Callable[[Gtk.Box], None],
    ) -> None:
        expander = Gtk.Expander()
        label = Gtk.Label(label=title, xalign=0)
        label.add_css_class("heading")
        expander.set_label_widget(label)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        builder(body)
        expander.set_child(body)
        expander.set_expanded(self.section_state.get(key, count > 0))
        expander.connect(
            "notify::expanded",
            lambda e, _p, k=key, st=self.section_state: st.__setitem__(k, e.get_expanded()),
        )
        self.target.append(expander)


class ResultBatchBar:
    """The batch-delete toolbar; visibility and labels follow page state."""

    def __init__(
        self,
        *,
        on_enter: Callable[[], None],
        on_select_all: Callable[[], None],
        on_delete: Callable[[str], None],
        on_exit: Callable[[], None],
    ) -> None:
        self.widget = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.widget.set_margin_start(4)
        self.widget.set_margin_bottom(2)
        self.label = Gtk.Label(label="批量删除：", xalign=0)
        self.label.add_css_class("dim-label")
        self.widget.append(self.label)
        self.toggle = Gtk.Button(label="批量删除")
        self.toggle.add_css_class("flat")
        self.toggle.set_tooltip_text("进入批量删除模式，点击或拖动结果条目选择")
        self.toggle.connect("clicked", lambda _b: on_enter())
        self.widget.append(self.toggle)
        self.select_all = Gtk.Button(label="全选")
        self.select_all.add_css_class("flat")
        self.select_all.set_tooltip_text("全选当前搜索结果；再次点击取消全选")
        self.select_all.set_visible(False)
        self.select_all.connect("clicked", lambda _b: on_select_all())
        self.widget.append(self.select_all)
        self.actions: dict[str, Gtk.Button] = {}
        for title, mode, tooltip in (
            ("删除关系", "relations", "清除所选文件/标签的挂接和关系边，保留实体"),
            ("删除文件", "files", "删除所选文件实体和磁盘文件"),
            ("删除标签", "tags", "删除所选标签实体及其挂接/关系边"),
        ):
            button = Gtk.Button(label=title)
            button.add_css_class("flat")
            button.set_tooltip_text(tooltip)
            button.set_visible(False)
            button.connect("clicked", lambda _b, m=mode: on_delete(m))
            self.widget.append(button)
            self.actions[mode] = button
        self.exit = Gtk.Button(label="退出")
        self.exit.add_css_class("flat")
        self.exit.set_tooltip_text("退出批量删除（Esc）")
        self.exit.set_visible(False)
        self.exit.connect("clicked", lambda _b: on_exit())
        self.widget.append(self.exit)

    def update(
        self,
        *,
        mode: bool,
        selected: set[tuple[str, int]],
        order: list[tuple[str, int]],
        chip_buttons: dict[tuple[str, int], Gtk.Button],
    ) -> None:
        available = set(chip_buttons)
        selected.intersection_update(available)
        for key, button in chip_buttons.items():
            if key in selected:
                button.add_css_class("batch-selected")
            else:
                button.remove_css_class("batch-selected")
        file_count = sum(1 for kind, _ident in selected if kind == "file")
        tag_count = sum(1 for kind, _ident in selected if kind == "tag")
        total = file_count + tag_count
        self.toggle.set_visible(not mode)
        all_selected = bool(order) and all(key in selected for key in order)
        self.select_all.set_visible(mode)
        self.select_all.set_sensitive(bool(order))
        self.select_all.set_label("取消全选" if all_selected else "全选")
        if mode and total:
            self.label.set_text(f"已选 {total} 项：")
        elif mode:
            self.label.set_text("批量删除（未选择）：")
        else:
            self.label.set_text("批量删除：")
        labels = {"relations": "删除关系", "files": "删除文件", "tags": "删除标签"}
        for action_mode, button in self.actions.items():
            count = total if action_mode == "relations" else (
                file_count if action_mode == "files" else tag_count
            )
            button.set_label(
                labels[action_mode] if count == 0 else f"{labels[action_mode]} ({count})"
            )
            button.set_sensitive(count > 0)
            button.set_visible(mode)
        self.exit.set_visible(mode)
