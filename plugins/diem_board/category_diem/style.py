"""Shared Diem GTK styling and small widget helpers."""

from __future__ import annotations

from collections.abc import Mapping
from string import Template

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gtk

_CSS = """
.diem-page { background-color: ${paper}; color: ${ink}; }
.diem-topbar { padding: 10px 20px; background-color: ${paper}; border-bottom: 1px solid ${line}; }
.diem-brand-name { font-family: "Noto Serif SC", "Songti SC", serif; font-size: 20px; font-weight: 600; color: ${ink}; }
.diem-tab { background-color: transparent; background-image: none; box-shadow: none; border: 1px solid transparent; border-radius: 999px; padding: 6px 14px; min-height: 0; color: ${ink_soft}; font-size: 12px; }
.diem-tab:hover { background-color: ${surface}; color: ${gold_strong}; }
.diem-tab.active { background-color: ${gold}; border-color: ${gold}; color: ${on_accent}; }
.diem-tab.active:hover { background-color: ${gold_strong}; border-color: ${gold_strong}; color: ${on_accent}; }
.diem-tab-badge { background-color: ${surface}; color: ${gold}; border-radius: 999px; padding: 0 5px; font-size: 10px; }
.diem-tab.active .diem-tab-badge { background-color: ${on_accent}; color: ${gold}; }
.diem-today { background-color: ${paper}; }
.diem-today-header { padding: 12px 20px; background-color: ${paper}; border-bottom: 1px solid ${line}; }
.diem-today-date { font-family: "Noto Serif SC", "Songti SC", serif; font-size: 21px; font-weight: 600; color: ${ink}; }
.diem-mode { color: ${muted}; font-size: 11px; }
.diem-sidebar { background-color: ${surface_muted}; border-left: 1px solid ${line}; padding: 10px 10px 12px 10px; }
.diem-month { font-family: "Noto Serif SC", "Songti SC", serif; font-size: 14px; font-weight: 600; color: ${ink}; }
.diem-nav, .diem-today-button { background-color: transparent; background-image: none; box-shadow: none; border: 1px solid transparent; color: ${ink_soft}; }
.diem-nav { min-width: 26px; min-height: 26px; padding: 0 4px; font-size: 15px; }
.diem-today-button { min-height: 26px; padding: 0 8px; font-size: 11px; }
.diem-nav:hover, .diem-today-button:hover { background-color: ${surface}; color: ${gold_strong}; }
.diem-weekday { color: ${muted}; font-size: 10px; }
.diem-day { background-color: transparent; background-image: none; box-shadow: none; border: 1px solid transparent; border-radius: 8px; padding: 0; min-height: 36px; min-width: 0; color: ${ink}; }
.diem-day:hover { background-color: ${surface}; }
.diem-day-other { color: ${muted}; }
.diem-day-today { background-color: ${gold_soft}; border-color: ${gold}; }
.diem-day-selected { background-color: ${gold}; border-color: ${gold}; color: ${on_accent}; }
.diem-day-selected:hover { background-color: ${gold_strong}; border-color: ${gold_strong}; }
.diem-day-number { font-size: 13px; }
.diem-day-mark { color: ${ink_soft}; font-size: 9px; }
.diem-day-event-dot { color: ${gold}; font-size: 8px; }
.diem-day-selected .diem-day-number,
.diem-day-selected .diem-day-mark,
.diem-day-selected .diem-day-event-dot { color: ${on_accent}; }
.diem-event-section { margin-top: 0; }
.diem-event-heading { font-family: "Noto Serif SC", "Songti SC", serif; font-size: 13px; font-weight: 600; color: ${ink}; }
.diem-button.diem-event-add { padding: 3px 8px; font-size: 11px; }
.diem-event { background-color: ${surface}; border: none; border-radius: 8px; padding: 6px 8px; }
.diem-event-title { color: ${ink}; font-weight: 600; font-size: 12px; }
.diem-event-meta { color: ${muted}; font-size: 10px; }
.diem-event-note { color: ${ink_soft}; font-size: 11px; }
.diem-event-action { background-color: transparent; background-image: none; box-shadow: none; border: none; padding: 1px 4px; min-height: 0; min-width: 0; font-size: 10px; color: ${gold}; }
.diem-event-action:hover { background-color: ${gold_soft}; }
.diem-event-action-danger { color: ${danger}; }
.diem-dialog { background-color: ${surface}; }
.diem-dialog-title { font-family: "Noto Serif SC", "Songti SC", serif; font-size: 16px; font-weight: 600; color: ${ink}; }
.diem-dialog-label { color: ${ink_soft}; font-size: 11px; }
.diem-dialog-note { background-color: ${surface}; border: 1px solid ${line}; border-radius: 6px; }
.diem-dialog-error { color: ${danger}; font-size: 11px; }
.diem-list { background-color: transparent; }
.diem-entry { padding: 6px 4px; border-radius: 6px; }
.diem-entry:hover { background-color: ${surface}; }
.diem-entry:selected { background-color: ${gold_soft}; }
.diem-entry-title { font-weight: 600; color: ${ink}; }
.diem-entry-sub { color: ${muted}; font-size: 11px; }
.diem-empty { color: ${muted}; padding: 6px 4px; }
.diem-empty-day { color: ${muted}; font-size: 13px; }
.diem-message { padding: 18px 22px; color: ${danger}; font-size: 13px; }

.diem-button { background-color: transparent; background-image: none; box-shadow: none; border: 1px solid transparent; border-radius: 7px; padding: 6px 12px; min-height: 0; color: ${ink_soft}; font-size: 12px; }
.diem-button:hover { background-color: ${gold_soft}; color: ${gold_strong}; }
.diem-button:disabled { opacity: 0.45; }
.diem-button-primary { background-color: ${gold}; border-color: ${gold}; color: ${on_accent}; }
.diem-button-primary:hover { background-color: ${gold_strong}; border-color: ${gold_strong}; color: ${on_accent}; }
.diem-button-danger { color: ${danger}; }
.diem-button-danger:hover { background-color: ${danger}; color: ${on_accent}; }
.diem-seal-confirm { padding: 8px 20px; background-color: ${gold_soft}; border-bottom: 1px solid ${line}; }
.diem-seal-confirm-label { color: ${ink_soft}; font-size: 12px; }

.diem-view-scroll { background-color: ${paper}; }
.diem-view-content { padding: 22px 28px 48px 28px; }
.diem-view-head { margin-bottom: 0; }
.diem-view-title { font-family: "Noto Serif SC", "Songti SC", serif; font-size: 26px; font-weight: 600; color: ${ink}; }
.diem-panel { background-color: ${surface}; border: 1px solid ${line}; border-radius: 12px; padding: 16px 18px; }
.diem-flow { margin-bottom: 2px; }
.diem-date-group { margin-bottom: 0; }
.diem-date-heading { font-family: "Noto Serif SC", "Songti SC", serif; font-size: 16px; font-weight: 600; color: ${ink}; }
.diem-date-meta { color: ${muted}; font-size: 11px; }
.diem-tag-name { font-family: "Noto Serif SC", "Songti SC", serif; font-size: 15px; font-weight: 600; color: ${ink}; }
.diem-badge { background-color: ${surface}; border: 1px solid ${line_strong}; border-radius: 999px; color: ${gold_strong}; font-size: 10px; padding: 1px 7px; }
.diem-badge-confirmed { background-color: ${accent_soft}; border-color: transparent; color: ${ink_soft}; }
.diem-badge-muted { background-color: transparent; border-color: transparent; color: ${muted}; }
.diem-summary-card { background-color: ${gold_soft}; border: none; border-radius: 12px; padding: 14px 16px; margin-top: 0; }
.diem-empty-card { background-color: ${surface}; border: 1px solid ${line}; border-radius: 12px; padding: 18px 20px; }
.diem-empty-title { font-family: "Noto Serif SC", "Songti SC", serif; font-size: 15px; font-weight: 600; color: ${ink_soft}; }
.diem-empty-text { color: ${muted}; font-size: 12px; }
.diem-ai-status { color: ${ink_soft}; font-size: 12px; }
.diem-ai-status-error { color: ${danger}; }

.diem-section-head { margin-top: 0; }
.diem-section-title { font-family: "Noto Serif SC", "Songti SC", serif; font-size: 17px; font-weight: 600; color: ${ink}; }
.diem-kind { background-color: transparent; border: none; border-radius: 0; color: ${muted}; font-size: 10px; padding: 0 2px; }
.diem-tag-row { padding: 3px 0; }
.diem-tag-form { margin-top: 3px; }
.diem-summary-kind { color: ${gold_strong}; font-size: 11px; font-weight: 600; }
.diem-summary-body { color: ${ink}; font-size: 14px; }
.diem-timeline-fold { margin-top: 2px; }
.diem-fold-title { color: ${ink_soft}; font-size: 12px; }
.diem-timeline-list { padding: 0 0 6px 4px; }
.diem-timeline-entry { border-top: 1px solid ${line}; padding: 8px 0 6px 0; }
.diem-timeline-date { color: ${ink_soft}; font-size: 12px; font-weight: 600; }
.diem-timeline-body { color: ${ink}; font-size: 13px; }
.diem-editor { background-color: ${surface}; color: ${ink}; border-radius: 7px; padding: 6px; }
.diem-editor-scroll { border: 1px solid ${line}; border-radius: 7px; }
.diem-result-card { margin-top: 2px; }
.diem-result-head { background-color: transparent; background-image: none; box-shadow: none; border: none; padding: 0; min-height: 0; }
.diem-result-date { color: ${ink}; font-size: 13px; font-weight: 600; }
.diem-result-snippet { color: ${ink_soft}; font-size: 13px; }
.diem-result-body { color: ${ink}; font-size: 14px; }
.diem-tag-pill { background-color: ${gold_soft}; background-image: none; box-shadow: none; border: 1px solid transparent; border-radius: 999px; color: ${ink}; font-size: 12px; min-height: 0; padding: 4px 10px; }
.diem-tag-pill:hover { border-color: ${gold}; color: ${gold_strong}; }
.diem-line-panel { background-color: ${surface}; border: 1px solid ${line}; border-radius: 12px; margin-top: 0; padding: 14px 16px; }
.diem-line-title { font-family: "Noto Serif SC", "Songti SC", serif; font-size: 16px; font-weight: 600; color: ${ink}; }
.diem-tag-detail-title { font-family: "Noto Serif SC", "Songti SC", serif; font-size: 20px; font-weight: 600; color: ${ink}; }
.diem-tag-summary { background-color: ${gold_soft}; border: none; border-radius: 12px; padding: 12px 14px; }
.diem-tag-summary-body { color: ${ink}; font-size: 14px; }
.diem-history-branch { background-color: ${surface}; border: 1px solid ${line}; border-radius: 9px; margin-top: 4px; padding: 8px 10px; }
.diem-version-card { border-top: 1px solid ${line}; padding: 8px 0 4px 0; }
.diem-version-body { color: ${ink}; font-size: 13px; }
.diem-history-event { color: ${ink_soft}; font-size: 11px; }
.diem-management { padding-top: 2px; }

.diem-tab:focus-visible,
.diem-nav:focus-visible,
.diem-today-button:focus-visible,
.diem-day:focus-visible,
.diem-button:focus-visible,
.diem-event-action:focus-visible,
.diem-tag-pill:focus-visible,
.diem-result-head:focus-visible {
    outline-color: ${gold};
    outline-style: solid;
    outline-width: 2px;
    outline-offset: 1px;
}
"""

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

_CSS_TEMPLATE = Template(_CSS)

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
