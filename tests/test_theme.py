from __future__ import annotations

from types import SimpleNamespace

from category_app import app_theme
from category_app import config as config_module
from category_app import theme
from category_app.app_host import WindowHost
from category_app.app_theme import ThemeMixin


class _FakeWidget:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.first_child: _FakeWidget | None = None
        self.next_sibling: _FakeWidget | None = None

    def get_first_child(self) -> _FakeWidget | None:
        return self.first_child

    def get_next_sibling(self) -> _FakeWidget | None:
        return self.next_sibling


class _FakePage(_FakeWidget):
    def apply_theme(self) -> None:
        self.calls.append("theme")


class _FakePreview(_FakeWidget):
    def apply_preview_theme(self) -> None:
        self.calls.append("preview")


def test_normalize_mode_accepts_case_and_rejects_unknown_values() -> None:
    assert theme.normalize_mode(" DARK ") == "dark"
    assert theme.normalize_mode("Light") == "light"
    assert theme.normalize_mode("system") == "system"
    assert theme.normalize_mode("sepia") == "system"
    assert theme.normalize_mode(None) == "system"


def test_resolve_mode_uses_system_preference_only_for_system(
    monkeypatch,
) -> None:
    monkeypatch.setattr(theme, "system_mode", lambda: "dark")

    assert theme.resolve_mode("system") == "dark"
    assert theme.resolve_mode("light") == "light"
    assert theme.resolve_mode("dark") == "dark"


def test_palettes_are_complete_and_render_without_placeholders() -> None:
    assert set(theme.LIGHT) == set(theme.DARK)
    css = theme.render_css("body { color: ${ink}; background: ${paper}; }", "dark")
    assert theme.DARK["ink"] in css
    assert theme.DARK["paper"] in css
    assert "${" not in css

    gtk_css = theme.gtk_theme_css("dark")
    assert "window.category-window" in gtk_css
    assert "${" not in gtk_css


def test_web_tokens_use_semantic_names() -> None:
    tokens = theme.web_tokens("dark", "--ui-")
    assert f"--ui-ink: {theme.DARK['ink']};" in tokens
    assert f"--ui-line-strong: {theme.DARK['line_strong']};" in tokens


def test_source_style_schemes_prefer_the_resolved_mode() -> None:
    assert theme.source_style_scheme_names("dark")[:2] == (
        "Adwaita-dark",
        "classic-dark",
    )
    assert theme.source_style_scheme_names("light")[:2] == ("Adwaita", "classic")


def test_theme_sync_walks_nested_widgets_and_deduplicates(monkeypatch) -> None:
    # Gtk returns temporary PyGObject wrappers for children.  This fake tree
    # reproduces the shape that matters: a plugin page embedding a preview.
    monkeypatch.setattr(app_theme.Gtk, "Widget", _FakeWidget)
    page = _FakePage()
    nested = _FakePreview()
    page.first_child = nested
    host = SimpleNamespace(
        tabs=[
            {"page": page, "multae": None, "editor": None},
            {"page": page, "multae": nested, "editor": None},
        ],
        graph_view=None,
        _tag_note_editors=[],
    )

    ThemeMixin._sync_theme_surfaces(host)

    assert page.calls == ["theme"]
    assert nested.calls == ["preview"]


def test_configured_mode_reads_config_and_falls_back(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        config_module, "Config", lambda: SimpleNamespace(theme="dark")
    )
    assert theme.configured_mode() == "dark"

    def fail() -> None:
        raise RuntimeError("no config")

    monkeypatch.setattr(config_module, "Config", fail)
    assert theme.configured_mode() == theme.THEME_DEFAULT


def test_window_host_exposes_current_theme() -> None:
    host = WindowHost(SimpleNamespace(resolved_theme="dark"))

    assert host.theme == "dark"
    assert host.theme_tokens() == theme.DARK
