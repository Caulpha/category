"""Embedded-mode options for the ``.multae`` view."""

from __future__ import annotations


class MultaeEmbedMixin:
    """Apply plugin-page embedding parameters to a ``MultaeView``."""

    def _apply_embed_options(self) -> None:
        """Configure read-only, title-locked, and editor-first embedded views."""
        if self.lock_title:
            if self._editor_head is not None:
                self._editor_head.set_visible(False)
            if self._title_entry is not None:
                self._title_entry.set_sensitive(False)
        if self.read_only:
            for widget in (
                self._toolbar,
                self._pool_panel,
                self._outline_panel,
                self._editor_panel,
                self._vim_status,
            ):
                if widget is not None:
                    widget.set_visible(False)
            if self._workspace_paned is not None:
                self._workspace_paned.set_position(0)
            return
        if self.show_editor:
            self._editor_expanded = True
            self._preview_expanded = True
            self._apply_pane_state()
            # Daily writing needs the editor's width more than the outline
            # column.  Keep the toolbar toggle available so readers can still
            # reveal the outline when they want it.
            if self._outline_panel is not None:
                self._outline_panel.set_visible(False)
            if self._outline_button is not None:
                self._mode_syncing = True
                try:
                    self._outline_button.set_active(False)
                finally:
                    self._mode_syncing = False

    def save(self) -> None:
        """Public save entry point for embedded pages."""
        if not self.read_only:
            self._save_text()
