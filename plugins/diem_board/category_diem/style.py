"""Shared Diem GTK styling and small widget helpers."""

from __future__ import annotations

from collections.abc import Mapping
from string import Template

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gtk

_CSS = """
.diem-page { background-color: #f6f1e7; color: #3b3229; }
.diem-topbar { padding: 14px 24px; background-color: #f6f1e7; border-bottom: 1px solid #e6dac3; }
.diem-brand-name { font-family: "Noto Serif SC", "Songti SC", serif; font-size: 22px; font-weight: 600; color: #3b3229; }
.diem-brand-sub { font-size: 10px; color: #9c8e79; }
.diem-tab { background-color: transparent; background-image: none; box-shadow: none; border: 1px solid transparent; border-radius: 999px; padding: 7px 16px; min-height: 0; color: #6e6152; }
.diem-tab:hover { background-color: #f0e2cf; color: #a86b3c; }
.diem-tab.active { background-color: #a86b3c; border-color: #a86b3c; color: ${on_accent}; }
.diem-tab.active:hover { background-color: #8a5230; }
.diem-tab-badge { background-color: ${surface}; color: #a86b3c; border-radius: 999px; padding: 0 6px; font-size: 10px; }
.diem-today { background-color: #f6f1e7; }
.diem-today-header { padding: 14px 22px 12px 22px; background-color: #f6f1e7; border-bottom: 1px solid #e6dac3; }
.diem-kicker { font-size: 10px; color: #a86b3c; }
.diem-today-date { font-family: "Noto Serif SC", "Songti SC", serif; font-size: 22px; font-weight: 600; color: #3b3229; }
.diem-mode { color: #9c8e79; font-size: 12px; }
.diem-sidebar { background-color: #fbf7ee; border-left: 1px solid #e6dac3; padding: 10px 12px 12px 12px; }
.diem-month { font-family: "Noto Serif SC", "Songti SC", serif; font-weight: 600; color: #3b3229; }
.diem-nav { min-width: 28px; min-height: 28px; padding: 0 4px; background-image: none; box-shadow: none; }
.diem-today-button { min-height: 28px; padding: 0 8px; background-image: none; box-shadow: none; }
.diem-weekday { color: #8b867a; font-size: 11px; }
.diem-day { background-color: transparent; background-image: none; box-shadow: none; border: 1px solid transparent; border-radius: 6px; padding: 0; min-height: 32px; min-width: 30px; color: #3b3229; }
.diem-day:hover { background-color: #efe8d8; }
.diem-day-other { color: #b6b0a4; }
.diem-day-today { border-color: #b68137; }
.diem-day-selected { background-color: #f0e2cf; border-color: #a86b3c; }
.diem-day:disabled { opacity: 0.55; }
.diem-day-mark { color: #a86b3c; }
.diem-list { background-color: transparent; }
.diem-entry { padding: 6px 4px; border-radius: 6px; }
.diem-entry:hover { background-color: #efe8d8; }
.diem-entry:selected { background-color: #f0e2cf; }
.diem-entry-title { font-weight: 600; color: #3b3229; }
.diem-entry-sub { color: #8b867a; font-size: 11px; }
.diem-empty { color: #9c8e79; padding: 6px 4px; }
.diem-message { padding: 18px; color: #a33; }

.diem-button { background-color: #fffdf8; background-image: none; box-shadow: none; border: 1px solid #e6dac3; border-radius: 7px; padding: 6px 13px; min-height: 0; color: #6e6152; font-size: 12px; }
.diem-button:hover { border-color: #a86b3c; color: #8a5230; }
.diem-button-primary { background-color: #a86b3c; border-color: #a86b3c; color: ${on_accent}; }
.diem-button-primary:hover { background-color: #8a5230; border-color: #8a5230; color: ${on_accent}; }
.diem-seal-confirm { padding: 10px 22px; background-color: #f0e2cf; border-bottom: 1px solid #e6dac3; }
.diem-seal-confirm-label { color: #6e6152; font-size: 12px; }

.diem-view-scroll { background-color: #f6f1e7; }
.diem-view-content { padding: 28px 32px 64px 32px; }
.diem-view-head { margin-bottom: 26px; }
.diem-view-title { font-family: "Noto Serif SC", "Songti SC", serif; font-size: 28px; font-weight: 600; color: #3b3229; }
.diem-view-desc { color: #6e6152; font-size: 13px; margin-top: 8px; }
.diem-principle { background-color: #efe8d8; border: 1px solid #e6dac3; border-radius: 999px; padding: 5px 12px; margin-top: 12px; }
.diem-principle-title { color: #8a5230; font-size: 11px; font-weight: 600; }
.diem-principle-text { color: #6e6152; font-size: 11px; }
.diem-panel { background-color: #fffdf8; border: 1px solid #e6dac3; border-radius: 14px; padding: 20px 22px; }
.diem-panel-title { font-family: "Noto Serif SC", "Songti SC", serif; font-size: 16px; font-weight: 600; color: #3b3229; }
.diem-panel-sub { color: #9c8e79; font-size: 12px; }
.diem-flow { margin-bottom: 22px; }
.diem-flow-step { background-color: #f6f1e7; border-radius: 7px; padding: 5px 8px; }
.diem-flow-current { background-color: #f0e2cf; }
.diem-flow-current .diem-flow-text { color: #8a5230; }
.diem-flow-num { min-width: 22px; min-height: 22px; background-color: #fffdf8; border: 1px solid #e6dac3; border-radius: 999px; color: #8a5230; font-size: 11px; }
.diem-flow-text { color: #6e6152; font-size: 11px; }
.diem-date-group { margin-bottom: 22px; }
.diem-date-heading { font-family: "Noto Serif SC", "Songti SC", serif; font-size: 17px; font-weight: 600; color: #3b3229; }
.diem-date-meta { color: #9c8e79; font-size: 11px; }
.diem-tag-card { background-color: #fffdf8; border: 1px solid #e6dac3; border-radius: 12px; margin-top: 8px; }
.diem-tag-header { padding: 12px 14px; }
.diem-tag-name { font-family: "Noto Serif SC", "Songti SC", serif; font-size: 16px; font-weight: 600; color: #3b3229; }
.diem-badge { background-color: #f0e2cf; border: 1px solid #e0c7a4; border-radius: 999px; color: #8a5230; font-size: 10px; padding: 1px 8px; }
.diem-tag-score { font-family: "Noto Serif SC", "Songti SC", serif; font-size: 12px; color: #8a5230; }
.diem-evidence { background-color: #fbf7ee; border: 1px solid #e6dac3; border-radius: 9px; padding: 11px 13px; color: #6e6152; font-size: 12px; }
.diem-summary-card { background-color: #f7ebd8; border: 1px solid #e2cda9; border-radius: 12px; padding: 16px 18px; margin-top: 10px; }
.diem-summary-title { font-family: "Noto Serif SC", "Songti SC", serif; font-size: 15px; font-weight: 600; color: #3b3229; }
.diem-summary-line { font-family: "Noto Serif SC", "Songti SC", serif; font-size: 17px; font-weight: 600; color: #8a5230; }
.diem-summary-source { color: #9c8e79; font-size: 11px; }
.diem-empty-card { background-color: #fffdf8; border: 1px dashed #d8c6a8; border-radius: 12px; padding: 26px 28px; }
.diem-empty-title { font-family: "Noto Serif SC", "Songti SC", serif; font-size: 17px; font-weight: 600; color: #6e6152; }
.diem-empty-text { color: #9c8e79; font-size: 12px; }
.diem-echo-card { background-color: #fffdf8; border: 1px solid #e6dac3; border-radius: 14px; padding: 24px 26px; }
.diem-echo-quote { font-family: "Noto Serif SC", "Songti SC", serif; font-size: 21px; color: #3b3229; }
.diem-echo-meta { color: #9c8e79; font-size: 12px; }
.diem-echo-foot { color: #6e6152; font-size: 11px; }
.diem-hint { background-color: #ebf0f3; border: 1px solid #c8d6de; border-radius: 9px; padding: 10px 13px; color: #5b7285; font-size: 12px; }
.diem-nochat { color: #9c8e79; font-size: 11px; }
"""

