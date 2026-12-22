"""Diem's optional AI provider settings page."""

from __future__ import annotations

from typing import Any

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

from .generation import (
    DEFAULT_BASE_URL,
    PLUGIN_NAME,
    SETTING_API_KEY,
    SETTING_BASE_URL,
    SETTING_MODEL,
)


def build_settings(page: Any) -> Gtk.Widget:
    host = page.host
    current = dict(host.plugin_settings(PLUGIN_NAME))

    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    box.set_margin_top(16)
    box.set_margin_bottom(16)
    box.set_margin_start(18)
    box.set_margin_end(18)

    title = Gtk.Label(label="Diem 设置", xalign=0)
    title.add_css_class("title-2")
    box.append(title)

    def entry_row(label: str, value: str) -> Gtk.Entry:
        container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        title_label = Gtk.Label(label=label, xalign=0)
        container.append(title_label)
        entry = Gtk.Entry()
        entry.set_text(value)
        entry.set_hexpand(True)
        container.append(entry)
        box.append(container)
        return entry

    base_entry = entry_row(
        "API 地址",
        str(current.get(SETTING_BASE_URL) or DEFAULT_BASE_URL),
    )
    model_entry = entry_row(
        "模型名称",
        str(current.get(SETTING_MODEL) or ""),
    )
    key_entry = entry_row(
        "API key",
        str(current.get(SETTING_API_KEY) or ""),
    )
    key_entry.set_visibility(False)

    def save(_button: Gtk.Button | None = None) -> None:
        values = {
            SETTING_BASE_URL: base_entry.get_text().strip(),
            SETTING_MODEL: model_entry.get_text().strip(),
            SETTING_API_KEY: key_entry.get_text().strip(),
        }
        host.update_plugin_settings(PLUGIN_NAME, values)
        host.notify("Diem 设置已保存")

    save_button = Gtk.Button(label="保存")
    save_button.add_css_class("suggested-action")
    save_button.set_halign(Gtk.Align.START)
    save_button.connect("clicked", save)
    box.append(save_button)
    return box


__all__ = ["build_settings"]
