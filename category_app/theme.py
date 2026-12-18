"""Shared colour tokens and light/dark theme resolution.

The palette comes from the web reader's warm paper / green / gold system so
the desktop shell, editor previews, graph view and PWA can speak one visual
language.  GTK has no CSS custom properties, so callers render CSS with the
``${token}`` template helper; HTML/WebKit surfaces use CSS custom properties.

This module deliberately has no top-level GI imports: tests and the config
loader can use it without a display.
"""

from __future__ import annotations

import os
from string import Template
from typing import Any

from . import diagnostics


THEME_SYSTEM = "system"
THEME_LIGHT = "light"
THEME_DARK = "dark"
THEME_MODES = (THEME_SYSTEM, THEME_LIGHT, THEME_DARK)
THEME_DEFAULT = THEME_SYSTEM
THEME_LABELS = {
    THEME_SYSTEM: "跟随系统",
    THEME_LIGHT: "浅色",
    THEME_DARK: "深色",
}


# Keep the accessible warm-paper light palette from the web reader, and use a
# dark warm-charcoal counterpart instead of an inverted light theme.  Tokens
# ending in ``_rgb`` exist for rgba()/alpha variants in CSS.
LIGHT: dict[str, str] = {
    "paper": "#f5f1e8",
    "paper_deep": "#ebe4d6",
    "surface": "#fffdf8",
    "surface_muted": "#faf7ef",
    "ink": "#20302d",
    "ink_soft": "#40504b",
    "muted": "#74807a",
    "line": "#ddd5c5",
    "line_strong": "#c8beab",
    "accent": "#235e57",
    "accent_strong": "#184b45",
    "accent_soft": "#dcece7",
    "on_accent": "#fffdf8",
    "gold": "#b68137",
    "gold_strong": "#8a5230",
    "gold_soft": "#f4e8cc",
    "danger": "#a63e2f",
    "danger_soft": "#fbeae6",
    "selection": "#cfe3dd",
    "row_hit": "#dcebe5",
    "row_hit_selected": "#c7dfd7",
    "code_bg": "#f4f0e5",
    "tip_bg": "#20302d",
    "tip_ink": "#fffdf8",
    "shadow": "rgba(31, 42, 34, 0.08)",
    "shadow_soft": "rgba(31, 42, 34, 0.05)",
    "paper_rgb": "245, 241, 232",
    "ink_rgb": "32, 48, 45",
    "accent_rgb": "35, 94, 87",
    "gold_rgb": "182, 129, 55",
    "danger_rgb": "166, 62, 47",
}

DARK: dict[str, str] = {
    "paper": "#181916",
    "paper_deep": "#11120f",
    "surface": "#22231f",
    "surface_muted": "#1c1d19",
    "ink": "#ece7da",
    "ink_soft": "#c9c2b3",
    "muted": "#9c9587",
    "line": "#3a3934",
    "line_strong": "#56554b",
    "accent": "#84bdab",
    "accent_strong": "#a5d1c1",
    "accent_soft": "#2b453e",
    "on_accent": "#10211c",
    "gold": "#d5a25c",
    "gold_strong": "#f0bd75",
    "gold_soft": "#493a24",
    "danger": "#e28675",
    "danger_soft": "#4b2c27",
    "selection": "#33574f",
    "row_hit": "#2a423c",
    "row_hit_selected": "#36594f",
    "code_bg": "#1b1c18",
    "tip_bg": "#ece7da",
    "tip_ink": "#181916",
    "shadow": "rgba(0, 0, 0, 0.42)",
    "shadow_soft": "rgba(0, 0, 0, 0.28)",
    "paper_rgb": "24, 25, 22",
    "ink_rgb": "236, 231, 218",
    "accent_rgb": "132, 189, 171",
    "gold_rgb": "214, 164, 94",
    "danger_rgb": "229, 138, 120",
}

PALETTES = {THEME_LIGHT: LIGHT, THEME_DARK: DARK}


def normalize_mode(value: object) -> str:
    """Return a supported mode, falling back to ``system``."""
    if isinstance(value, str):
        cleaned = value.strip().lower()
        if cleaned in THEME_MODES:
            return cleaned
    return THEME_DEFAULT


