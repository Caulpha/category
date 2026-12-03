"""Modal forms, pickers and confirmations used across the window.

Keeping these dialogs in one module makes their lifecycle (transient windows,
entry validation, candidate search) independent from the pages that open
them.  Callers still provide only callbacks; the dialog never reaches into a
page's widgets.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk, Pango  # noqa: E402

from . import actions, db, operations, semantic, service  # noqa: E402
from . import diagnostics


class DialogsMixin:
    """Small modal dialogs: forms, pickers and yes/no confirmations."""

    def _form(self, title: str, fields: list[tuple[str, str]], on_ok) -> None:
        win = Gtk.Window(transient_for=self, modal=True, title=title)
        win.set_default_size(380, -1)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(12); box.set_margin_bottom(12)
        box.set_margin_start(12); box.set_margin_end(12)
        entries: dict[str, Gtk.Entry] = {}
        for label, default in fields:
            row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            cap = Gtk.Label(label=label, xalign=0)
            cap.add_css_class("caption")
            entry = Gtk.Entry()
            entry.set_text(default)
            row.append(cap)
            row.append(entry)
            box.append(row)
            entries[label] = entry
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label="取消")
        cancel.connect("clicked", lambda _b: win.close())
        ok = Gtk.Button(label="确定")
        ok.add_css_class("suggested-action")
        def submit(_b=None):
            values = {k: e.get_text() for k, e in entries.items()}
            win.close()
            on_ok(values)
        ok.connect("clicked", submit)
        for entry in entries.values():
            entry.connect("activate", submit)
        buttons.append(cancel)
        buttons.append(ok)
        box.append(buttons)
        win.set_child(box)
        win.present()
        if entries:
            next(iter(entries.values())).grab_focus()

    # -- 新建标签与关系 -----------------------------------------------
    def _entry_of(self, field) -> Gtk.Entry:
        return getattr(field, "_entry", field)

    def _select_candidate(self, field, ident: int, name: str) -> None:
        if self._candidate_is_excluded(field, ident):
            return
        entry = self._entry_of(field)
        entry._suppress = True
        entry.set_text(name)
        entry._suppress = False
        entry._sel = (int(ident), name)
        if hasattr(field, "_sel"):
            field._sel = entry._sel
        scroller = getattr(field, "_scroller", None)
        if scroller is not None:
            scroller.set_visible(False)
        hook = getattr(field, "_on_change", None)
        if hook is not None:
            hook()

    @staticmethod
    def _candidate_is_excluded(field, ident: int) -> bool:
        excluded = getattr(field, "_excluded_id", None)
        return excluded is not None and int(ident) == int(excluded)

    def _exclude_candidate(self, field, ident: int | None) -> None:
        """Hide one entity from a candidate field (``None`` clears it)."""
        value = None if ident is None else int(ident)
        if getattr(field, "_excluded_id", None) == value:
            return
        field._excluded_id = value
        entry = self._entry_of(field)
        selected = getattr(entry, "_sel", None)
        if value is not None and selected is not None and int(selected[0]) == value:
            entry._suppress = True
            entry.set_text("")
            entry._suppress = False
            entry._sel = None
            if hasattr(field, "_sel"):
                field._sel = None
        render = getattr(field, "_render", None)
        if render is not None:
            render()
        hook = getattr(field, "_on_change", None)
        if hook is not None:
            hook()

    def _link_relation_fields(self, first, second) -> None:
        """Make two source/target fields exclude each other's selection."""
        guard = {"busy": False}

        def sync(source, target) -> None:
            if guard["busy"]:
                return
            guard["busy"] = True
            try:
                selected = getattr(self._entry_of(source), "_sel", None)
                self._exclude_candidate(
                    target, int(selected[0]) if selected is not None else None
                )
            finally:
                guard["busy"] = False

        first._on_change = lambda: sync(first, second)
        second._on_change = lambda: sync(second, first)

    @staticmethod
    def _visible_candidates(field, items: dict[Any, Any]):
        excluded = getattr(field, "_excluded_id", None)
        if excluded is None:
            return list(items.items())
        return [
            (key, item)
            for key, item in items.items()
            if int(key[1]) != int(excluded)
        ]

    def _candidate_entry(self, kind: str, placeholder: str = "", on_pick=None):
        field = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        entry = Gtk.Entry()
        entry.set_placeholder_text(placeholder)
        entry.set_valign(Gtk.Align.CENTER)
        entry.set_vexpand(False)
        entry._sel = None
        entry._suppress = False
        field._entry = entry
        field._sel = None
        field._excluded_id = None
        field._on_change = None

        listbox = Gtk.ListBox()
        listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        listbox.add_css_class("candidate-list")
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.add_css_class("candidate-scroller")
        scroller.set_propagate_natural_height(True)
        scroller.set_max_content_height(160)
        scroller.set_min_content_height(0)
        scroller.set_visible(False)
        scroller.set_child(listbox)
        field._listbox = listbox
        field._scroller = scroller
        entry.set_hexpand(True)
        entry_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        entry_row.append(entry)
        semantic_star = self._semantic_star_toggle()
        sem_state = semantic.status(self.config)
        semantic_star.set_sensitive(bool(sem_state.get("available")))
        semantic_star.set_tooltip_text(
            "同时进行语义搜索" if sem_state.get("available")
            else f"语义搜索不可用：{sem_state.get('reason') or '未启用'}"
        )
        field._semantic_star = semantic_star
        entry_row.append(semantic_star)
        expand_btn = Gtk.Button(icon_name="view-grid-symbolic")
        expand_btn.add_css_class("flat")
        expand_btn.set_tooltip_text("展开候选列表")
        expand_btn.set_can_focus(False)
        entry_row.append(expand_btn)
        field._expand_btn = expand_btn
        field._entry_row = entry_row
        field.append(entry_row)
        field.append(scroller)

        state: dict[str, Any] = {"seq": 0, "items": {}}

        def select(ident: int, name: str) -> None:
            self._select_candidate(field, ident, name)
            if on_pick is not None:
                on_pick(int(ident), name)

        def add_item(item_kind: str, ident: int, name: str, badges: list[str], tip: str = "") -> None:
            key = (item_kind, int(ident))
            item = state["items"].get(key)
            if item is None:
                item = {"name": name, "badges": [], "tip": tip}
                state["items"][key] = item
            for badge in badges:
                if badge not in item["badges"]:
                    item["badges"].append(badge)
            if tip and not item.get("tip"):
                item["tip"] = tip

        def render() -> None:
            listbox.remove_all()
            visible = self._visible_candidates(field, state["items"])
            expand_btn.set_sensitive(bool(visible))
            if not visible:
                scroller.set_visible(False)
                return
            for (_item_kind, ident), item in visible:
                row = Gtk.ListBoxRow()
                row._ident = ident
                row._name = item["name"]
                hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                label = Gtk.Label(label=item["name"], xalign=0)
                label.set_hexpand(True)
                label.set_ellipsize(Pango.EllipsizeMode.END)
                hbox.append(label)
                for badge in item["badges"]:
                    badge_label = Gtk.Label(label=badge)
                    badge_label.add_css_class("match-badge")
                    hbox.append(badge_label)
                if item.get("tip"):
                    hbox.set_tooltip_text(item["tip"])
                row.set_child(hbox)
                listbox.append(row)
            scroller.set_visible(True)

        field._render = render

        def on_selected(_listbox, row) -> None:
            if row is not None:
                select(row._ident, row._name)

        listbox.connect("row-selected", on_selected)

        def open_expanded() -> None:
            win = Gtk.Window(transient_for=self, modal=True, title="选择文件" if kind == "file" else "选择标签")
            win.set_default_size(max(760, self.get_width() - 80), max(480, self.get_height() - 100))
            header = Gtk.HeaderBar()
            close = Gtk.Button(label="关闭")
            close.connect("clicked", lambda _b: win.close())
            header.pack_end(close)
            win.set_titlebar(header)
            scroller_big = Gtk.ScrolledWindow()
            scroller_big.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            flow = Gtk.FlowBox()
            flow.set_selection_mode(Gtk.SelectionMode.NONE)
            flow.set_max_children_per_line(2)
            flow.set_min_children_per_line(1)
            flow.set_column_spacing(8)
            flow.set_row_spacing(8)
            flow.set_valign(Gtk.Align.START)
            flow.set_margin_top(8)
            flow.set_margin_bottom(8)
            flow.set_margin_start(8)
            flow.set_margin_end(8)
            for (_item_kind, ident), item in self._visible_candidates(field, state["items"]):
                chip = Gtk.Button()
                chip.add_css_class("chip")
                chip.add_css_class("candidate-chip")
                chip.set_hexpand(False)
                chip.set_vexpand(False)
                chip.set_halign(Gtk.Align.START)
                chip.set_valign(Gtk.Align.START)
                hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                name_label = Gtk.Label(label=item["name"], xalign=0)
                name_label.set_hexpand(True)
                name_label.set_ellipsize(Pango.EllipsizeMode.END)
                name_label.set_max_width_chars(40)
                hbox.append(name_label)
                for badge in item["badges"]:
                    badge_label = Gtk.Label(label=badge)
                    badge_label.add_css_class("match-badge")
                    hbox.append(badge_label)
                chip.set_child(hbox)
                if item.get("tip"):
                    chip.set_tooltip_text(item["tip"])
                chip.connect("clicked", lambda _b, i=ident, n=item["name"]: (select(i, n), win.close()))
                flow.append(chip)
            if not flow.get_first_child():
                empty = Gtk.Label(label="没有候选，请先在输入框中输入内容", xalign=0)
                empty.add_css_class("dim-label")
                empty.set_margin_top(12)
                empty.set_margin_start(12)
                flow.append(empty)
            scroller_big.set_child(flow)
            win.set_child(scroller_big)
            field._expanded_window = win
            field._expanded_flow = flow
            win.present()

        expand_btn.connect("clicked", lambda _b: open_expanded())

        def apply_semantic(seq: int, hits: list[dict[str, Any]]) -> bool:
            if state["seq"] != seq or not semantic_star.get_active():
                return False
            tag_ids = {int(h["id"]) for h in hits if h["kind"] in ("tag_name", "tag_info") and kind == "tag"}
            file_ids = {int(h["id"]) for h in hits if h["kind"] == "file" and kind == "file"}
            tags: dict[int, Any] = {}
            files: dict[int, Any] = {}
            try:
                with db.connect() as conn:
                    if tag_ids:
                        for row in db.rows(
                            conn,
                            "select tag_id, tag_name, tag_info from category.tag where tag_id = any(%s)",
                            (list(tag_ids),),
                        ):
                            tags[int(row["tag_id"])] = row
                    if file_ids:
                        for row in db.rows(
                            conn,
                            "select file_id, coalesce(original_name, rel_path) as name, rel_path "
                            "from category.file where file_id = any(%s)",
                            (list(file_ids),),
                        ):
                            files[int(row["file_id"])] = row
            except Exception:
                return False
            for hit in hits:
                ident = int(hit["id"])
                pct = f"{float(hit['score']) * 100:.1f}%"
                if kind == "file" and hit["kind"] == "file":
                    row = files.get(ident)
                    name = row["name"] if row is not None else (hit.get("text") or f"file {ident}")
                    add_item("file", ident, name, [f"语义匹配 {pct}"])
                elif kind == "tag" and hit["kind"] in ("tag_name", "tag_info"):
                    row = tags.get(ident)
                    if row is None:
                        continue
                    prefix = "名称语义匹配 " if hit["kind"] == "tag_name" else "备注语义匹配 "
                    info = row.get("tag_info") or "（无备注）"
                    add_item(
                        "tag", ident, row["tag_name"], [prefix + pct],
                        f"名称：{row['tag_name']}\n备注：{info}",
                    )
            render()
            return False

        def semantic_fill(text: str, seq: int) -> None:
            if not self.config.data.get("semantic", {}).get("enabled"):
                return
            if not semantic.status(self.config).get("available"):
                return

            def worker() -> None:
                try:
                    hits = semantic.search(self.config, text, top_k=10)
                except Exception:
                    hits = []
                GLib.idle_add(apply_semantic, seq, hits)

            threading.Thread(target=worker, daemon=True).start()

        def basic_fill(text: str, seq: int) -> None:
            try:
                with db.connect() as conn:
                    result = service.basic_search(conn, text)
            except Exception:
                return
            if state["seq"] != seq:
                return
            state["items"] = {}
            needle = text.casefold()
            if kind == "file":
                for row in result["files"][:10]:
                    name = row["original_name"] or row["rel_path"]
                    add_item("file", int(row["file_id"]), name, ["匹配"])
            else:
                name_ids = {int(r["tag_id"]) for r in result["tags_name"]}
                info_ids = {int(r["tag_id"]) for r in result["tags_info"]}
                for row in result["tags"][:10]:
                    tag_id = int(row["tag_id"])
                    badges: list[str] = []
                    if tag_id in name_ids or needle in (row["tag_name"] or "").casefold():
                        badges.append("名称匹配")
                    if tag_id in info_ids or needle in (row.get("tag_info") or "").casefold():
                        badges.append("备注匹配")
                    if not badges:
                        badges.append("匹配")
                    info = row.get("tag_info") or "（无备注）"
                    add_item(
                        "tag", tag_id, row["tag_name"], badges,
                        f"名称：{row['tag_name']}\n备注：{info}",
                    )
            render()
            expand_btn.set_sensitive(bool(self._visible_candidates(field, state["items"])))
            if semantic_star.get_active():
                semantic_fill(text, seq)

        def changed(_entry) -> None:
            if entry._suppress:
                return
            text = entry.get_text().strip()
            if entry._sel is not None and text != entry._sel[1]:
                entry._sel = None
                field._sel = None
            hook = getattr(field, "_on_change", None)
            if hook is not None:
                hook()
            state["seq"] += 1
            seq = state["seq"]
            if not text:
                state["items"] = {}
                render()
                return

            def later() -> bool:
                if state["seq"] == seq:
                    basic_fill(text, seq)
                return False

            GLib.timeout_add(180, later)

        entry.connect("changed", changed)
        semantic_star.connect("toggled", lambda _b: changed(entry))
        return field

    def _pick_file(self, field) -> int:
        entry = self._entry_of(field)
        sel = getattr(entry, "_sel", None)
        if sel is None or entry.get_text().strip() != sel[1]:
            raise actions.ActionError("请先从候选中选择文件")
        if self._candidate_is_excluded(field, int(sel[0])):
            raise actions.ActionError("源和目标不能是同一个文件")
        return int(sel[0])

    def _pick_tag(self, field) -> int:
        entry = self._entry_of(field)
        sel = getattr(entry, "_sel", None)
        if sel is None or entry.get_text().strip() != sel[1]:
            raise actions.ActionError("请先从候选中选择标签")
        if self._candidate_is_excluded(field, int(sel[0])):
            raise actions.ActionError("源和目标不能是同一个标签")
        return int(sel[0])

    def _tag_or_prompt(self, field) -> int | None:
        try:
            return self._pick_tag(field)
        except actions.ActionError:
            entry = self._entry_of(field)
            name = entry.get_text().strip()
            if not name:
                self._error("请选择标签，或输入新标签名后新建")
                return None
            self._confirm(
                "新建标签",
                f"没有选中的标签「{name}」，要新建它吗？",
                yes="新建",
                on_yes=lambda: self._tag_create_dialog(
                    initial_name=name,
                    on_created=lambda tid, tname: self._select_candidate(field, tid, tname),
                ),
            )
            return None

    def _tag_create_dialog(self, *, initial_name: str = "", on_created=None) -> None:
        win = Gtk.Window(transient_for=self, modal=True, title="新建标签")
        win.set_default_size(420, 320)
        header = Gtk.HeaderBar()
        win.set_titlebar(header)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(12); box.set_margin_bottom(12)
        box.set_margin_start(12); box.set_margin_end(12)
        name_entry = Gtk.Entry(placeholder_text="标签名", text=initial_name)
        info_entry = Gtk.Entry(placeholder_text="备注（可选）")
        box.append(Gtk.Label(label="标签名", xalign=0)); box.append(name_entry)
        box.append(Gtk.Label(label="备注", xalign=0)); box.append(info_entry)
        flags_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        checks = {}
        for key, label in (
            ("transitive", "可传递"),
            ("reflexive", "自反"),
            ("is_symmetric", "对称"),
        ):
            check = Gtk.CheckButton(label=label)
            checks[key] = check
            flags_box.append(check)
        box.append(Gtk.Label(label="作为关系时", xalign=0)); box.append(flags_box)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        buttons.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label="取消")
        create = Gtk.Button(label="新建")
        create.add_css_class("suggested-action")
        buttons.append(cancel); buttons.append(create)
        box.append(buttons)
        win.set_child(box)

        def commit() -> None:
            name = name_entry.get_text().strip()
            if not name:
                self._error("标签名不能为空")
                return
            flags = {key: check.get_active() for key, check in checks.items()}
            info = info_entry.get_text().strip() or None
            try:
                tag_id = operations.find_or_create_tag(name, info=info, **flags)
            except Exception as exc:
                self._error(str(exc))
                return
            self._invalidate_search_cache()
            win.close()
            if on_created is not None:
                on_created(tag_id, name)

        cancel.connect("clicked", lambda _b: win.close())
        create.connect("clicked", lambda _b: commit())
        win.present()

    def _add_dialog(self, tab: str = "tag", mode: int = 0) -> None:
        win = Gtk.Window(transient_for=self, modal=True, title="添加")
        win.set_default_size(880, 520)
        header = Gtk.HeaderBar()
        win.set_titlebar(header)
        stack = Gtk.Stack()
        stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        switcher = Gtk.StackSwitcher(stack=stack)
        header.set_title_widget(switcher)
        close_btn = Gtk.Button(label="关闭")
        header.pack_end(close_btn)
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        outer.set_margin_top(12); outer.set_margin_bottom(12)
        outer.set_margin_start(14); outer.set_margin_end(14)

        # 标签页
        tag_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        tag_name = Gtk.Entry(placeholder_text="标签名")
        tag_info = Gtk.Entry(placeholder_text="备注（可选）")
        tag_flags = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        tag_checks = {}
        for key, label in (
            ("transitive", "可传递"), ("reflexive", "自反"),
            ("is_symmetric", "对称"),
        ):
            check = Gtk.CheckButton(label=label)
            tag_checks[key] = check
            tag_flags.append(check)
        tag_btn = Gtk.Button(label="新建标签")
        tag_btn.add_css_class("suggested-action")
        tag_btn.set_halign(Gtk.Align.END)
        tag_page.append(Gtk.Label(label="标签名", xalign=0)); tag_page.append(tag_name)
        tag_page.append(Gtk.Label(label="备注", xalign=0)); tag_page.append(tag_info)
        tag_page.append(Gtk.Label(label="作为关系时", xalign=0)); tag_page.append(tag_flags)
        tag_page.append(tag_btn)
        stack.add_titled(tag_page, "tag", "标签")

        def create_tag_inline() -> None:
            name = tag_name.get_text().strip()
            if not name:
                self._error("标签名不能为空")
                return
            flags = {key: check.get_active() for key, check in tag_checks.items()}
            info = tag_info.get_text().strip() or None
            try:
                tag_id = operations.find_or_create_tag(name, info=info, **flags)
            except Exception as exc:
                self._error(str(exc))
                return
            self._invalidate_search_cache()
            self.status.set_text(f"已新建标签「{name}」")
            win.close()

        tag_btn.connect("clicked", lambda _b: create_tag_inline())

        # 关系页
        rel_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        modes = Gtk.DropDown.new_from_strings([
            "文件 · 标签",
            "文件 → 文件 · 标签",
            "标签 → 标签 · 标签",
        ])
        forms = Gtk.Stack()
        forms.set_transition_type(Gtk.StackTransitionType.CROSSFADE)

        file_tag_page = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        file_tag_page.set_valign(Gtk.Align.START)
        ft_file = self._candidate_entry("file", "文件")
        ft_tag = self._candidate_entry("tag", "标签")
        file_tag_page.append(ft_file)
        file_tag_page.append(Gtk.Label(label="·"))
        file_tag_page.append(ft_tag)
        forms.add_titled(file_tag_page, "file_tag", "文件 · 标签")

        ff_page = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        ff_page.set_valign(Gtk.Align.START)
        ff_tag = self._candidate_entry("tag", "关系标签")
        ff_src = self._candidate_entry("file", "文件 A")
        ff_dst = self._candidate_entry("file", "文件 B")
        for fld in (ff_tag, ff_src, ff_dst):
            fld.set_hexpand(True)
        for fld in (ff_src, ff_dst):
            fld._entry_row.add_css_class("triple-frame")
        ff_arrow = Gtk.Label(label="→")
        ff_arrow.add_css_class("title-2")
        ff_arrow.set_valign(Gtk.Align.CENTER)
        ff_page.append(ff_tag)
        ff_page.append(Gtk.Label(label=":"))
        ff_page.append(ff_src)
        ff_page.append(ff_arrow)
        ff_page.append(ff_dst)
        forms.add_titled(ff_page, "file_file_tag", "文件 → 文件 · 标签")

        tt_page = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        tt_page.set_valign(Gtk.Align.START)
        tt_tag = self._candidate_entry("tag", "关系标签")
        tt_src = self._candidate_entry("tag", "标签 A")
        tt_dst = self._candidate_entry("tag", "标签 B")
        for fld in (tt_tag, tt_src, tt_dst):
            fld.set_hexpand(True)
        for fld in (tt_src, tt_dst):
            fld._entry_row.add_css_class("triple-frame")
        tt_arrow = Gtk.Label(label="→")
        tt_arrow.add_css_class("title-2")
        tt_arrow.set_valign(Gtk.Align.CENTER)
        tt_page.append(tt_tag)
        tt_page.append(Gtk.Label(label=":"))
        tt_page.append(tt_src)
        tt_page.append(tt_arrow)
        tt_page.append(tt_dst)
        forms.add_titled(tt_page, "tag_tag_tag", "标签 → 标签 · 标签")
        self._link_relation_fields(ff_src, ff_dst)
        self._link_relation_fields(tt_src, tt_dst)

        # 简化：直接监听 changed 更新箭头
        def arrow_updater(tag_entry: Gtk.Entry, arrow: Gtk.Label):
            def update(*_args) -> None:
                sel = getattr(tag_entry, "_sel", None)
                if not sel:
                    arrow.set_text("→")
                    return
                try:
                    with db.connect() as conn:
                        flags = actions.relation_flags(conn, int(sel[0]))
                except Exception:
                    flags = None
                arrow.set_text("↔" if (flags and flags.get("is_symmetric")) else "→")
            tag_entry._entry.connect("changed", update)
            return update

        arrow_updater(ff_tag, ff_arrow)
        arrow_updater(tt_tag, tt_arrow)

        rel_page.append(modes)
        rel_page.append(forms)
        relation_hint = Gtk.Label(
            label="文件 → 文件、标签 → 标签的源和目标不能相同；候选不会列出已选的一端。",
            xalign=0,
        )
        relation_hint.add_css_class("dim-label")
        rel_page.append(relation_hint)
        rel_btn = Gtk.Button(label="添加关系")
        rel_btn.add_css_class("suggested-action")
        rel_btn.set_halign(Gtk.Align.END)
        rel_page.append(rel_btn)
        stack.add_titled(rel_page, "relation", "关系")
        outer.append(stack)
        win.set_child(outer)

        def switch_mode(*_args) -> None:
            forms.set_visible_child_name([
                "file_tag", "file_file_tag", "tag_tag_tag",
            ][modes.get_selected()])
        modes.connect("notify::selected", switch_mode)

        def add_relation() -> None:
            mode = modes.get_selected()
            try:
                if mode == 0:
                    file_id = self._pick_file(ft_file)
                    tag_id = self._tag_or_prompt(ft_tag)
                    if tag_id is None:
                        return
                elif mode == 1:
                    src = self._pick_file(ff_src)
                    dst = self._pick_file(ff_dst)
                    rel = self._tag_or_prompt(ff_tag)
                    if rel is None:
                        return
                else:
                    src = self._tag_or_prompt(tt_src)
                    if src is None:
                        return
                    dst = self._tag_or_prompt(tt_dst)
                    if dst is None:
                        return
                    rel = self._tag_or_prompt(tt_tag)
                    if rel is None:
                        return
            except actions.ActionError as exc:
                self._error(str(exc))
                return
            try:
                if mode == 0:
                    operations.add_file_tag(file_id, tag_id)
                    text = "已添加文件-标签挂接"
                elif mode == 1:
                    operations.add_file_relation(src, dst, rel)
                    text = "已添加文件-文件关系"
                else:
                    operations.add_tag_relation(src, dst, rel)
                    text = "已添加标签-标签关系"
            except actions.ActionError as exc:
                self._error(str(exc))
                return
            except Exception as exc:
                self._error(str(exc))
                return
            self._invalidate_search_cache()
            self.status.set_text(text)
            win.close()

        rel_btn.connect("clicked", lambda _b: add_relation())
        close_btn.connect("clicked", lambda _b: win.close())
        def bind_arrow(tag_entry: Gtk.Entry, arrow: Gtk.Label) -> None:
            def update(*_args) -> None:
                sel = getattr(tag_entry, "_sel", None)
                if not sel:
                    arrow.set_text("→")
                    return
                try:
                    with db.connect() as conn:
                        flags = actions.relation_flags(conn, int(sel[0]))
                except Exception:
                    flags = None
                symmetric = bool(flags and flags.get("is_symmetric"))
                arrow.set_text("↔" if symmetric else "→")

            tag_entry._entry.connect("changed", update)

        bind_arrow(ff_tag, ff_arrow)
        bind_arrow(tt_tag, tt_arrow)

        switch_mode()
        if mode:
            modes.set_selected(mode)
            switch_mode()
        stack.set_visible_child_name(tab)
        win.present()
        self._add_widgets = {
            "win": win, "mode": modes, "stack": stack, "forms": forms,
            "ft_file": ft_file, "ft_tag": ft_tag,
            "ff_src": ff_src, "ff_dst": ff_dst, "ff_tag": ff_tag,
            "tt_src": tt_src, "tt_dst": tt_dst, "tt_tag": tt_tag,
            "ff_arrow": ff_arrow, "tt_arrow": tt_arrow,
            "add": rel_btn,
        }
        return win

    def _new_relation_target(
        self, kind: str, field, self_id: int, *, source_kind: str | None = None
    ) -> None:
        """Create a tag/file without leaving the quick relation dialog."""
        if kind == "tag":
            self._tag_create_dialog(
                on_created=lambda tag_id, name: self._select_candidate(
                    field, tag_id, name
                ),
            )
            return
        base = service.DEFAULT_DIR
        if source_kind == "file":
            try:
                with db.connect() as conn:
                    data = service.file_page(conn, int(self_id))
                if data is not None:
                    file_row = data["file"]
                    base = (Path(file_row["root_key"]) / file_row["rel_path"]).parent
            except Exception as exc:
                diagnostics.report_exception(
                    "DialogsMixin._new_relation_target", exc, level="warning"
                )
        self._form(
            "新建文件",
            [("文件名", "")],
            lambda values: self._create_file(
                base,
                values["文件名"],
                on_created=lambda file_id, name: self._select_candidate(
                    field, file_id, name
                ),
            ),
        )

    def _quick_relation_dialog(
        self,
        kind: str,
        self_id: int,
        *,
        outgoing: bool,
        source_kind: str | None = None,
    ) -> None:
        noun = "文件" if kind == "file" else "标签"
        direction = "出边" if outgoing else "入边"
        win = Gtk.Window(transient_for=self, modal=True, title=f"添加{direction}关系")
        win.set_default_size(460, -1)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(14); box.set_margin_bottom(14)
        box.set_margin_start(14); box.set_margin_end(14)
        box.append(
            Gtk.Label(
                label=f"为当前{noun}添加一条{direction}关系",
                xalign=0,
            )
        )
        rel = self._candidate_entry("tag", "关系标签")
        target = self._candidate_entry(kind, f"目标{noun}")
        source_kind = source_kind or kind
        if source_kind == kind:
            self._exclude_candidate(target, self_id)
        box.append(Gtk.Label(label="关系标签", xalign=0))
        box.append(rel)
        box.append(Gtk.Label(label=f"目标{noun}", xalign=0))
        target_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        target.set_hexpand(True)
        new_target = Gtk.Button(label=f"新建{noun}")
        new_target.set_tooltip_text(f"新建{noun}并作为本次关系的目标")
        new_target.connect(
            "clicked",
            lambda _b: self._new_relation_target(
                kind, target, self_id, source_kind=source_kind
            ),
        )
        target_row.append(target)
        target_row.append(new_target)
        box.append(target_row)
        self_exclusion = "；目标不能与当前实体相同" if source_kind == kind else ""
        hint = Gtk.Label(
            label=(
                f"关系标签可输入新名称；目标必须从{noun}候选中选择，"
                f"也可点「新建{noun}」直接创建{self_exclusion}。"
            ),
            xalign=0,
        )
        hint.add_css_class("dim-label")
        box.append(hint)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label="取消")
        cancel.connect("clicked", lambda _b: win.close())
        add = Gtk.Button(label="添加关系")
        add.add_css_class("suggested-action")
        buttons.append(cancel)
        buttons.append(add)
        box.append(buttons)
        win.set_child(box)

        def submit(*_args) -> None:
            try:
                rel_id = self._tag_or_prompt(rel)
                if rel_id is None:
                    return
                target_id = (
                    self._pick_file(target) if kind == "file" else self._pick_tag(target)
                )
                src, dst = (
                    (int(self_id), int(target_id))
                    if outgoing
                    else (int(target_id), int(self_id))
                )
                if kind == "file":
                    operations.add_file_relation(src, dst, rel_id)
                else:
                    operations.add_tag_relation(src, dst, rel_id)
            except actions.ActionError as exc:
                self._error(str(exc))
                return
            except Exception as exc:
                self._error(str(exc))
                return
            win.close()
            self._invalidate_search_cache()
            self.status.set_text(f"已添加{direction}关系")
            self._refresh_right_detail()

        add.connect("clicked", submit)
        win.present()

    def _relation_instance_dialog(self, kind: str, rel_id: int) -> None:
        noun = "文件" if kind == "file" else "标签"
        rel_name = f"#{rel_id}"
        try:
            with db.connect() as conn:
                row = db.one(
                    conn,
                    "select tag_name from category.tag where tag_id = %s",
                    (int(rel_id),),
                )
            if row is not None:
                rel_name = row["tag_name"]
        except Exception as exc:
            diagnostics.report_exception(
                "DialogsMixin._relation_instance_dialog", exc, level="warning"
            )
        win = Gtk.Window(transient_for=self, modal=True, title="添加关系")
        win.set_default_size(500, -1)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(14); box.set_margin_bottom(14)
        box.set_margin_start(14); box.set_margin_end(14)
        box.append(Gtk.Label(label=f"关系标签：{rel_name}", xalign=0))
        box.append(Gtk.Label(label=f"源{noun}", xalign=0))
        src_field = self._candidate_entry(kind, f"源{noun}")
        box.append(src_field)
        box.append(Gtk.Label(label="→", xalign=0))
        dst_field = self._candidate_entry(kind, f"目标{noun}")
        box.append(dst_field)
        self._link_relation_fields(src_field, dst_field)
        hint = Gtk.Label(label=f"源和目标都必须从{noun}候选中选择，且不能相同。", xalign=0)
        hint.add_css_class("dim-label")
        box.append(hint)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label="取消")
        cancel.connect("clicked", lambda _b: win.close())
        add = Gtk.Button(label="添加关系")
        add.add_css_class("suggested-action")
        buttons.append(cancel)
        buttons.append(add)
        box.append(buttons)
        win.set_child(box)

        def submit(*_args) -> None:
            try:
                src = (
                    self._pick_file(src_field) if kind == "file"
                    else self._pick_tag(src_field)
                )
                dst = (
                    self._pick_file(dst_field) if kind == "file"
                    else self._pick_tag(dst_field)
                )
                if kind == "file":
                    operations.add_file_relation(src, dst, int(rel_id))
                else:
                    operations.add_tag_relation(src, dst, int(rel_id))
            except actions.ActionError as exc:
                self._error(str(exc))
                return
            except Exception as exc:
                self._error(str(exc))
                return
            win.close()
            self._invalidate_search_cache()
            self.status.set_text(f"已添加关系：{rel_name}")
            self._refresh_right_detail()

        add.connect("clicked", submit)
        win.present()

    def _confirm(self, title: str, message: str, on_yes, yes: str = "删除") -> None:
        win = Gtk.Window(transient_for=self, modal=True, title=title)
        win.set_default_size(400, -1)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(14); box.set_margin_bottom(14)
        box.set_margin_start(14); box.set_margin_end(14)
        label = Gtk.Label(label=message, xalign=0, wrap=True)
        box.append(label)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label="取消")
        cancel.connect("clicked", lambda _b: win.close())
        ok = Gtk.Button(label=yes)
        ok.add_css_class("destructive-action")
        def submit(_b=None):
            win.close()
            on_yes()
        ok.connect("clicked", submit)
        buttons.append(cancel)
        buttons.append(ok)
        box.append(buttons)
        win.set_child(box)
        win.present()

    def _error(self, message: str) -> None:
        win = Gtk.Window(transient_for=self, modal=True, title="出错了")
        win.set_default_size(420, -1)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(14); box.set_margin_bottom(14)
        box.set_margin_start(14); box.set_margin_end(14)
        label = Gtk.Label(label=message, xalign=0, wrap=True)
        label.set_selectable(True)
        box.append(label)
        close = Gtk.Button(label="关闭")
        close.set_halign(Gtk.Align.END)
        close.connect("clicked", lambda _b: win.close())
        box.append(close)
        win.set_child(box)
        win.present()

    # -- 设置 ---------------------------------------------------------
