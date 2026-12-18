"""Theme installation and live synchronization for the main window."""

from __future__ import annotations

import weakref
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gtk  # noqa: E402

from . import diagnostics, theme  # noqa: E402


APP_CSS_TEMPLATE = """
.chip { border-radius: 999px; padding: 2px 10px; min-height: 22px; background-color: alpha(currentColor, 0.08); border: 1px solid alpha(currentColor, 0.16); }
.tab-close { min-width: 16px; min-height: 16px; padding: 0; }
.right-tab { padding: 2px 8px; }
paned.tb-bar { border-bottom: 1px solid ${line}; }
.candidate-list row { padding: 4px 8px; }
.candidate-scroller { border: 1px solid ${line}; border-radius: 6px; background-color: ${surface_muted}; }
.position-btn { min-height: 22px; padding: 1px 8px; }
.position-compact { min-height: 20px; padding: 1px 5px; font-size: 0.86em; }
.position-sep { opacity: 0.65; }
button.position-btn:checked { background-image: none; background-color: ${accent}; color: ${on_accent}; }
paned.tb-bar > separator { min-width: 1px; min-height: 1px; padding: 0; border: 0; margin: 0; background-color: ${line}; }
.semantic-star { font-size: 1.25em; min-width: 26px; padding: 0 4px; }
.status-label { font-size: 0.98em; font-weight: 700; }
.self-ref { font-weight: 700; color: ${accent}; }
.jump-target { font-weight: 700; }
.triple-frame { border: 1px solid ${line}; border-radius: 10px; padding: 2px 3px; }
.triple-frame entry { border: none; box-shadow: none; background: transparent; }
row.kb-tag-hit { background-color: ${row_hit}; color: ${ink}; }
row.kb-tag-hit:selected { background-color: ${row_hit_selected}; color: ${ink}; }
.repeat-folder-mask { background-color: ${surface_muted}; }
row.kb-tag-hit .repeat-folder-mask { background-color: ${row_hit}; }
row.kb-tag-hit:selected .repeat-folder-mask { background-color: ${row_hit_selected}; }
row.kb-tag-hit label, row.kb-tag-hit image, row.kb-tag-hit:selected label, row.kb-tag-hit:selected image { color: ${ink}; }
.match-badge { font-size: 0.82em; padding: 0 5px; border-radius: 4px; background-color: alpha(currentColor, 0.10); }
.opener-rank { font-size: 0.82em; padding: 1px 6px; border-radius: 6px; border: 1px solid alpha(currentColor, 0.25); background-color: alpha(currentColor, 0.06); }
.opener-row { padding: 2px 4px; border-radius: 5px; }
.opener-row:hover { background-color: alpha(currentColor, 0.06); }
.opener-add { min-height: 22px; padding: 0; }
.batch-row { padding: 3px 8px; border-radius: 6px; }
.batch-row:checked { background-image: none; background-color: alpha(${accent}, 0.28); }
.chip.batch-selected { background-image: none; background-color: alpha(${accent}, 0.28); }
popover.app-menu { background-color: ${surface}; color: ${ink}; }
popover.app-menu button { color: ${ink}; }
popover.app-menu button:hover { color: ${ink}; }
"""


class ThemeMixin:
    """Own the shared token provider and notify theme-aware surfaces."""

    def _setup_theme_providers(self) -> None:
        self._theme_connections: list[tuple[object, int]] = []
        self._applying_theme = False
        self._resolved_theme = "light"
        self.add_css_class("category-window")
        self._theme_provider = Gtk.CssProvider()
        self._app_style_provider = Gtk.CssProvider()
        self._font_provider = Gtk.CssProvider()
        display = Gdk.Display.get_default()
        if display is not None:
            # Theme rules sit above the system theme but below the app's
            # widget-specific rules; the font provider stays highest so the
            # global ``*`` font-size rule cannot be overridden by a theme rule.
            Gtk.StyleContext.add_provider_for_display(
                display,
                self._theme_provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION - 1,
            )
            Gtk.StyleContext.add_provider_for_display(
                display,
                self._app_style_provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
            )
            Gtk.StyleContext.add_provider_for_display(
                display,
                self._font_provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1,
            )
        self.connect("destroy", self._disconnect_theme_watch)

    @property
    def resolved_theme(self) -> str:
        """The concrete palette currently in force (``light``/``dark``)."""
        return getattr(self, "_resolved_theme", "light")

    def _apply_theme(self) -> None:
        if getattr(self, "_applying_theme", False):
            return
        self._applying_theme = True
        try:
            mode = theme.resolve_mode(self.config.theme)
            self._resolved_theme = mode
            self._theme_provider.load_from_string(theme.gtk_theme_css(mode))
            self._app_style_provider.load_from_string(
                theme.render_css(APP_CSS_TEMPLATE, mode)
            )
            self._set_gtk_theme_preference(mode)
            self._sync_theme_surfaces()
            self._sync_theme_watch()
        finally:
            self._applying_theme = False

    def _set_gtk_theme_preference(self, mode: str) -> None:
        try:
            settings = Gtk.Settings.get_default()
            if settings is not None:
                settings.set_property(
                    "gtk-application-prefer-dark-theme", mode == theme.THEME_DARK
                )
        except Exception as exc:
            diagnostics.report_exception(
                "ThemeMixin._set_gtk_theme_preference", exc, level="debug"
            )

    def _sync_theme_surfaces(self) -> None:
        # Keep the wrappers alive for the duration of the walk. Gtk hands back
        # temporary PyGObject wrappers; remembering only id() lets their
        # addresses be reused and makes the walk silently skip live children.
        seen: dict[int, Any] = {}

        def sync(widget: Any, label: str) -> None:
            if widget is None:
                return
            ident = id(widget)
            if ident in seen:
                return
            seen[ident] = widget
            for method_name, suffix in (
                ("apply_theme", "widget"),
                ("apply_preview_theme", "preview"),
            ):
                method = getattr(widget, method_name, None)
                if not callable(method):
                    continue
                try:
                    method()
                except Exception as exc:
                    diagnostics.report_exception(
                        f"ThemeMixin._sync_theme_surfaces.{label}.{suffix}",
                        exc,
                        level="debug",
                    )
            if not isinstance(widget, Gtk.Widget):
                return
            child = widget.get_first_child()
            while child is not None:
                sync(child, label)
                child = child.get_next_sibling()

        for index, tab in enumerate(getattr(self, "tabs", ())):
            for key in ("page", "multae", "editor"):
                sync(tab.get(key), f"tab{index}.{key}")
        sync(getattr(self, "graph_view", None), "graph")
        alive: list[weakref.ReferenceType[Any]] = []
        for ref in getattr(self, "_tag_note_editors", ()):
            widget = ref()
            if widget is None:
                continue
            alive.append(ref)
            sync(widget, "tag_note")
        self._tag_note_editors = alive

    def _sync_theme_watch(self) -> None:
        if self.config.theme == theme.THEME_SYSTEM:
            if not self._theme_connections:
                self._theme_connections = theme.system_theme_connections(
                    self._on_system_theme_changed
                )
        elif self._theme_connections:
            theme.disconnect_connections(self._theme_connections)

    def _on_system_theme_changed(self) -> None:
        if self.config.theme == theme.THEME_SYSTEM and not self._applying_theme:
            self._apply_theme()

    def _disconnect_theme_watch(self, *_args: Any) -> None:
        if getattr(self, "_theme_connections", None):
            theme.disconnect_connections(self._theme_connections)