def _gnome_color_scheme() -> str | None:
    try:
        from gi.repository import Gio
    except Exception:
        return None
    for schema in ("org.gnome.desktop.interface", "org.freedesktop.appearance"):
        try:
            settings = Gio.Settings.new(schema)
            value = settings.get_string("color-scheme")
        except Exception:
            continue
        if value == "prefer-dark":
            return THEME_DARK
        if value == "prefer-light":
            return THEME_LIGHT
        return None
    return None


def _gtk_theme_name() -> str | None:
    try:
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk
    except Exception:
        return None
    try:
        settings = Gtk.Settings.get_default()
        return str(settings.get_property("gtk-theme-name") or "")
    except Exception:
        return None


def system_mode() -> str:
    """Resolve the desktop's current light/dark preference.

    GNOME's color-scheme preference is authoritative; GTK theme names and
    GTK_THEME are fallbacks for desktops that only expose a dark variant.
    """
    gnome = _gnome_color_scheme()
    if gnome is not None:
        return gnome
    name = (_gtk_theme_name() or "").lower()
    if "dark" in name:
        return THEME_DARK
    env = os.environ.get("GTK_THEME", "").lower()
    if "dark" in env:
        return THEME_DARK
    return THEME_LIGHT


def configured_mode() -> str:
    """Read the saved UI theme, falling back to ``system`` when unavailable."""
    try:
        from .config import Config

        return Config().theme
    except Exception:
        return THEME_DEFAULT


def resolve_mode(mode: object) -> str:
    """Resolve a stored mode to the concrete ``light``/``dark`` palette."""
    normalized = normalize_mode(mode)
    if normalized == THEME_SYSTEM:
        return system_mode()
    return normalized


def palette(mode: object) -> dict[str, str]:
    """Return a copy of the concrete palette for *mode*."""
    resolved = resolve_mode(mode)
    return dict(PALETTES[resolved])


def render_css(template: str, mode: object) -> str:
    """Expand ``${token}`` placeholders in a GTK CSS template."""
    return Template(template).substitute(palette(mode))


def source_style_scheme_names(mode: object) -> tuple[str, ...]:
    """GtkSourceView style schemes to try for the resolved light/dark mode."""
    if resolve_mode(mode) == THEME_DARK:
        return ("Adwaita-dark", "classic-dark", "Adwaita")
    return ("Adwaita", "classic")


def web_tokens(mode: object, prefix: str = "--cat-") -> str:
    """Return a CSS custom-property block for HTML/WebKit surfaces."""
    tokens = palette(mode)
    declarations = []
    for key, value in tokens.items():
        declarations.append(f"{prefix}{key.replace('_', '-')}: {value};")
    return ":root {\n  " + "\n  ".join(declarations) + "\n}"


