from __future__ import annotations

from category_app.multae_embed import MultaeEmbedMixin


class _Widget:
    def __init__(self, *, visible: bool = True, sensitive: bool = True, active: bool = False) -> None:
        self.visible = visible
        self.sensitive = sensitive
        self.active = active

    def set_visible(self, visible: bool) -> None:
        self.visible = visible

    def get_visible(self) -> bool:
        return self.visible

    def set_sensitive(self, sensitive: bool) -> None:
        self.sensitive = sensitive

    def get_sensitive(self) -> bool:
        return self.sensitive

    def set_active(self, active: bool) -> None:
        self.active = active

    def get_active(self) -> bool:
        return self.active


class _Paned(_Widget):
    def __init__(self) -> None:
        super().__init__()
        self.position = 0

    def set_position(self, position: int) -> None:
        self.position = position


class _View(MultaeEmbedMixin):
    def __init__(
        self,
        *,
        read_only: bool = False,
        lock_title: bool = False,
        show_editor: bool = False,
    ) -> None:
        self.read_only = read_only
        self.lock_title = lock_title
        self.show_editor = show_editor
        self._editor_head = _Widget()
        self._title_entry = _Widget()
        self._toolbar = _Widget()
        self._pool_panel = _Widget()
        self._outline_panel = _Widget()
        self._editor_panel = _Widget()
        self._vim_status = _Widget()
        self._preview_panel = _Widget()
        self._workspace_paned = _Paned()
        self._outline_button = _Widget(active=True)
        self._editor_expanded = False
        self._preview_expanded = True
        self._mode_syncing = False
        self._pane_state_calls = 0
        self._save_calls = 0

    def _apply_pane_state(self) -> None:
        self._pane_state_calls += 1

    def _save_text(self) -> None:
        self._save_calls += 1


def test_show_editor_opens_the_editor_without_the_outline() -> None:
    view = _View(show_editor=True, lock_title=True)
    view._apply_embed_options()

    assert view._editor_expanded
    assert view._preview_expanded
    assert view._pane_state_calls == 1
    assert not view._outline_panel.visible
    assert not view._outline_button.active
    assert not view._editor_head.visible
    assert not view._title_entry.sensitive
    assert view._toolbar.visible
    assert view._editor_panel.visible
    assert not view._mode_syncing


def test_read_only_takes_precedence_over_editor_layout() -> None:
    view = _View(read_only=True, lock_title=True, show_editor=True)
    view._apply_embed_options()

    assert not view._toolbar.visible
    assert not view._pool_panel.visible
    assert not view._outline_panel.visible
    assert not view._editor_panel.visible
    assert not view._vim_status.visible
    assert view._workspace_paned.position == 0
    assert view._preview_panel.visible
    assert view._outline_button.active
    assert view._pane_state_calls == 0
    assert not view._editor_head.visible
    assert not view._title_entry.sensitive


def test_save_is_disabled_for_read_only_embeds() -> None:
    editable = _View()
    editable.save()
    assert editable._save_calls == 1

    read_only = _View(read_only=True)
    read_only.save()
    assert read_only._save_calls == 0
