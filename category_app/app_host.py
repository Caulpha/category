"""插件看到的窄窗口适配器。"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Callable

from . import db, notes, service, theme

if TYPE_CHECKING:
    from .app import Window


class WindowHost:
    """Narrow adapter exposed to plugins instead of the GTK window.

    Keep this class boring: every method here is part of the plugin contract,
    and changing it needs a compatibility story.
    """

    def __init__(self, window: Window) -> None:
        self._window = window

    def open_file(self, file_id: int, *, new_tab: bool = True) -> None:
        if new_tab:
            self._window._open_file_new_tab(int(file_id))
        else:
            self._window._open_file(int(file_id))

    def open_tag(self, tag_id: int, *, new_tab: bool = True) -> None:
        if new_tab:
            self._window._open_tag_new_tab(int(tag_id))
        else:
            self._window._open_tag(int(tag_id))

    def open_editor(self, path: str) -> None:
        self._window._open_editor(path)

    def open_multae(self, path: str) -> None:
        self._window._open_multae(path)

    def embed_multae(
        self,
        path: str,
        *,
        read_only: bool = False,
        lock_title: bool = False,
        show_editor: bool = False,
        on_saved: Callable[[], None] | None = None,
    ) -> object:
        from .multae_view import MultaeView

        return MultaeView(
            self._window,
            path,
            read_only=read_only,
            lock_title=lock_title,
            show_editor=show_editor,
            on_saved=on_saved,
        )

    def open_page(self, page_id: str) -> None:
        self._window._open_plugin_page(page_id)

    def list_tags(self) -> list[dict[str, object]]:
        with db.connect() as conn:
            return service.list_tags(conn)

    def list_files(self) -> list[dict[str, object]]:
        with db.connect() as conn:
            return service.list_files(conn)

    def plugin_settings(self, name: str) -> dict[str, object]:
        return self._window.config.plugin_settings(str(name))

    def update_plugin_settings(self, name: str, values: dict[str, object]) -> None:
        self._window.config.update_plugin_settings(str(name), dict(values))
        self._window._refresh_multae_plugin_actions()

    def create_multae_note(
        self,
        path: str,
        *,
        copy_tags: bool = True,
        copy_edges: bool = True,
        tag_id: int | None = None,
        file_id: int | None = None,
    ) -> str:
        if file_id is None:
            file_id = self._window.file_id_for_path(Path(path))
        target = notes.create_note(
            path,
            file_id=file_id,
            copy_tags=copy_tags,
            copy_edges=copy_edges,
            tag_id=tag_id,
        )
        self._window._open_multae(target)
        return str(target)

    def refresh(self) -> None:
        self._window._refresh_current_tab()

    def notify(self, message: str) -> None:
        self._window.status.set_text(str(message))

    @property
    def theme(self) -> str:
        return self._window.resolved_theme

    def theme_tokens(self) -> dict[str, str]:
        return theme.palette(self._window.resolved_theme)
