"""右栏详情区的 GTK 构造与关系操作。"""

from __future__ import annotations

from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

from . import operations  # noqa: E402


class DetailSectionsMixin:
    """Reusable detail-pane sections for :class:`category_app.app.Window`."""

    def _detail_section_head(
        self,
        title: str,
        count: int,
        *,
        on_add: Callable[[], None] | None = None,
        add_tooltip: str = "添加",
    ) -> Gtk.Box:
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        head.append(self._section_label(f"{title}（{count}）"))
        if on_add is not None:
            add = Gtk.Button(icon_name="list-add-symbolic")
            add.add_css_class("flat")
            add.set_tooltip_text(add_tooltip)
            add.connect("clicked", lambda _b: on_add())
            head.append(add)
        return head


    def _attach_detail_menu(
        self, widget: Gtk.Widget, items: list[tuple[str, Callable[[], Any]]]
    ) -> None:
        gesture = Gtk.GestureClick()
        gesture.set_button(3)
        gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        gesture.connect(
            "pressed",
            lambda _g, _n, _x, _y: self._show_detail_menu(widget, items),
        )
        widget.add_controller(gesture)


    def _show_detail_menu(
        self, anchor: Gtk.Widget, items: list[tuple[str, Callable[[], Any]]]
    ) -> None:
        old = getattr(self, "_detail_popover", None)
        if old is not None:
            old.popdown()
        pop = Gtk.Popover()
        pop.add_css_class("app-menu")
        pop.set_has_arrow(False)
        pop.set_parent(anchor)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_top(6)
        box.set_margin_bottom(6)
        box.set_margin_start(6)
        box.set_margin_end(6)
        for label, handler in items:
            button = Gtk.Button(label=label)
            button.add_css_class("flat")
            button.set_halign(Gtk.Align.FILL)
            button.connect(
                "clicked",
                lambda _b, h=handler, p=pop: (p.popdown(), h()),
            )
            box.append(button)
        pop.set_child(box)

        def closed(_pop: Gtk.Popover) -> None:
            if getattr(self, "_detail_popover", None) is pop:
                self._detail_popover = None
            pop.unparent()

        pop.connect("closed", closed)
        pop.popup()
        self._detail_popover = pop


    def _confirm_delete_relation(
        self, kind: str, src: int, dst: int, rel: int, rel_name: str
    ) -> None:
        operation = (
            operations.remove_file_relation if kind == "file"
            else operations.remove_tag_relation
        )
        self._confirm(
            "删除关系",
            f"删除关系「{rel_name}」？",
            lambda: self._run_operation(
                lambda: operation(int(src), int(dst), int(rel)),
                success=f"已删除关系：{rel_name}",
            ),
        )


    def _relation_type_section(
        self,
        box: Gtk.Box,
        title: str,
        edges: list[dict[str, Any]],
        kind: str,
        *,
        rel_name: str,
        rel_id: int | None = None,
        on_add: Callable[[], None] | None = None,
    ) -> None:
        box.append(
            self._detail_section_head(
                title, len(edges), on_add=on_add, add_tooltip=f"添加{title}关系"
            )
        )
        if not edges:
            box.append(self._dim("没有"))
            return
        for edge in edges:
            btn = Gtk.Button()
            btn.add_css_class("flat")
            btn.set_halign(Gtk.Align.START)
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            rel = Gtk.Label(label=f"{rel_name}: ")
            rel.add_css_class("self-ref")
            row.append(rel)
            row.append(Gtk.Label(label=edge["src_name"]))
            row.append(Gtk.Label(label="→"))
            dst_label = Gtk.Label(label=edge["dst_name"])
            dst_label.add_css_class("jump-target")
            row.append(dst_label)
            btn.set_child(row)
            btn.set_tooltip_text(f"{rel_name}: {edge['src_name']} → {edge['dst_name']}")
            dst = int(edge["dst_id"])
            if kind == "file":
                open_target = lambda o=dst: self._open_file(o)
            else:
                open_target = lambda o=dst: self._open_tag(o)
            btn.connect("clicked", lambda _b, action=open_target: action())
            if rel_id is not None:
                self._attach_detail_menu(
                    btn,
                    [
                        ("打开目标", open_target),
                        (
                            "删除关系",
                            lambda e=edge: self._confirm_delete_relation(
                                kind,
                                int(e["src_id"]),
                                int(e["dst_id"]),
                                int(rel_id),
                                rel_name,
                            ),
                        ),
                    ],
                )
            box.append(btn)


    def _append_edges(
        self,
        box: Gtk.Box,
        title: str,
        edges: list[dict[str, Any]],
        kind: str,
        *,
        self_id: int,
        self_name: str,
        outgoing: bool,
        on_add: Callable[[], None] | None = None,
    ) -> None:
        box.append(
            self._detail_section_head(
                title, len(edges), on_add=on_add, add_tooltip=f"添加{title}关系"
            )
        )
        if not edges:
            box.append(self._dim("没有"))
            return
        for edge in edges:
            other = int(edge["other_id"])
            if outgoing:
                src_name, dst_name = self_name, edge["other_name"]
                src_self, dst_self = True, other == self_id
                src_id, dst_id = self_id, other
            else:
                src_name, dst_name = edge["other_name"], self_name
                src_self, dst_self = other == self_id, True
                src_id, dst_id = other, self_id
            btn = Gtk.Button()
            btn.add_css_class("flat")
            btn.set_halign(Gtk.Align.START)
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            prefix = Gtk.Label(label=f"{edge['rel_name']}: ")
            row.append(prefix)
            src = Gtk.Label(label=src_name)
            dst = Gtk.Label(label=dst_name)
            if src_self:
                src.add_css_class("self-ref")
            if dst_self:
                dst.add_css_class("self-ref")
            if outgoing:
                dst.add_css_class("jump-target")
            else:
                src.add_css_class("jump-target")
            row.append(src)
            row.append(Gtk.Label(label="→"))
            row.append(dst)
            btn.set_child(row)
            btn.set_tooltip_text(f"{edge['rel_name']}: {src_name} → {dst_name}")
            if kind == "file":
                open_target = lambda o=other: self._open_file(o)
            else:
                open_target = lambda o=other: self._open_tag(o)
            btn.connect("clicked", lambda _b, action=open_target: action())
            self._attach_detail_menu(
                btn,
                [
                    ("打开目标", open_target),
                    (
                        "删除关系",
                        lambda e=edge,
                        s=src_id,
                        d=dst_id: self._confirm_delete_relation(
                            kind, s, d, int(e["rel"]), str(e["rel_name"])
                        ),
                    ),
                ],
            )
            box.append(btn)


    def _section_label(self, text: str) -> Gtk.Label:
        label = Gtk.Label(label=text, xalign=0)
        label.add_css_class("heading")
        label.set_margin_top(6)
        return label


    def _dim(self, text: str) -> Gtk.Label:
        label = Gtk.Label(label=text, xalign=0)
        label.add_css_class("dim-label")
        return label
