"""Application settings page.

The settings UI lives in its own mixin so the main window module can stay
focused on navigation and document tabs.  Methods use ``self`` exactly as
they did on :class:`category_app.app.Window`.
"""

from __future__ import annotations

import copy
import threading
from pathlib import Path
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, GLib, GObject, Gtk, Pango  # noqa: E402

from . import (  # noqa: E402
    backup as backup_mod,
    config as cfg,
    db,
    mask as mask_mod,
    history,
    operations,
    semantic,
    service,
)
from .search_model import SearchTree  # noqa: E402
from . import diagnostics, editor_input, theme

_DEFAULT_GRAPH_HIGHLIGHT = "#8b5cf6"
_GRAPH_COLOR_PALETTE = ("#8b5cf6", "#0891b2", "#ea580c", "#16a34a", "#db2777")
_SEMANTIC_BACKENDS = (
    ("local", "本地 fastembed"),
    ("remote", "远程 API（OpenAI 兼容）"),
)
_SEMANTIC_MODEL_PRESETS = (
    "bge-small-zh-v1.5",
    "Qwen/Qwen3-Embedding-0.6B",
    "Qwen/Qwen3-Embedding-0.6B-Q",
    "intfloat/multilingual-e5-large",
    "jinaai/jina-embeddings-v3",
)