_COLOR_TOKENS = {
    "#f6f1e7": "paper",
    "#3b3229": "ink",
    "#e6dac3": "line",
    "#9c8e79": "muted",
    "#6e6152": "ink_soft",
    "#f0e2cf": "gold_soft",
    "#a86b3c": "gold",
    "#8a5230": "gold_strong",
    "#b68137": "gold",
    "#fbf7ee": "surface_muted",
    "#efe8d8": "surface_muted",
    "#b6b0a4": "muted",
    "#8b867a": "muted",
    "#a33": "danger",
    "#d8c6a8": "line_strong",
    "#e2cda9": "line",
    "#e0c7a4": "line_strong",
    "#fffdf8": "surface",
    "#f7ebd8": "gold_soft",
    "#ebf0f3": "accent_soft",
    "#c8d6de": "line_strong",
    "#5b7285": "ink_soft",
}

_FALLBACK_TOKENS = {
    "paper": "#f5f1e8",
    "surface": "#fffdf8",
    "surface_muted": "#faf7ef",
    "ink": "#20302d",
    "ink_soft": "#40504b",
    "muted": "#74807a",
    "line": "#ddd5c5",
    "line_strong": "#c8beab",
    "accent_soft": "#dcece7",
    "on_accent": "#fffdf8",
    "gold": "#b68137",
    "gold_strong": "#8a5230",
    "gold_soft": "#f4e8cc",
    "danger": "#a63e2f",
}

_TEMPLATE_TEXT = _CSS
for _color, _token in _COLOR_TOKENS.items():
    _TEMPLATE_TEXT = _TEMPLATE_TEXT.replace(_color, "${" + _token + "}")
_CSS_TEMPLATE = Template(_TEMPLATE_TEXT)

_css_provider: Gtk.CssProvider | None = None
_css_signature: str | None = None


def ensure_css(
    tokens: Mapping[str, str] | None = None,
    mode: str = "light",
) -> None:
    """Install or refresh the page stylesheet for the current palette.

    The provider is shared by every Diem page in the process, so reloading it
    also updates already-open pages when the application theme changes.
    """

    global _css_provider, _css_signature
    values = dict(_FALLBACK_TOKENS)
    values.update(tokens or {})
    values.setdefault("mode", mode)
    css = _CSS_TEMPLATE.substitute(values)
    if _css_provider is not None and _css_signature == css:
        return
    display = Gdk.Display.get_default()
    if display is None:
        return
    if _css_provider is None:
        provider = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(
            display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        _css_provider = provider
    _css_provider.load_from_string(css)
    _css_signature = css


def clear(container: Gtk.Widget) -> None:
    """Remove every child from *container*."""

    child = container.get_first_child()
    while child is not None:
        following = child.get_next_sibling()
        container.remove(child)
        child = following


__all__ = ["clear", "ensure_css"]
