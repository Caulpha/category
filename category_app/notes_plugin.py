"""Built-in Notes plugin: generate note documents from multae files."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

from .plugin_api import MultaeActionContext, PageContext, PluginContext

PLUGIN_NAME = "notes"


def activate(context: PluginContext) -> None:
    context.register_page("settings", "Notes 设置", _build_settings)
    context.register_multae_action(
        "generate",
        "生成note",
        lambda action: _generate(context, action),
        enabled=lambda: _settings(context).get("enabled", True),
    )


def _settings(context: PluginContext) -> dict[str, Any]:
    return context.host.plugin_settings(PLUGIN_NAME)


def _generate(context: PluginContext, action: MultaeActionContext) -> None:
    values = _settings(context)
    if not values.get("enabled", True):
        context.host.notify("Notes 插件已停用")
        return
    tag_id = values.get("tag_id")
    path = context.host.create_multae_note(
        action.path,
        file_id=action.file_id,
        copy_tags=bool(values.get("copy_tags", True)),
        copy_edges=bool(values.get("copy_edges", True)),
        tag_id=int(tag_id) if tag_id else None,
    )
    context.host.notify(f"已生成 note：{Path(path).name}")


def _build_settings(page: PageContext) -> Gtk.Widget:
    host = page.host
    current = dict(host.plugin_settings(PLUGIN_NAME))
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    box.set_margin_top(16)
    box.set_margin_bottom(16)
    box.set_margin_start(18)
    box.set_margin_end(18)

    title = Gtk.Label(label="Notes", xalign=0)
    title.add_css_class("title-2")
    box.append(title)
    hint = Gtk.Label(
        label="从 multae 内容页生成带骨架的笔记；停用后内容页不再显示「生成note」。",
        xalign=0,
    )
    hint.add_css_class("dim-label")
    hint.set_wrap(True)
    hint.set_max_width_chars(28)
    box.append(hint)

    def save(values: dict[str, Any]) -> None:
        host.update_plugin_settings(PLUGIN_NAME, values)
        host.notify("Notes 设置已保存")

    def switch_row(label: str, key: str) -> Gtk.Switch:
        row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        text = Gtk.Label(label=label, xalign=0)
        widget = Gtk.Switch()
        widget.set_active(bool(current.get(key, True)))
        widget.set_halign(Gtk.Align.START)
        widget.connect(
            "notify::active",
            lambda item, _p: save({key: bool(item.get_active())}),
        )
        row.append(text)
        row.append(widget)
        box.append(row)
        return widget

    switch_row("启用 Notes 插件", "enabled")
    switch_row("复制原文件的标签", "copy_tags")
    switch_row("复制原文件的 file 边", "copy_edges")

    tag_row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    tag_label = Gtk.Label(label="每个新 note 绑定标签", xalign=0)
    tag_row.append(tag_label)
    tags = host.list_tags()
    labels = ["（不绑定）"] + [str(item.get("tag_name") or "") for item in tags]
    dropdown = Gtk.DropDown.new_from_strings(labels)
    chosen = current.get("tag_id")
    selected = 0
    if chosen is not None:
        for index, item in enumerate(tags, start=1):
            if int(item.get("tag_id", -1)) == int(chosen):
                selected = index
                break
    dropdown.set_selected(selected)
    dropdown.set_halign(Gtk.Align.START)
    dropdown.set_size_request(220, -1)
    tag_row.append(dropdown)
    box.append(tag_row)

    def on_tag_changed(item, _param) -> None:
        index = int(item.get_selected())
        tag_id = int(tags[index - 1]["tag_id"]) if index > 0 else None
        save({"tag_id": tag_id})

    dropdown.connect("notify::selected", on_tag_changed)

    note = Gtk.Label(
        label="新文件名 = Notes:原文件名；只复制标题骨架，不复制正文与媒体。"
        "note→原文件使用关系标签 note。",
        xalign=0,
    )
    note.add_css_class("dim-label")
    note.set_wrap(True)
    note.set_max_width_chars(28)
    note.set_margin_top(8)
    box.append(note)
    return box