class SettingsPageMixin:
    @staticmethod
    def _graph_color_rgba(value: str) -> Gdk.RGBA:
        rgba = Gdk.RGBA()
        if not rgba.parse(value or _DEFAULT_GRAPH_HIGHLIGHT):
            rgba.parse(_DEFAULT_GRAPH_HIGHLIGHT)
        return rgba

    @staticmethod
    def _graph_color_hex(rgba: Gdk.RGBA) -> str:
        return "#{:02x}{:02x}{:02x}".format(
            round(max(0.0, min(1.0, rgba.red)) * 255),
            round(max(0.0, min(1.0, rgba.green)) * 255),
            round(max(0.0, min(1.0, rgba.blue)) * 255),
        )

    def _settings(self) -> None:
        for index, tab in enumerate(self.workspace.tabs):
            if tab["key"] == "settings":
                self._switch_tab(index)
                return
        page = self._settings_page()
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_child(page)
        self._new_tab("设置", "settings", scroller, on_refresh=self._reload_settings_tab)
        # Focusing the first spin button can make GtkScrolledWindow show a
        # scrolled position that hides the Cancel/Save row.
        GLib.idle_add(lambda: (scroller.get_vadjustment().set_value(0.0), False)[1])

    def _reload_settings_tab(self) -> None:
        for index, tab in enumerate(self.workspace.tabs):
            if tab["key"] != "settings":
                continue
            page = self._settings_page()
            scroller = Gtk.ScrolledWindow()
            scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            scroller.set_child(page)
            self._replace_current(
                "设置",
                "settings",
                scroller,
                record=False,
                on_refresh=self._reload_settings_tab,
            )
            self.status.set_text("已刷新设置")
            return

    def _settings_page(self) -> Gtk.Widget:
        draft = copy.deepcopy(self.config)
        self._settings_draft = draft
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(14); box.set_margin_bottom(14)
        box.set_margin_start(14); box.set_margin_end(14)
        box.set_hexpand(True)
        box.set_valign(Gtk.Align.START)

        appearance_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        appearance_box.set_margin_top(6)
        theme_buttons: dict[str, Gtk.ToggleButton] = {}
        theme_choices = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        theme_choices.add_css_class("appearance-choice-row")
        theme_choices.set_homogeneous(True)
        first_theme_button: Gtk.ToggleButton | None = None
        for mode in theme.THEME_MODES:
            button = Gtk.ToggleButton(label=theme.THEME_LABELS[mode])
            button.set_tooltip_text(f"界面主题：{theme.THEME_LABELS[mode]}")
            if first_theme_button is None:
                first_theme_button = button
            else:
                button.set_group(first_theme_button)
            button.set_active(draft.theme == mode)
            theme_buttons[mode] = button
            theme_choices.append(button)
        theme_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        theme_row.append(Gtk.Label(label="主题", xalign=0))
        theme_row.append(theme_choices)
        appearance_box.append(theme_row)
        appearance_hint = Gtk.Label(
            label="跟随系统时读取桌面偏好；保存后立即切换界面、预览与插件。",
            xalign=0,
        )
        appearance_hint.set_tooltip_text(
            "跟随系统会读取桌面当前的明暗偏好；保存后立即切换主界面、"
            "预览、关系图与插件。"
        )
        appearance_hint.add_css_class("dim-label")
        appearance_hint.add_css_class("settings-hint")
        appearance_box.append(appearance_hint)

        def selected_theme_mode() -> str:
            for mode, button in theme_buttons.items():
                if button.get_active():
                    return mode
            return draft.theme

        backend_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        backend_row.append(Gtk.Label(label="语义搜索后端", xalign=0))
        backend_dropdown = Gtk.DropDown.new_from_strings(
            [label for _backend, label in _SEMANTIC_BACKENDS]
        )
        backend_ids = [backend for backend, _label in _SEMANTIC_BACKENDS]
        current_backend = str(draft.semantic.get("backend") or "local")
        backend_dropdown.set_selected(
            backend_ids.index(current_backend) if current_backend in backend_ids else 0
        )
        backend_row.append(backend_dropdown)
        box.append(backend_row)

        model_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        model_row.append(Gtk.Label(label="嵌入模型", xalign=0))
        model_entry = Gtk.Entry()
        model_entry.set_hexpand(True)
        model_entry.set_text(str(draft.semantic.get("model") or "bge-small-zh-v1.5"))
        model_row.append(model_entry)
        preset_button = Gtk.MenuButton(icon_name="pan-down-symbolic")
        preset_button.add_css_class("flat")
        preset_button.set_tooltip_text("模型预设")
        preset_button.set_can_focus(False)
        preset_pop = Gtk.Popover()
        preset_menu = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        preset_menu.set_margin_top(6)
        preset_menu.set_margin_bottom(6)
        preset_menu.set_margin_start(6)
        preset_menu.set_margin_end(6)
        for preset in _SEMANTIC_MODEL_PRESETS:
            button = Gtk.Button(label=preset)
            button.add_css_class("flat")
            button.set_halign(Gtk.Align.FILL)
            button.connect(
                "clicked",
                lambda _button, value=preset, pop=preset_pop: (
                    pop.popdown(),
                    model_entry.set_text(value),
                ),
            )
            preset_menu.append(button)
        preset_pop.set_child(preset_menu)
        preset_button.set_popover(preset_pop)
        model_row.append(preset_button)
        box.append(model_row)

        api_base_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        api_base_row.append(Gtk.Label(label="API 地址", xalign=0))
        api_base_entry = Gtk.Entry()
        api_base_entry.set_hexpand(True)
        api_base_entry.set_text(str(draft.semantic.get("api_base") or ""))
        api_base_row.append(api_base_entry)
        box.append(api_base_row)

        api_key_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        api_key_row.append(Gtk.Label(label="API key", xalign=0))
        api_key_entry = Gtk.PasswordEntry()
        api_key_entry.set_show_peek_icon(True)
        api_key_entry.set_hexpand(True)
        api_key_entry.set_text(str(draft.semantic.get("api_key") or ""))
        api_key_row.append(api_key_entry)
        box.append(api_key_row)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row.append(Gtk.Label(label="语义搜索 top k", xalign=0))
        spin = Gtk.SpinButton.new_with_range(5, 30, 1)
        spin.set_value(draft.top_k)
        row.append(spin)
        box.append(row)

        srow = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        srow.append(Gtk.Label(label="启用语义搜索", xalign=0))
        switch = Gtk.Switch()
        switch.set_active(bool(draft.semantic.get("enabled")))
        switch.set_halign(Gtk.Align.START)
        srow.append(switch)
        box.append(srow)

        drow = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        download = Gtk.CheckButton(label="模型缺失时允许联网下载")
        download.set_active(bool(draft.semantic.get("allow_download")))
        download.set_tooltip_text(
            "关闭时只使用已缓存的 fastembed 模型，缺失会立即报错，不会卡在联网重试"
        )
        drow.append(download)
        box.append(drow)

        status_label = Gtk.Label(xalign=0)
        status_label.add_css_class("dim-label")
        status_label.set_wrap(True)
        box.append(status_label)

        def selected_backend() -> str:
            index = int(backend_dropdown.get_selected())
            return backend_ids[index] if 0 <= index < len(backend_ids) else backend_ids[0]

        def refresh_semantic_status(*_args):
            preview = dict(draft.semantic)
            preview["enabled"] = switch.get_active()
            preview["backend"] = selected_backend()
            preview["model"] = model_entry.get_text().strip() or "bge-small-zh-v1.5"
            preview["api_base"] = api_base_entry.get_text().strip()
            preview["allow_download"] = download.get_active()
            st = semantic.status(preview)
            status_label.set_text(
                "语义搜索可用" if st["available"] else "语义搜索不可用：" + st["reason"]
            )

        def sync_backend_fields(*_args) -> None:
            remote = selected_backend() == "remote"
            api_base_row.set_visible(remote)
            api_key_row.set_visible(remote)
            drow.set_visible(not remote)
            refresh_semantic_status()

        backend_dropdown.connect("notify::selected", sync_backend_fields)
        switch.connect("notify::active", refresh_semantic_status)
        model_entry.connect("changed", refresh_semantic_status)
        api_base_entry.connect("changed", refresh_semantic_status)
        sync_backend_fields()

        box.append(Gtk.Separator())

        editor_head = Gtk.Label(label="编辑器", xalign=0)
        editor_head.add_css_class("heading")
        box.append(editor_head)

        vrow = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        vrow.append(Gtk.Label(label="Vim 模式", xalign=0))
        vim_switch = Gtk.Switch()
        vim_switch.set_active(bool(draft.vim_mode))
        vim_switch.set_halign(Gtk.Align.START)
        vrow.append(vim_switch)
        box.append(vrow)

        crow = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        crow.append(Gtk.Label(label="Vim 系统剪贴板", xalign=0))
        clipboard_switch = Gtk.Switch()
        clipboard_switch.set_active(bool(draft.vim_clipboard))
        clipboard_switch.set_halign(Gtk.Align.START)
        clipboard_switch.set_tooltip_text("Vim 的复制/删除/粘贴使用系统剪贴板")
        crow.append(clipboard_switch)
        box.append(crow)

        format_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        format_row.append(Gtk.Label(label="新建文件默认格式", xalign=0))
        format_entry = Gtk.Entry()
        format_entry.set_text(draft.new_file_format)
        format_entry.set_width_chars(12)
        format_entry.set_tooltip_text("不含点；例如 md、txt、markdown、multae")
        format_row.append(format_entry)
        format_hint = Gtk.Label(label="无后缀时自动追加；multae 会创建空容器", xalign=0)
        format_hint.add_css_class("dim-label")
        format_row.append(format_hint)
        box.append(format_row)

        font_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        font_row.append(Gtk.Label(label="界面与预览字体大小", xalign=0))
        font_spin = Gtk.SpinButton.new_with_range(cfg.FONT_SIZE_MIN, cfg.FONT_SIZE_MAX, 1)
        font_spin.set_value(draft.font_size)
        font_spin.set_tooltip_text("同时作用于界面和 Markdown 渲染预览；Ctrl++ / Ctrl+- 可随时调整")
        font_row.append(font_spin)
        font_row.append(Gtk.Label(label="pt", xalign=0))
        box.append(font_row)

        mask_head = Gtk.Label(label="Mask 模式", xalign=0)
        mask_head.add_css_class("heading")
        box.append(mask_head)
        mask_default_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        mask_default_row.append(Gtk.Label(label="新标签页默认开启", xalign=0))
        mask_default_switch = Gtk.Switch()
        mask_default_switch.set_active(draft.mask_default_enabled)
        mask_default_switch.set_halign(Gtk.Align.START)
        mask_default_switch.set_tooltip_text(
            "只决定新打开的标签页；每个标签页打开后保留自己的开关状态"
        )
        mask_default_row.append(mask_default_switch)
        box.append(mask_default_row)

        mask_color_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        mask_color_row.append(Gtk.Label(label="色块颜色", xalign=0))
        mask_color_button = Gtk.ColorButton()
        mask_color_button.set_rgba(self._graph_color_rgba(draft.mask_color))
        mask_color_button.set_use_alpha(False)
        mask_color_button.set_tooltip_text("遮罩使用不透明纯色；建议接近编辑器背景")
        mask_color_row.append(mask_color_button)
        box.append(mask_color_row)

        mask_mode_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        mask_mode_row.append(Gtk.Label(label="窗口方向", xalign=0))
        mask_mode_labels = [
            mask_mod.MASK_MODE_LABELS[mode] for mode in mask_mod.MASK_MODES
        ]
        mask_mode = Gtk.DropDown.new_from_strings(mask_mode_labels)
        try:
            mask_mode.set_selected(mask_mod.MASK_MODES.index(draft.mask_mode))
        except ValueError:
            mask_mode.set_selected(0)
        mask_mode.set_tooltip_text("向上、向下或围绕光标居中")
        mask_mode_row.append(mask_mode)
        box.append(mask_mode_row)

        mask_window_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        mask_window_row.append(Gtk.Label(label="窗口大小", xalign=0))
        mask_window_spin = Gtk.SpinButton.new_with_range(
            mask_mod.MASK_WINDOW_MIN, mask_mod.MASK_WINDOW_MAX, 1
        )
        mask_window_spin.set_value(draft.mask_window)
        mask_window_spin.set_tooltip_text(
            "光标行之外保留的行数；居中模式向两侧各扩展一半"
        )
        mask_window_row.append(mask_window_spin)
        mask_window_row.append(Gtk.Label(label="行", xalign=0))
        box.append(mask_window_row)
        mask_hint = Gtk.Label(
            label="遮罩只改变显示，不会修改正文；光标行始终在窗口内。",
            xalign=0,
        )
        mask_hint.add_css_class("dim-label")
        mask_hint.set_wrap(True)
        box.append(mask_hint)

        quick_head = Gtk.Label(label="快捷输入", xalign=0)
        quick_head.add_css_class("heading")
        box.append(quick_head)

        quick_enabled_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        quick_enabled_row.append(Gtk.Label(label="启用快捷输入", xalign=0))
        quick_input_switch = Gtk.Switch()
        quick_input_switch.set_active(bool(draft.quick_input_enabled))
        quick_input_switch.set_halign(Gtk.Align.START)
        quick_enabled_row.append(quick_input_switch)
        box.append(quick_enabled_row)

        quick_key_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        quick_key_row.append(Gtk.Label(label="候选确认键", xalign=0))
        quick_key_entry = Gtk.Entry()
        quick_key_entry.set_text(draft.quick_input_key)
        quick_key_entry.set_width_chars(16)
        quick_key_entry.set_tooltip_text(
            "默认 Tab；支持 Ctrl+J、<Control>j 等组合键。候选存在时该键不会插入字面输入"
        )
        quick_key_row.append(quick_key_entry)
        quick_key_row.append(Gtk.Label(label="默认 Tab", xalign=0))
        box.append(quick_key_row)

        quick_hint = Gtk.Label(
            label="输入缩写时显示候选；确认后原子替换。候选存在时确认键会被消费。",
            xalign=0,
        )
        quick_hint.add_css_class("dim-label")
        quick_hint.set_wrap(True)
        box.append(quick_hint)

        quick_rows_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        quick_rows: list[tuple[Gtk.Box, Gtk.Entry, Gtk.Entry]] = []

        def add_quick_row(source: str = "", target: str = "") -> None:
            row_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            row_box.append(Gtk.Label(label="缩写", xalign=0))
            source_entry = Gtk.Entry()
            source_entry.set_width_chars(14)
            source_entry.set_text(source)
            source_entry.set_placeholder_text("例如 sig")
            row_box.append(source_entry)
            arrow = Gtk.Label(label="→", xalign=0)
            row_box.append(arrow)
            target_entry = Gtk.Entry()
            target_entry.set_hexpand(True)
            target_entry.set_text(target)
            target_entry.set_placeholder_text("展开后的文本")
            row_box.append(target_entry)
            remove = Gtk.Button(label="删除")
            remove.add_css_class("flat")
            remove.set_tooltip_text("移除这一条快捷输入")
            row_box.append(remove)
            quick_rows_box.append(row_box)
            entry_pair = (row_box, source_entry, target_entry)
            quick_rows.append(entry_pair)

            def remove_row(_button, pair=entry_pair) -> None:
                box_widget, _source, _target = pair
                parent = box_widget.get_parent()
                if parent is not None:
                    parent.remove(box_widget)
                try:
                    quick_rows.remove(pair)
                except ValueError:
                    pass

            remove.connect("clicked", remove_row)

        for quick_item in draft.quick_input_items:
            add_quick_row(
                str(quick_item.get("from", "")), str(quick_item.get("to", ""))
            )
        box.append(quick_rows_box)
        add_quick_row_button = Gtk.Button(label="添加快捷输入")
        add_quick_row_button.set_halign(Gtk.Align.START)
        add_quick_row_button.connect("clicked", lambda _b: add_quick_row())
        box.append(add_quick_row_button)

        pair_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        pair_row.append(Gtk.Label(label="自动补全引号与括号", xalign=0))
        auto_pair_switch = Gtk.Switch()
        auto_pair_switch.set_active(bool(draft.auto_pair_enabled))
        auto_pair_switch.set_halign(Gtk.Align.START)
        auto_pair_switch.set_tooltip_text(
            "输入引号或左括号时自动补全并配对；输入闭合符号时跳过已存在的字符"
        )
        pair_row.append(auto_pair_switch)
        box.append(pair_row)

        recent_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        recent_row.append(Gtk.Label(label="最近输入高亮", xalign=0))
        recent_count = Gtk.SpinButton.new_with_range(0, 50, 1)
        recent_count.set_value(
            int(draft.data.get("multae", {}).get("recent_highlight_count", 5))
        )
        recent_count.set_tooltip_text("保留最近输入高亮的段数；0 表示关闭")
        recent_row.append(recent_count)
        recent_row.append(Gtk.Label(label="段", xalign=0))
        recent_mode = Gtk.DropDown.new_from_strings(["定时消失", "持续高亮"])
        recent_mode.set_selected(
            1
            if draft.data.get("multae", {}).get("recent_highlight_mode")
            == "persistent"
            else 0
        )
        recent_mode.set_tooltip_text("定时消失：约 1.2 秒后淡出；持续高亮：保留到超出段数")
        recent_row.append(recent_mode)
        box.append(recent_row)

        hist_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        hist_row.append(Gtk.Label(label="保留最近版本", xalign=0))
        hist_versions = Gtk.SpinButton.new_with_range(3, 100, 1)
        hist_versions.set_value(draft.history_max_versions)
        hist_row.append(hist_versions)
        hist_row.append(Gtk.Label(label="个；保留天数", xalign=0))
        hist_days = Gtk.SpinButton.new_with_range(2, 365, 1)
        hist_days.set_value(draft.history_max_days)
        hist_row.append(hist_days)
        box.append(hist_row)
        hist_hint = Gtk.Label(
            label="两个条件同时满足才保留；最新一份始终保留。仅在文件保存前记录旧版本。",
            xalign=0,
        )
        hist_hint.add_css_class("dim-label")
        hist_hint.set_wrap(True)
        box.append(hist_hint)

        multae_hist_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        multae_hist_row.append(Gtk.Label(label=".multae 历史快照", xalign=0))
        multae_versions = Gtk.SpinButton.new_with_range(1, 20, 1)
        multae_versions.set_value(draft.multae_history_versions)
        multae_versions.set_tooltip_text("每次保存前保留的旧 .multae 版本数")
        multae_hist_row.append(multae_versions)
        multae_hist_row.append(Gtk.Label(label="个；保留天数", xalign=0))
        multae_days = Gtk.SpinButton.new_with_range(1, 90, 1)
        multae_days.set_value(draft.multae_history_days)
        multae_hist_row.append(multae_days)
        box.append(multae_hist_row)
        multae_hist_hint = Gtk.Label(
            label="保存前用硬链接保留旧文件；在 Multae 工具栏「历史」里恢复。",
            xalign=0,
        )
        multae_hist_hint.add_css_class("dim-label")
        multae_hist_hint.set_wrap(True)
        box.append(multae_hist_hint)

        def clear_history(_button=None):
            self._confirm(
                "清空历史",
                "确定删除所有文件的历史快照和未保存草稿？此操作不可撤销。",
                self._clear_all_history,
                yes="清空",
            )

        hist_clear = Gtk.Button(label="清空全部历史…")
        hist_clear.set_halign(Gtk.Align.START)
        hist_clear.connect("clicked", clear_history)
        box.append(hist_clear)

        box.append(Gtk.Separator())
        graph_head = Gtk.Label(label="关系图高亮颜色", xalign=0)
        graph_head.add_css_class("heading")
        box.append(graph_head)
        graph_hint = Gtk.Label(
            label=(
                "自动颜色按顺序用于连续的高亮操作；默认第一个为紫色。"
                "列表长度就是前 n 次自动颜色的数量，用完后会在右键高亮时"
                "打开颜色选择器。× 可删除，“添加颜色”可扩展。"
            ),
            xalign=0,
        )
        graph_hint.add_css_class("dim-label")
        graph_hint.set_wrap(True)
        graph_hint.set_max_width_chars(14)
        box.append(graph_hint)
        graph_colors_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.append(graph_colors_box)
        color_buttons: list[Gtk.ColorButton] = []

        def add_graph_color_row(value: str) -> Gtk.ColorButton:
            row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            label = Gtk.Label(label=f"自动颜色 {len(color_buttons) + 1}", xalign=0)
            row.append(label)
            controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            button = Gtk.ColorButton()
            button.set_use_alpha(False)
            button.set_halign(Gtk.Align.START)
            button.set_rgba(self._graph_color_rgba(value))
            controls.append(button)

            def remove_color(_b=None, target=row, target_button=button) -> None:
                if target_button in color_buttons:
                    color_buttons.remove(target_button)
                graph_colors_box.remove(target)

            remove = Gtk.Button(label="×")
            remove.add_css_class("flat")
            remove.set_tooltip_text("移除这个自动颜色")
            remove.connect("clicked", remove_color)
            controls.append(remove)
            row.append(controls)
            graph_colors_box.append(row)
            color_buttons.append(button)
            return button

        def rebuild_graph_colors(values: list[str]) -> None:
            color_buttons.clear()
            child = graph_colors_box.get_first_child()
            while child is not None:
                nxt = child.get_next_sibling()
                graph_colors_box.remove(child)
                child = nxt
            if not values:
                graph_colors_box.append(
                    Gtk.Label(label="暂无自动颜色；每次高亮都会询问颜色", xalign=0)
                )
                return
            for value in values:
                add_graph_color_row(value)

        rebuild_graph_colors(draft.graph_highlight_colors)

        def next_graph_color() -> str:
            used = {self._graph_color_hex(button.get_rgba()) for button in color_buttons}
            for candidate in _GRAPH_COLOR_PALETTE:
                if candidate not in used:
                    return candidate
            return _DEFAULT_GRAPH_HIGHLIGHT

        graph_add = Gtk.Button(label="添加颜色")
        graph_add.set_halign(Gtk.Align.START)
        graph_add.connect("clicked", lambda _b: add_graph_color_row(next_graph_color()))
        box.append(graph_add)

        box.append(Gtk.Separator())
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        actions.set_halign(Gtk.Align.END)
        box.append(actions)

        quick_head = Gtk.Label(
            label="快捷打开（单击文件直接进入；未配置的格式仍打开内容页）", xalign=0
        )
        quick_head.add_css_class("heading")
        box.append(quick_head)
        quick_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.append(quick_list)
        quick_add_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        quick_ext = Gtk.Entry(placeholder_text="扩展名或 MIME，如 md")
        quick_ext.set_hexpand(True)
        quick_target = Gtk.DropDown.new_from_strings(["Carpe", "Multae", "外部程序"])
        quick_add_row.append(quick_ext)
        quick_add_row.append(quick_target)
        quick_add = Gtk.Button(label="+ 添加快捷打开")
        quick_add.add_css_class("flat")
        quick_add_row.append(quick_add)
        box.append(quick_add_row)

        def rebuild_quick() -> None:
            child = quick_list.get_first_child()
            while child is not None:
                nxt = child.get_next_sibling()
                quick_list.remove(child)
                child = nxt
            entries = draft.data.get("quick_openers", [])
            if not entries:
                quick_list.append(self._dim("没有快捷打开项"))
                return
            for index, item in enumerate(entries):
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                target_label = {
                    "carpe": "Carpe",
                    "multae": "Multae",
                    "external": "外部程序",
                }.get(item.get("builtin"), "Carpe")
                label = Gtk.Label(
                    label=f"{item.get('mime', '')} → {target_label}",
                    xalign=0,
                )
                label.set_hexpand(True)
                row.append(label)
                remove = Gtk.Button(label="×")
                remove.add_css_class("flat")
                remove.set_tooltip_text("移除")
                remove.connect(
                    "clicked",
                    lambda _b, i=index: (draft.data["quick_openers"].pop(i), rebuild_quick()),
                )
                row.append(remove)
                quick_list.append(row)

        def add_quick(_b=None) -> None:
            raw = quick_ext.get_text().strip()
            if not raw:
                return
            try:
                key = cfg.normalize_opener_key(raw)
            except ValueError as exc:
                self._error(str(exc))
                return
            entries = draft.data.setdefault("quick_openers", [])
            if any(item.get("mime") == key for item in entries):
                self._error(f"已存在快捷打开项：{key}")
                return
            builtin = ("carpe", "multae", "external")[
                max(0, min(2, quick_target.get_selected()))
            ]
            entries.append({"mime": key, "builtin": builtin})
            quick_ext.set_text("")
            rebuild_quick()

        quick_add.connect("clicked", add_quick)
        quick_ext.connect("activate", lambda _e: add_quick())
        rebuild_quick()

        box.append(Gtk.Separator())

        head = Gtk.Label(
            label="opener（按 MIME 分组；展开后拖动 opener 调整优先级）", xalign=0
        )
        head.add_css_class("heading")
        box.append(head)

        add_mime = Gtk.Button(label="＋ 添加 MIME")
        add_mime.add_css_class("flat")
        add_mime.set_halign(Gtk.Align.START)
        add_mime.set_tooltip_text("先添加一个 MIME/扩展名，才能在其下添加 opener")
        add_mime.connect("clicked", lambda _b: open_editor(None))
        box.append(add_mime)

        listing = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.append(listing)

        expanded: dict[str, bool] = {
            key: True for key in draft.opener_keys()
        }

        def target_text(item: dict[str, Any]) -> str:
            return (
                item.get("label")
                or item.get("command")
                or item.get("app_id")
                or "系统默认"
            )

        def attach_drag(row: Gtk.Box, index: int, key: str) -> None:
            source = Gtk.DragSource.new()
            source.set_actions(Gdk.DragAction.MOVE)

            def prepare(_source, _x, _y):
                value = GObject.Value()
                value.init(GObject.TYPE_INT)
                value.set_int(index)
                return Gdk.ContentProvider.new_for_value(value)

            def begin(src, _drag):
                src.set_icon(Gtk.WidgetPaintable.new(row), 8, 8)

            source.connect("prepare", prepare)
            source.connect("drag-begin", begin)
            row.add_controller(source)

            target = Gtk.DropTarget.new(GObject.TYPE_INT, Gdk.DragAction.MOVE)

            def drop(_target, value, _x, y):
                try:
                    drag_index = int(value)
                except (TypeError, ValueError):
                    return False
                items = draft.data["openers"]
                if not (0 <= drag_index < len(items)) or not (0 <= index < len(items)):
                    return False
                if items[drag_index]["mime"] != key:
                    return False
                if drag_index == index:
                    return False
                after = y > max(1, row.get_height()) / 2
                if not self._reorder_opener_drop(
                    draft, key, drag_index, index, after
                ):
                    return False
                expanded[key] = True
                rebuild()
                return True

            target.connect("drop", drop)
            row.add_controller(target)

        def rebuild() -> None:
            child = listing.get_first_child()
            while child is not None:
                nxt = child.get_next_sibling()
                listing.remove(child)
                child = nxt
            for key in draft.opener_keys():
                rows = draft.openers_in_group(key)
                group = Gtk.Expander(label=f"{key}（{len(rows)}）")
                group.set_expanded(expanded.get(key, False))
                group.connect(
                    "notify::expanded",
                    lambda ex, _param, k=key: expanded.__setitem__(k, ex.get_expanded()),
                )
                body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
                body.set_margin_start(10)
                body.set_margin_top(2)
                for rank, (index, item) in enumerate(rows, 1):
                    row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                    row.add_css_class("opener-row")
                    rank_label = Gtk.Label(label=f"#{rank}")
                    rank_label.add_css_class("dim-label")
                    rank_label.set_size_request(24, -1)
                    row.append(rank_label)
                    handle = Gtk.Label(label="⠿")
                    handle.add_css_class("dim-label")
                    handle.set_tooltip_text("拖动调整该 MIME 内的优先级")
                    row.append(handle)
                    label = Gtk.Label(label=target_text(item), xalign=0)
                    label.set_hexpand(True)
                    label.set_ellipsize(Pango.EllipsizeMode.END)
                    row.append(label)
                    edit = Gtk.Button(label="编辑")
                    edit.add_css_class("flat")
                    edit.connect(
                        "clicked", lambda _b, i=index, k=key: open_editor(k, i)
                    )
                    remove = Gtk.Button(label="×")
                    remove.add_css_class("flat")
                    remove.set_tooltip_text("移除")
                    remove.connect(
                        "clicked",
                        lambda _b, i=index: (
                            draft.remove_opener_at(i) and rebuild()
                        ),
                    )
                    row.append(edit)
                    row.append(remove)
                    attach_drag(row, index, key)
                    body.append(row)
                plus = Gtk.Button(label="+")
                plus.add_css_class("flat")
                plus.add_css_class("opener-add")
                plus.set_hexpand(True)
                plus.set_size_request(-1, 24)
                plus.set_tooltip_text(f"为 {key} 添加 opener")
                plus.connect("clicked", lambda _b, k=key: open_editor(k))
                body.append(plus)
                group.set_child(body)
                listing.append(group)

        form_hint = Gtk.Label(
            label="先添加 MIME，再点分组末的 + 添加 opener；拖动行调整同一 MIME 内的优先级，× 移除。命令留空表示交给系统默认程序，可执行文件必须存在。",
            xalign=0,
        )
        form_hint.add_css_class("dim-label")
        form_hint.set_wrap(True)

        def open_editor(key: str | None, index: int | None = None) -> None:
            adding_key = key is None
            title = (
                "添加 MIME"
                if adding_key
                else ("编辑 opener" if index is not None else f"为 {key} 添加 opener")
            )
            win = Gtk.Window(transient_for=self, modal=True, title=title)
            win.set_default_size(460, -1)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            box.set_margin_top(12); box.set_margin_bottom(12)
            box.set_margin_start(12); box.set_margin_end(12)
            key_entry = None
            cmd_entry = None
            old: dict[str, Any] | None = None
            if adding_key:
                box.append(Gtk.Label(label="MIME 或扩展名", xalign=0))
                key_entry = Gtk.Entry(placeholder_text="如 text/markdown / md")
                box.append(key_entry)
            else:
                box.append(Gtk.Label(label=f"MIME/扩展名：{key}", xalign=0))
                cmd_entry = Gtk.Entry()
                if index is not None:
                    old = draft.data["openers"][index]
                    cmd_entry.set_text(old.get("command") or "")
                    if old.get("app_id"):
                        cmd_entry.set_placeholder_text(
                            f"应用：{old.get('label') or old.get('app_id')}（留空保留）"
                        )
                cmd_entry.set_placeholder_text(
                    cmd_entry.get_placeholder_text()
                    or "命令，如 evince %f（可留空）"
                )
                box.append(cmd_entry)
            status = Gtk.Label(xalign=0)
            status.add_css_class("error")
            status.set_wrap(True)
            box.append(status)
            buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            buttons.set_halign(Gtk.Align.END)
            cancel = Gtk.Button(label="取消")
            cancel.connect("clicked", lambda _b: win.close())
            save = Gtk.Button(label="确定")
            save.add_css_class("suggested-action")

            def submit(_b=None) -> None:
                try:
                    if adding_key:
                        assert key_entry is not None
                        new_key = cfg.normalize_opener_key(key_entry.get_text())
                        if new_key in draft.opener_keys():
                            raise ValueError("该 MIME/扩展名已存在")
                        draft.add_opener_group(new_key)
                        expanded[new_key] = True
                    else:
                        assert cmd_entry is not None
                        command = cfg.validate_opener_command(cmd_entry.get_text())
                        if index is None:
                            draft.add_opener(key, command)
                        else:
                            assert old is not None
                            keep_app = old.get("app_id") if command is None else None
                            draft.update_opener(
                                index,
                                key,
                                command,
                                label=old.get("label") if keep_app else None,
                                app_id=keep_app,
                            )
                except ValueError as exc:
                    status.set_text(str(exc))
                    return
                win.close()
                rebuild()

            save.connect("clicked", submit)
            for entry in (key_entry, cmd_entry):
                if entry is not None:
                    entry.connect("activate", submit)
            buttons.append(cancel)
            buttons.append(save)
            box.append(buttons)
            win.set_child(box)
            win.present()
            if key_entry is not None:
                key_entry.grab_focus()
            elif cmd_entry is not None:
                cmd_entry.grab_focus()

        box.append(form_hint)
        rebuild()

        shortcut_box, shortcut_entries = self._build_shortcut_settings(draft)

        cancel = Gtk.Button(label="取消")
        cancel.connect("clicked", lambda _b: self._close_settings_tab())
        save = Gtk.Button(label="保存")
        save.add_css_class("suggested-action")
        def do_save(_b=None):
            old_semantic_identity = semantic.index_identity(self.config)
            seen_shortcuts: dict[str, str] = {}
            for action, entry in shortcut_entries.items():
                normalized = self._normalize_shortcut_input(entry.get_text())
                if normalized is None:
                    self._error(
                        f"快捷键无效：{entry.get_text().strip()}；"
                        "示例：Ctrl+E、Ctrl+Shift+R 或 <Control>e"
                    )
                    return
                if normalized and normalized in seen_shortcuts:
                    self._error(
                        f"快捷键重复：{normalized} 同时用于"
                        f"{cfg.SHORTCUT_LABELS[seen_shortcuts[normalized]]}和"
                        f"{cfg.SHORTCUT_LABELS[action]}"
                    )
                    return
                if normalized:
                    seen_shortcuts[normalized] = action
                draft.data.setdefault("shortcuts", {})[action] = normalized
            quick_items: list[dict[str, str]] = []
            quick_seen: set[str] = set()
            for _row_box, source_entry, target_entry in quick_rows:
                source = source_entry.get_text().strip()
                if not source:
                    continue
                folded = source.casefold()
                if folded in quick_seen:
                    self._error(f"快捷输入缩写重复：{source}")
                    return
                quick_seen.add(folded)
                quick_items.append(
                    {"from": source, "to": target_entry.get_text()}
                )
            quick_key = self._normalize_quick_key_input(quick_key_entry.get_text())
            if quick_key is None:
                self._error(
                    f"确认键无效：{quick_key_entry.get_text().strip() or '（空）'}；"
                    "使用 Tab、Return 或 Ctrl+J 等非单字符快捷键"
                )
                return
            draft.graph_highlight_colors = [
                self._graph_color_hex(button.get_rgba()) for button in color_buttons
            ]
            try:
                draft._validate()
                for item in draft.data["openers"]:
                    cfg.normalize_opener_key(item["mime"])
                    cfg.validate_opener_command(item.get("command"))
            except ValueError as exc:
                self._error(f"opener 无效：{exc}")
                return
            draft.top_k = int(spin.get_value())
            draft.semantic["enabled"] = switch.get_active()
            draft.semantic["allow_download"] = download.get_active()
            draft.semantic["backend"] = selected_backend()
            draft.semantic["model"] = model_entry.get_text().strip()
            draft.semantic["api_base"] = api_base_entry.get_text().strip()
            draft.semantic["api_key"] = api_key_entry.get_text().strip()
            semantic_changed = old_semantic_identity != semantic.index_identity(draft)
            if semantic_changed:
                runner = getattr(self, "semantic_runner", None)
                if runner is not None and runner.state.backfill_running:
                    self._error("语义索引正在重建，请等它结束后再切换嵌入模型")
                    return
                draft.semantic["indexed"] = False
            draft.vim_mode = vim_switch.get_active()
            draft.vim_clipboard = clipboard_switch.get_active()
            draft.new_file_format = format_entry.get_text()
            draft.font_size = int(font_spin.get_value())
            draft.theme = selected_theme_mode()
            draft.mask_default_enabled = mask_default_switch.get_active()
            draft.mask_color = self._graph_color_hex(mask_color_button.get_rgba())
            selected_mode = int(mask_mode.get_selected())
            if 0 <= selected_mode < len(mask_mod.MASK_MODES):
                draft.mask_mode = mask_mod.MASK_MODES[selected_mode]
            draft.mask_window = int(mask_window_spin.get_value())
            draft.quick_input_enabled = quick_input_switch.get_active()
            draft.quick_input_key = quick_key
            draft.quick_input_items = quick_items
            draft.auto_pair_enabled = auto_pair_switch.get_active()
            multae_cfg = draft.data.setdefault("multae", {})
            multae_cfg["recent_highlight_count"] = int(recent_count.get_value())
            multae_cfg["recent_highlight_mode"] = (
                "persistent" if recent_mode.get_selected() == 1 else "timed"
            )
            for tab in self.workspace.tabs:
                view = tab.get("multae")
                if view is not None:
                    view.apply_recent_settings()
            draft.history_max_versions = int(hist_versions.get_value())
            draft.history_max_days = int(hist_days.get_value())
            draft.multae_history_versions = int(multae_versions.get_value())
            draft.multae_history_days = int(multae_days.get_value())
            try:
                draft.save()
            except Exception as exc:
                self._error(f"保存失败：{exc}")
                return
            self.config.data = draft.data
            self.config._validate()
            if semantic_changed:
                runner = getattr(self, "semantic_runner", None)
                if runner is not None:
                    runner.invalidate()
            for tab in self.workspace.tabs:
                editor = tab.get("editor")
                if editor is not None and getattr(editor, "vim", None) is not None:
                    editor.vim.clipboard = bool(draft.vim_clipboard)
                view = tab.get("multae")
                if view is not None:
                    if getattr(view, "_vim", None) is not None:
                        view._vim.clipboard = bool(draft.vim_clipboard)
                    apply_mask = getattr(view, "apply_mask_settings", None)
                    if callable(apply_mask):
                        apply_mask()
                if editor is not None:
                    apply_mask = getattr(editor, "apply_mask_settings", None)
                    if callable(apply_mask):
                        apply_mask()
                    apply_assist = getattr(
                        editor, "apply_editor_assist_settings", None
                    )
                    if callable(apply_assist):
                        apply_assist()
                if view is not None:
                    apply_assist = getattr(
                        view, "apply_editor_assist_settings", None
                    )
                    if callable(apply_assist):
                        apply_assist()
            self._apply_font_size()
            self._apply_theme()
            self.semantic_state.backoff_until = 0.0
            self.semantic_state.last_error = ""
            self._refresh_semantic_state()
            removed = 0
            try:
                removed = self.history.prune_all(
                    max_versions=draft.history_max_versions,
                    max_days=draft.history_max_days,
                )
                removed += self.history.prune_multae_all(
                    max_versions=draft.multae_history_versions,
                    max_days=draft.multae_history_days,
                )
            except Exception as exc:
                self.status.set_text(f"设置已保存，但历史清理失败：{exc}")
            else:
                self.status.set_text(
                    "设置已保存" + (f"，已清理 {removed} 个历史版本" if removed else "")
                )
            self._close_settings_tab()
            if switch.get_active():
                self._semantic_backfill(force=True)
        save.connect("clicked", do_save)
        actions.append(cancel)
        actions.append(save)
        box.remove(actions)

        # The settings used to be one long flat column.  Split it at the
        # separators we already emit, then put each group in an expander so
        # semantic search, editor/history and file/openers can be folded
        # independently.
        children: list[Gtk.Widget] = []
        child = box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            children.append(child)
            child = nxt
        segments: list[list[Gtk.Widget]] = [[]]
        for child in children:
            if isinstance(child, Gtk.Separator):
                segments.append([])
            else:
                segments[-1].append(child)

        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        page.add_css_class("settings-page")
        page.set_margin_top(14); page.set_margin_bottom(14)
        page.set_margin_start(14); page.set_margin_end(14)
        page.set_hexpand(True)
        page.set_valign(Gtk.Align.START)
        page.append(actions)

        def add_section(expander: Gtk.Expander) -> None:
            card = Gtk.Box()
            card.add_css_class("settings-card")
            card.append(expander)
            page.append(card)

        appearance_expander = Gtk.Expander(label="外观")
        appearance_expander.set_expanded(True)
        appearance_expander.set_child(appearance_box)
        add_section(appearance_expander)
        titles = ["语义搜索", "编辑器与历史", "关系图", "文件快捷打开", "打开方式（opener）"]
        for index, segment in enumerate(segments):
            title = titles[index] if index < len(titles) else "其他设置"
            expander = Gtk.Expander(label=title)
            expander.set_expanded(False)
            content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            content.set_margin_top(6)
            for widget in segment:
                box.remove(widget)
                if isinstance(widget, Gtk.Label) and widget.has_css_class("heading"):
                    continue
                content.append(widget)
            expander.set_child(content)
            add_section(expander)
        shortcut_expander = Gtk.Expander(label="快捷键")
        shortcut_expander.set_expanded(False)
        shortcut_expander.set_child(shortcut_box)
        add_section(shortcut_expander)

        backup_expander = Gtk.Expander(label="本地备份")
        backup_expander.set_expanded(False)
        backup_expander.set_child(self._build_local_backup_settings())
        add_section(backup_expander)

        danger_expander = Gtk.Expander(label="危险操作")
        danger_expander.set_expanded(False)
        danger_expander.set_child(self._build_danger_settings())
        add_section(danger_expander)
        return page

    def _build_local_backup_settings(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        hint = Gtk.Label(
            label=(
                "把数据库、受管文件、文件历史、语义向量和插件数据库写入一个带时间戳的目录。"
                "备份不会包含应用配置、已安装插件代码和模型文件。"
            ),
            xalign=0,
        )
        hint.add_css_class("dim-label")
        hint.set_wrap(True)
        box.append(hint)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        button = Gtk.Button(label="立即备份…")
        button.set_halign(Gtk.Align.START)
        button.connect("clicked", self._choose_backup_directory)
        row.append(button)
        restore = Gtk.Button(label="恢复备份…")
        restore.set_halign(Gtk.Align.START)
        restore.set_tooltip_text(
            "选择备份后在下次启动时恢复；应用会先自动备份当前库"
        )
        restore.connect("clicked", self._choose_restore_directory)
        row.append(restore)
        self._restore_button = restore
        box.append(row)

        status = Gtk.Label(xalign=0)
        status.add_css_class("dim-label")
        status.set_wrap(True)
        status.set_selectable(True)
        if getattr(self, "_backup_status_text", ""):
            status.set_text(self._backup_status_text)
        box.append(status)

        self._backup_button = button
        self._backup_status = status
        return box

    def _choose_backup_directory(self, _button=None) -> None:
        if getattr(self, "_backup_running", False):
            return
        dialog = Gtk.FileDialog(title="选择本地备份保存位置")
        default = Path.home() / "category-backups"
        try:
            default.mkdir(parents=True, exist_ok=True)
            dialog.set_initial_folder(Gio.File.new_for_path(str(default)))
        except OSError:
            pass
        dialog.select_folder(self.get_root(), None, self._on_backup_directory_chosen)

    def _on_backup_directory_chosen(self, dialog, result) -> None:
        try:
            folder = dialog.select_folder_finish(result)
        except GLib.Error:
            return
        if folder is None:
            return
        path = folder.get_path()
        if not path:
            self._error("无法读取所选备份目录")
            return
        self._start_local_backup(Path(path))

    def _start_local_backup(self, parent: Path) -> None:
        if getattr(self, "_backup_running", False):
            return
        self._backup_running = True
        self._backup_status_text = f"正在备份到 {parent}…"
        if getattr(self, "_backup_button", None) is not None:
            self._backup_button.set_sensitive(False)
        if getattr(self, "_backup_status", None) is not None:
            self._backup_status.set_text(self._backup_status_text)
        threading.Thread(
            target=self._run_local_backup,
            args=(parent,),
            daemon=True,
        ).start()

    def _run_local_backup(self, parent: Path) -> None:
        try:
            result = backup_mod.create_backup(parent)
        except Exception as exc:
            GLib.idle_add(self._on_local_backup_finished, None, str(exc))
        else:
            GLib.idle_add(self._on_local_backup_finished, result, "")

    def _choose_restore_directory(self, _button=None) -> None:
        dialog = Gtk.FileDialog(title="选择要恢复的本地备份")
        try:
            path = Path.home() / "category-backups"
            if path.is_dir():
                dialog.set_initial_folder(Gio.File.new_for_path(str(path)))
        except OSError:
            pass
        dialog.select_folder(self.get_root(), None, self._on_restore_directory_chosen)

    def _on_restore_directory_chosen(self, dialog, result) -> None:
        try:
            folder = dialog.select_folder_finish(result)
        except GLib.Error:
            return
        if folder is None:
            return
        path = folder.get_path()
        if not path:
            self._error("无法读取所选备份目录")
            return
        backup_dir = Path(path)
        try:
            manifest = backup_mod.verify_backup(backup_dir, checksum=False)
        except backup_mod.BackupError as exc:
            self._error(f"备份不可用：{exc}")
            return
        counts = manifest.get("counts", {})
        created = manifest.get("created_at", "未知时间")
        self._confirm(
            "恢复本地备份",
            f"将从 {backup_dir} 恢复。\n"
            f"时间：{created}\n"
            f"文件 {counts.get('files', 0)}，历史 {counts.get('history', 0)}，"
            f"向量 {counts.get('vectors', 0)}，插件数据库 {counts.get('plugins', 0)}。\n\n"
            "恢复会覆盖当前数据库、文件、历史、向量和备份包含的插件数据库；"
            "应用将退出，并在下次启动时恢复。恢复前会自动创建当前库的安全备份。",
            lambda: self._request_restore(backup_dir),
            yes="恢复并退出",
        )

    def _request_restore(self, backup_dir: Path) -> None:
        try:
            backup_mod.write_restore_request(cfg.config_path(), backup_dir)
        except OSError as exc:
            self._error(f"无法写入恢复请求：{exc}")
            return
        self.status.set_text("恢复请求已记录；应用退出后将在下次启动时恢复")
        self.get_application().quit()

    def _on_local_backup_finished(self, result, error: str) -> bool:
        self._backup_running = False
        if getattr(self, "_backup_button", None) is not None:
            self._backup_button.set_sensitive(True)
        if error:
            message = f"备份失败：{error}"
        else:
            assert result is not None
            message = f"备份完成：{result.path}"
            message += (
                f"（文件 {result.file_count}，历史 {result.history_count}，"
                f"向量 {result.vector_count}，插件数据库 {result.plugin_count}，"
                f"{result.total_bytes / 1024 / 1024:.1f} MiB）"
            )
        self._backup_status_text = message
        if getattr(self, "_backup_status", None) is not None:
            self._backup_status.set_text(message)
        self.status.set_text(message)
        return False

    def _build_shortcut_settings(
        self, draft: cfg.Config
    ) -> tuple[Gtk.Widget, dict[str, Gtk.Entry]]:
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        hint = Gtk.Label(
            label=(
                "输入 GTK 快捷键，例如 Ctrl+E、Ctrl+Shift+R 或 <Control>e；"
                "留空表示禁用。保存后立即生效。"
            ),
            xalign=0,
        )
        hint.add_css_class("dim-label")
        hint.set_wrap(True)
        body.append(hint)
        entries: dict[str, Gtk.Entry] = {}
        for action, label in cfg.SHORTCUT_LABELS.items():
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            name = Gtk.Label(label=label, xalign=0)
            name.set_size_request(140, -1)
            row.append(name)
            entry = Gtk.Entry()
            entry.set_hexpand(True)
            entry.set_width_chars(18)
            entry.set_text(
                str(draft.data.get("shortcuts", {}).get(action, ""))
            )
            entry.set_placeholder_text(cfg.SHORTCUT_DEFAULTS[action])
            row.append(entry)
            entries[action] = entry
            reset = Gtk.Button(label="默认")
            reset.add_css_class("flat")
            reset.set_tooltip_text(f"恢复 {cfg.SHORTCUT_DEFAULTS[action]}")
            reset.connect(
                "clicked",
                lambda _b, e=entry, a=action: e.set_text(cfg.SHORTCUT_DEFAULTS[a]),
            )
            row.append(reset)
            body.append(row)
        return body, entries

    def _normalize_quick_key_input(self, raw: str) -> str | None:
        """Validate the quick-input confirm key (bare Tab/Return are allowed)."""
        text = (raw or "").strip()
        if not text:
            return editor_input.QUICK_INPUT_DEFAULT_KEY
        valid, key, mods = Gtk.accelerator_parse(text)
        if valid and key:
            name = Gdk.keyval_name(key) or ""
            if mods or len(name) > 1:
                return Gtk.accelerator_name(key, Gdk.ModifierType(mods))
            return None
        parts = [part.strip() for part in text.split("+") if part.strip()]
        if not parts:
            return None
        key_token = parts[-1]
        mods = 0
        for part in parts[:-1]:
            lowered = part.lower()
            if lowered in ("ctrl", "control"):
                mods |= Gdk.ModifierType.CONTROL_MASK
            elif lowered == "shift":
                mods |= Gdk.ModifierType.SHIFT_MASK
            elif lowered in ("alt", "mod1"):
                mods |= Gdk.ModifierType.ALT_MASK
            elif lowered in ("super", "meta", "win"):
                mods |= Gdk.ModifierType.SUPER_MASK
            else:
                return None
        canonical_key = editor_input.normalize_quick_input_key(key_token)
        valid, key, parsed_mods = Gtk.accelerator_parse(canonical_key)
        if not valid or not key or parsed_mods:
            return None
        name = Gdk.keyval_name(key) or ""
        if mods == 0 and len(name) <= 1:
            return None
        return Gtk.accelerator_name(key, Gdk.ModifierType(mods))

    def _normalize_shortcut_input(self, raw: str) -> str | None:
        """Accept friendly ``Ctrl+E`` as well as GTK ``<Control>e`` syntax."""
        text = (raw or "").strip()
        if not text:
            return ""
        valid, key, mods = Gtk.accelerator_parse(text)
        if valid and key:
            if not mods and not (Gdk.keyval_name(key) or "").startswith("F"):
                return None
            return Gtk.accelerator_name(key, Gdk.ModifierType(mods))
        parts = [part.strip() for part in text.split("+") if part.strip()]
        if not parts:
            return None
        key_token = parts[-1]
        mods = 0
        for part in parts[:-1]:
            lowered = part.lower()
            if lowered in ("ctrl", "control"):
                mods |= Gdk.ModifierType.CONTROL_MASK
            elif lowered == "shift":
                mods |= Gdk.ModifierType.SHIFT_MASK
            elif lowered in ("alt", "mod1"):
                mods |= Gdk.ModifierType.ALT_MASK
            elif lowered in ("super", "meta", "win"):
                mods |= Gdk.ModifierType.SUPER_MASK
            else:
                return None
        if len(key_token) == 1:
            key_token = key_token.lower()
        elif key_token.lower() in ("esc", "escape"):
            key_token = "Escape"
        elif key_token.lower() in ("enter", "return"):
            key_token = "Return"
        elif key_token.lower() in ("space", "spacebar"):
            key_token = "space"
        if mods == 0 and len(key_token) == 1:
            # A bare letter would swallow normal typing in every text field.
            return None
        valid, key, parsed_mods = Gtk.accelerator_parse(key_token)
        if not valid or not key or parsed_mods != 0:
            return None
        if not mods and not key_token.upper().startswith("F"):
            return None
        return Gtk.accelerator_name(key, Gdk.ModifierType(mods))

    def _clear_all_history(self) -> None:
        try:
            self.history.clear()
        except Exception as exc:
            self._error(f"清空历史失败：{exc}")
            return
        self.status.set_text("历史已清空")

    def _close_settings_tab(self) -> None:
        for index, tab in enumerate(self.workspace.tabs):
            if tab["key"] == "settings":
                self._close_tab(index)
                return

    def _reorder_opener_drop(
        self,
        config_obj: cfg.Config,
        key: str,
        drag_index: int,
        target_index: int,
        after: bool,
    ) -> bool:
        items = config_obj.data["openers"]
        if not (0 <= drag_index < len(items)) or not (0 <= target_index < len(items)):
            return False
        if items[drag_index]["mime"] != key or items[target_index]["mime"] != key:
            return False
        if drag_index == target_index:
            return False
        ordered = [
            index
            for index, item in enumerate(items)
            if item["mime"] == key and index != drag_index
        ]
        insert = ordered.index(target_index) + (1 if after else 0)
        ordered.insert(insert, drag_index)
        return config_obj.reorder_opener_group(key, ordered)

    # -- destructive operations ------------------------------------------------
    def _build_danger_settings(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        hint = Gtk.Label(
            label=(
                "清空当前知识库会删除全部文件记录、标签、关系、历史版本和语义向量，"
                "并关闭已打开的文件标签页。设置、插件和 file/default 目录本身会保留。"
            ),
            xalign=0,
        )
        hint.add_css_class("dim-label")
        hint.set_wrap(True)
        box.append(hint)

        counts = Gtk.Label(xalign=0)
        counts.add_css_class("dim-label")
        box.append(counts)
        self._clear_counts_label = counts
        self._refresh_clear_counts()

        button = Gtk.Button(label="清空当前知识库…")
        button.add_css_class("destructive-action")
        button.set_halign(Gtk.Align.START)
        button.connect("clicked", lambda _b: self._confirm_clear_library())
        box.append(button)
        self._clear_library_button = button

        renumber_hint = Gtk.Label(
            label=(
                "重编号会把文件和标签的编号压缩为从 1 开始的连续整数。"
                "原文件中的 {{category:<id>}} 引用会全部失效，已打开的"
                "文件/标签页也会关闭；执行前请先确认没有依赖旧编号的外部内容。"
            ),
            xalign=0,
        )
        renumber_hint.add_css_class("dim-label")
        renumber_hint.set_wrap(True)
        box.append(renumber_hint)
        renumber = Gtk.Button(label="重编号…")
        renumber.add_css_class("destructive-action")
        renumber.set_halign(Gtk.Align.START)
        renumber.connect("clicked", lambda _b: self._confirm_renumber())
        box.append(renumber)
        self._renumber_button = renumber

        renumber_status = Gtk.Label(xalign=0)
        renumber_status.add_css_class("dim-label")
        renumber_status.set_wrap(True)
        renumber_status.set_selectable(True)
        if getattr(self, "_renumber_status_text", ""):
            renumber_status.set_text(self._renumber_status_text)
        box.append(renumber_status)
        self._renumber_status = renumber_status

        status = Gtk.Label(xalign=0)
        status.add_css_class("dim-label")
        status.set_wrap(True)
        status.set_selectable(True)
        if getattr(self, "_clear_status_text", ""):
            status.set_text(self._clear_status_text)
        box.append(status)
        self._clear_status = status
        return box

    def _read_library_counts(self) -> dict[str, int] | None:
        try:
            with db.connect() as conn:
                return service.library_counts(conn)
        except Exception:
            return None

    def _refresh_clear_counts(self) -> None:
        counts = self._read_library_counts()
        label = getattr(self, "_clear_counts_label", None)
        if label is None:
            return
        if counts is None:
            label.set_text("无法读取当前库数量；清空前仍会先尝试创建安全备份。")
            return
        label.set_text(
            f"当前：文件 {counts['files']} · 标签 {counts['tags']} · 关系 {counts['relations']}"
        )

    def _confirm_clear_library(self) -> None:
        if getattr(self, "_clear_running", False):
            return
        if getattr(self, "_backup_running", False):
            self._error("本地备份正在进行，请等它结束后再清空知识库。")
            return
        if getattr(self, "semantic_runner", None) is not None:
            if self.semantic_runner.state.backfill_running:
                self._error("语义索引正在重建，请等它结束后再清空知识库。")
                return

        self._refresh_clear_counts()
        counts = self._read_library_counts()
        if counts is None:
            summary = "当前库数量未知。"
        else:
            summary = (
                f"当前库：文件 {counts['files']}，标签 {counts['tags']}，"
                f"关系 {counts['relations']}。"
            )
        phrase = "清空知识库"
        dialog = Gtk.Window(title="清空当前知识库")
        dialog.set_transient_for(self)
        dialog.set_modal(True)
        dialog.set_destroy_with_parent(True)
        dialog.set_default_size(520, -1)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(14)
        box.set_margin_bottom(14)
        box.set_margin_start(14)
        box.set_margin_end(14)
        dialog.set_child(box)

        message = Gtk.Label(
            label=(
                f"{summary}\n\n"
                "这会删除全部文件、标签、关系、历史和语义向量；已打开的文件标签页会关闭，"
                "未保存的修改会丢失。\n"
                "清空前会自动把当前库备份到 ~/category-backups；备份失败时不会删除任何内容。\n"
                "设置、插件和 file/default 目录本身会保留。\n\n"
                f"请输入「{phrase}」以继续："
            ),
            xalign=0,
        )
        message.set_wrap(True)
        box.append(message)

        entry = Gtk.Entry()
        entry.set_placeholder_text(phrase)
        entry.set_activates_default(True)
        box.append(entry)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        actions.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label="取消")
        confirm = Gtk.Button(label="备份并清空")
        confirm.add_css_class("destructive-action")
        confirm.set_sensitive(False)
        actions.append(cancel)
        actions.append(confirm)
        box.append(actions)

        def update_sensitive(*_args) -> None:
            confirm.set_sensitive(entry.get_text() == phrase)

        def close() -> None:
            dialog.destroy()

        def submit() -> None:
            if not confirm.get_sensitive():
                return
            dialog.destroy()
            self._start_clear_library()

        entry.connect("changed", update_sensitive)
        entry.connect("activate", lambda _e: submit())
        cancel.connect("clicked", lambda _b: close())
        confirm.connect("clicked", lambda _b: submit())
        dialog.present()
        entry.grab_focus()

    def _confirm_renumber(self) -> None:
        if getattr(self, "_renumber_running", False):
            return
        if getattr(self, "_clear_running", False) or getattr(self, "_backup_running", False):
            self._error("清空或备份正在进行，请结束后再重编号。")
            return
        if getattr(self, "semantic_runner", None) is not None:
            if self.semantic_runner.state.backfill_running:
                self._error("语义索引正在重建，请等它结束后再重编号。")
                return
        self._confirm(
            "重编号",
            (
                "这会把所有文件和标签的编号压缩为连续值。\n\n"
                "警告：所有旧的 {{category:<id>}} 引用会失效；"
                "已打开的文件/标签页会关闭，未保存的修改会丢失。\n\n"
                "执行前会自动创建当前库的安全备份。确定继续吗？"
            ),
            self._start_renumber,
            yes="确认重编号",
        )

    def _start_renumber(self) -> None:
        if getattr(self, "_renumber_running", False):
            return
        self._renumber_running = True
        if getattr(self, "_renumber_button", None) is not None:
            self._renumber_button.set_sensitive(False)
        message = "正在创建安全备份并重编号…"
        self._renumber_status_text = message
        if getattr(self, "_renumber_status", None) is not None:
            self._renumber_status.set_text(message)
        self.status.set_text(message)
        threading.Thread(target=self._run_renumber, daemon=True).start()

    def _run_renumber(self) -> None:
        try:
            result = operations.renumber_ids()
        except Exception as exc:
            GLib.idle_add(self._on_renumber_finished, None, str(exc))
        else:
            GLib.idle_add(self._on_renumber_finished, result, "")

    def _on_renumber_finished(self, result, error: str) -> bool:
        self._renumber_running = False
        if getattr(self, "_renumber_button", None) is not None:
            self._renumber_button.set_sensitive(True)
        if error:
            message = f"重编号失败：{error}"
            self._renumber_status_text = message
            if getattr(self, "_renumber_status", None) is not None:
                self._renumber_status.set_text(message)
            self.status.set_text(message)
            self._error(message)
            return False
        try:
            service.clear_graph_directory_cache()
        except Exception as exc:
            diagnostics.report_exception(
                "SettingsPageMixin._on_renumber_finished", exc, level="warning"
            )
        # Old ids are gone.  Close content tabs so a stale tab cannot act on a
        # different object; settings itself stays open.
        while True:
            index = next(
                (
                    i
                    for i, tab in enumerate(self.workspace.tabs)
                    if tab["key"] != "settings"
                ),
                None,
            )
            if index is None:
                break
            self._close_tab_now(index)
        try:
            semantic.prune(self.config, [], [])
        except Exception as exc:
            diagnostics.report_exception(
                "SettingsPageMixin._on_renumber_finished", exc, level="warning"
            )
        self._invalidate_search_cache()
        self.refresh()
        self._refresh_clear_counts()
        message = f"已重编号：文件 {result.files} 个，标签 {result.tags} 个。"
        if result.safety_backup is not None:
            message += f" 安全备份：{result.safety_backup}"
        self._renumber_status_text = message
        if getattr(self, "_renumber_status", None) is not None:
            self._renumber_status.set_text(message)
        self.status.set_text(message)
        self._semantic_backfill(force=True)
        return False

    def _start_clear_library(self) -> None:
        if getattr(self, "_clear_running", False):
            return
        self._clear_running = True
        if getattr(self, "_clear_library_button", None) is not None:
            self._clear_library_button.set_sensitive(False)
        message = "正在备份并清空当前知识库…"
        self._clear_status_text = message
        if getattr(self, "_clear_status", None) is not None:
            self._clear_status.set_text(message)
        self.status.set_text(message)
        threading.Thread(target=self._run_clear_library, daemon=True).start()

    def _run_clear_library(self) -> None:
        try:
            result = operations.clear_library()
        except operations.ClearLibraryError as exc:
            GLib.idle_add(self._on_clear_finished, exc.result, str(exc), True)
        except Exception as exc:
            GLib.idle_add(self._on_clear_finished, None, str(exc), False)
        else:
            GLib.idle_add(self._on_clear_finished, result, "", True)

    def _on_clear_finished(self, result, error: str, database_cleared: bool) -> bool:
        self._clear_running = False
        if getattr(self, "_clear_library_button", None) is not None:
            self._clear_library_button.set_sensitive(True)
        if result is not None:
            self._finish_clear_library(result)
        if error:
            if result is not None:
                message = (
                    f"数据库已清空，但文件清理失败：{error}；"
                    f"安全备份：{result.safety_backup}"
                )
            else:
                message = f"未清空知识库：{error}"
            self._clear_status_text = message
            if getattr(self, "_clear_status", None) is not None:
                self._clear_status.set_text(message)
            self.status.set_text(message)
            self._error(f"清空知识库失败：{error}")
            if database_cleared and result is None:
                if getattr(self, "_clear_counts_label", None) is not None:
                    self._clear_counts_label.set_text("数据库可能已清空；请重启应用后检查。")
            return False
        message = f"已清空当前知识库；安全备份：{result.safety_backup}"
        self._clear_status_text = message
        if getattr(self, "_clear_status", None) is not None:
            self._clear_status.set_text(message)
        self.status.set_text(message)
        return False

    def _finish_clear_library(self, result: operations.ClearResult) -> None:
        errors: list[str] = []
        self.config.data["real_roots"] = []
        self.config.data["virtual_roots"] = []
        self.config.data["graph_roots"] = []
        self.config.data["search_trees"] = []
        self.config.data["recent_files"] = []
        draft = getattr(self, "_settings_draft", None)
        if draft is not None:
            draft.data["real_roots"] = []
            draft.data["virtual_roots"] = []
            draft.data["graph_roots"] = []
            draft.data["search_trees"] = []
            draft.data["recent_files"] = []
        try:
            self.config.save()
        except Exception as exc:
            errors.append(f"配置写入失败：{exc}")
        self.search = SearchTree([])
        self.workspace.current_dir = None
        while True:
            index = next(
                (
                    i
                    for i, tab in enumerate(self.workspace.tabs)
                    if tab["key"] != "settings"
                ),
                None,
            )
            if index is None:
                break
            self._close_tab_now(index)
        self.refresh()
        self.semantic_runner.invalidate()
        self._refresh_clear_counts()
        message = f"已清空当前知识库；安全备份：{result.safety_backup}"
        if errors:
            message += "；" + "；".join(errors)
        self._clear_status_text = message
        if getattr(self, "_clear_status", None) is not None:
            self._clear_status.set_text(message)
        self.status.set_text(message)