def gtk_theme_css(mode: object) -> str:
    """Application-wide GTK styles with the shared palette."""
    template = """
/* Shared Category visual system.  These rules sit above the system theme
   while still leaving native widgets to follow the chosen light/dark variant. */
window.category-window {
  background-color: ${paper};
  color: ${ink};
}
window.category-window .dim-label {
  color: ${muted};
}
.category-titlebar {
  background-color: ${paper};
  color: ${ink};
}
.titlebar-divider {
  min-width: 1px;
  min-height: 18px;
  margin: 0 4px;
  background-color: ${line};
  border-radius: 1px;
}
.category-titlebar button.flat {
  color: ${ink_soft};
  border-radius: 7px;
  min-width: 26px;
  min-height: 26px;
}
.category-titlebar button.flat:hover {
  background-color: alpha(${ink}, 0.08);
  color: ${ink};
}
.category-titlebar button.flat:checked {
  background-color: ${accent_soft};
  color: ${accent_strong};
}
.category-sidebar {
  background-color: ${surface_muted};
  border-right: 1px solid ${line};
}
.category-center {
  background-color: ${surface};
}
.category-right {
  background-color: ${surface_muted};
  border-left: 1px solid ${line};
}
.category-status {
  color: ${muted};
}
.category-tabbar {
  background-color: transparent;
}
.tab-chip {
  border-radius: 8px;
  border: 1px solid alpha(${ink}, 0.16);
  background-color: alpha(${ink}, 0.05);
  padding: 0 2px;
  margin: 0 2px;
}
.tab-chip-active {
  background-color: ${accent_soft};
  border-color: ${accent};
  color: ${accent_strong};
}
.settings-page {
  background-color: ${paper};
}
.settings-card {
  background-color: ${surface};
  border: 1px solid ${line};
  border-radius: 10px;
}
.settings-card expander {
  padding: 4px 10px;
  background-color: transparent;
}
.settings-card expander > title {
  font-weight: 600;
  color: ${ink_soft};
}
.settings-page .settings-hint {
  color: ${muted};
}
.empty-state {
  background-color: ${surface};
  border: 1px solid ${line};
  border-radius: 16px;
  padding: 28px 36px;
}
.empty-state-icon {
  color: ${accent};
}
.empty-state-title {
  font-size: 1.45em;
  font-weight: 700;
  color: ${ink};
}
.empty-state-hint {
  color: ${muted};
}
.appearance-choice-row button {
  border-radius: 7px;
  background-image: none;
  border: 1px solid ${line};
  background-color: ${surface};
  color: ${ink_soft};
  padding: 4px 12px;
}
.appearance-choice-row button:hover {
  background-color: ${surface_muted};
}
.appearance-choice-row button:checked {
  background-color: ${accent};
  border-color: ${accent};
  color: ${on_accent};
}
button.suggested-action {
  background-image: none;
  background-color: ${accent};
  color: ${on_accent};
  border-color: ${accent};
}
button.suggested-action:hover {
  background-color: ${accent_strong};
  border-color: ${accent_strong};
}
button.suggested-action:active {
  background-color: ${accent_strong};
  border-color: ${accent_strong};
}
button.suggested-action:disabled {
  background-color: ${accent_soft};
  border-color: ${line};
  color: ${muted};
}
button.destructive-action {
  background-image: none;
  background-color: ${danger};
  color: ${on_accent};
  border-color: ${danger};
}
button.destructive-action:hover {
  background-color: ${danger};
  border-color: ${danger};
}
.category-sidebar listbox row:selected {
  background-color: ${accent_soft};
  color: ${ink};
}
.category-right label.heading,
.category-sidebar label.heading {
  color: ${ink_soft};
}
.category-titlebar button.suggested-action {
  background-image: none;
  background-color: ${accent};
  color: ${on_accent};
}
"""
    return render_css(template, mode)


def system_theme_connections(callback: Any) -> list[tuple[object, int]]:
    """Connect *callback* to desktop colour-scheme changes, when available.

    Returns ``(settings, handler_id)`` pairs the caller can disconnect later.
    Missing GI schemas or a headless test session simply yield an empty list.
    """
    connections: list[tuple[object, int]] = []

    def changed(*_args: Any) -> None:
        try:
            callback()
        except Exception as exc:
            diagnostics.report_exception("theme.system_callback", exc, level="debug")

    try:
        from gi.repository import Gio

        settings = Gio.Settings.new("org.gnome.desktop.interface")
        handler = settings.connect("changed::color-scheme", changed)
        connections.append((settings, handler))
    except Exception as exc:
        diagnostics.report_exception(
            "theme.system_theme_connections.gnome", exc, level="debug"
        )
    try:
        from gi.repository import Gtk

        gtk_settings = Gtk.Settings.get_default()
        if gtk_settings is not None:
            handler = gtk_settings.connect(
                "notify::gtk-theme-name", changed
            )
            connections.append((gtk_settings, handler))
    except Exception as exc:
        diagnostics.report_exception(
            "theme.system_theme_connections.gtk", exc, level="debug"
        )
    return connections


def disconnect_connections(connections: list[tuple[object, int]]) -> None:
    """Best-effort disconnect for :func:`system_theme_connections`."""
    for settings, handler in connections:
        try:
            settings.disconnect(handler)
        except Exception as exc:
            diagnostics.report_exception(
                "theme.disconnect_connections", exc, level="debug"
            )
    connections.clear()
