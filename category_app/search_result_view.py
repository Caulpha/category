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
