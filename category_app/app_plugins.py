"""插件页面装载、打开与刷新。"""

from __future__ import annotations

from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

from . import notes_plugin  # noqa: E402
from .app_host import WindowHost  # noqa: E402
from .commands import Command  # noqa: E402
from .plugin_api import PageContext, PageSpec  # noqa: E402


class PluginPagesMixin:
    """Plugin page lifecycle for :class:`category_app.app.Window`."""
    def load_plugins(self) -> None:
        """Activate installed plugins once, after the window exists."""
        if self._plugins_loaded:
            return
        self._plugins_loaded = True
        loaded, failures = self._plugin_manager.load(
            WindowHost(self), builtins=[notes_plugin]
        )
        for spec in self._plugin_manager.pages.all():
            command_id = f"plugin_page:{spec.ident}"
            if self._commands.get(command_id) is None:
                self._commands.add(
                    Command(
                        command_id,
                        f"打开插件页面：{spec.title}",
                        lambda sid=spec.ident: self._open_plugin_page(sid),
                        detail="插件页面",
                    )
                )
        if failures:
            detail = "；".join(f"{item.name}: {item.error}" for item in failures)
            self.status.set_text(f"插件加载失败（{len(failures)}）：{detail}")
        elif loaded:
            self.status.set_text(f"已加载 {len(loaded)} 个插件")
        self.refresh_plugin_pages()


    def _build_plugin_page(
        self, page_id: str
    ) -> tuple[PageSpec, Gtk.Widget, Callable[[], Gtk.Widget] | None] | None:
        spec = self._plugin_manager.pages.get(str(page_id))
        if spec is None:
            self.status.set_text(f"插件页面不存在：{page_id}")
            return None
        try:
            result = spec.factory(PageContext(spec.plugin_name, WindowHost(self)))
        except Exception as exc:
            self._error(f"打开插件页面失败：{exc}")
            return None
        side = None
        page = result
        if isinstance(result, tuple) and len(result) == 2:
            page, side = result
        if not isinstance(page, Gtk.Widget):
            self._error("插件页面工厂必须返回 Gtk.Widget 或 (Gtk.Widget, side_factory)")
            return None
        return spec, page, side


    def _plugin_refresh(self, page_id: str):
        return lambda: self._refresh_plugin_page(page_id)


    def _open_plugin_page(self, page_id: str) -> bool:
        built = self._build_plugin_page(page_id)
        if built is None:
            return False
        spec, page, side = built
        self._new_tab(
            spec.title,
            f"plugin:{spec.ident}",
            page,
            side=side,
            on_refresh=self._plugin_refresh(spec.ident),
            on_close=spec.on_close,
            plugin_page=spec.ident,
        )
        return True


    def _refresh_plugin_page(self, page_id: str) -> bool:
        built = self._build_plugin_page(page_id)
        if built is None:
            return False
        spec, page, side = built
        self._replace_current(
            spec.title,
            f"plugin:{spec.ident}",
            page,
            record=False,
            side=side,
            on_refresh=self._plugin_refresh(spec.ident),
            on_close=spec.on_close,
            plugin_page=spec.ident,
        )
        self.status.set_text("已刷新插件页面")
        return True
