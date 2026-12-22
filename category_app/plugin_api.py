"""Stable extension points for Category plugins.

Plugins are ordinary Python distributions that expose an ``activate(context)``
callable through the ``category.plugins`` entry-point group.  A plugin talks to
the application through :class:`Host`; it never receives the GTK window itself.
That boundary is intentionally small so the window can keep changing without
breaking third-party plugins.
"""

from __future__ import annotations

import importlib.metadata
import re
from dataclasses import dataclass, field
from typing import Callable, Iterable, Protocol, runtime_checkable

from .commands import Command, CommandRegistry
from . import diagnostics

API_VERSION = 1
API_REVISION = "1.5"


@runtime_checkable
class PageHost(Protocol):
    """The small service surface available to a page.

    Internal pages and plugin pages should both use these intents instead of
    reaching into the window.  ``Host`` below adds the one method only a
    top-level plugin command may need: opening another plugin page.
    """

    def open_file(self, file_id: int, *, new_tab: bool = True) -> None:
        ...

    def open_tag(self, tag_id: int, *, new_tab: bool = True) -> None:
        ...

    def open_editor(self, path: str) -> None:
        ...

    def open_multae(self, path: str) -> None:
        ...

    def embed_multae(
        self,
        path: str,
        *,
        read_only: bool = False,
        lock_title: bool = False,
        show_editor: bool = False,
        on_saved: Callable[[], None] | None = None,
    ) -> object:
        """Return an embedded .multae editor widget for *path*.

        The object is a GTK widget exposing ``dirty`` and ``save()``; a plugin
        page may implement :class:`PageDocument` by delegating to it.
        """
        ...

    def refresh(self) -> None:
        ...

    def notify(self, message: str) -> None:
        ...

    def list_tags(self) -> list[dict[str, object]]:
        """Return tag rows (tag_id, tag_name) for plugin pages."""
        ...

    def plugin_settings(self, name: str) -> dict[str, object]:
        """Return this plugin's persisted settings."""
        ...

    def update_plugin_settings(self, name: str, values: dict[str, object]) -> None:
        """Merge *values* into this plugin's settings and persist them."""
        ...

    @property
    def theme(self) -> str:
        """The concrete theme in force, either ``light`` or ``dark``."""
        ...

    def theme_tokens(self) -> dict[str, str]:
        """Return the current colour tokens for plugin styles.

        Keys use the shared semantic names (``paper``, ``surface``, ``ink``,
        ``accent``, ``gold``, ...); page styles should prefer these over
        hard-coded colours so the plugin follows the application theme.
        """
        ...


@runtime_checkable
class PageDocument(Protocol):
    """A plugin page that owns an editable document."""

    @property
    def dirty(self) -> bool:
        ...

    def save(self) -> None:
        ...


@runtime_checkable
class PageViewControls(Protocol):
    """Optional page capability for the editor/preview toggle shortcuts.

    A page that embeds a document editor can expose these two methods so
    ``Ctrl+E`` and ``Ctrl+Q`` reach it even though the tab is a plugin page.
    Return ``False`` when the page cannot toggle the requested pane.
    """

    def toggle_editor(self) -> bool:
        ...

    def toggle_preview(self) -> bool:
        ...


@runtime_checkable
class Host(PageHost, Protocol):
    """The application services a plugin command is allowed to call.

    This protocol is the contract.  It is deliberately made of intents (open,
    refresh, notify) rather than widgets or database handles.
    """

    def open_page(self, page_id: str) -> None:
        ...

    def list_files(self) -> list[dict[str, object]]:
        """Return file rows (file_id, root_key, rel_path, original_name, mime)."""
        ...

    def create_multae_note(
        self,
        path: str,
        *,
        copy_tags: bool = True,
        copy_edges: bool = True,
        tag_id: int | None = None,
        file_id: int | None = None,
    ) -> str:
        """Create a note document beside *path* and return its path."""
        ...


@dataclass(frozen=True)
class PageSpec:
    """A page factory contributed by a plugin."""

    ident: str
    plugin_name: str
    title: str
    factory: Callable[["PageContext"], object]
    on_close: Callable[[], bool | None] | None = None


@dataclass
class PageContext:
    """Context passed to a page factory when the page is opened."""

    plugin_name: str
    host: PageHost


@dataclass(frozen=True)
class MultaeActionSpec:
    """A toolbar action contributed by a plugin for ``.multae`` pages."""

    ident: str
    plugin_name: str
    title: str
    run: Callable[["MultaeActionContext"], None]
    enabled: Callable[[], bool] | None = None


@dataclass(frozen=True)
class MultaeActionContext:
    """Data handed to a multae toolbar action when it runs."""

    plugin_name: str
    path: str
    file_id: int | None


class MultaeActionRegistry:
    """Registry of multae toolbar actions, separate from pages/commands."""

    def __init__(self) -> None:
        self._actions: dict[str, MultaeActionSpec] = {}

    def add(self, action: MultaeActionSpec) -> MultaeActionSpec:
        if action.ident in self._actions:
            raise ValueError(f"duplicate multae action id: {action.ident}")
        self._actions[action.ident] = action
        return action

    def all(self) -> list[MultaeActionSpec]:
        return list(self._actions.values())

    def ids(self) -> tuple[str, ...]:
        return tuple(self._actions)


class PageRegistry:
    """Registry of plugin pages, separate from commands."""

    def __init__(self) -> None:
        self._pages: dict[str, PageSpec] = {}

    def add(self, page: PageSpec) -> PageSpec:
        if page.ident in self._pages:
            raise ValueError(f"duplicate page id: {page.ident}")
        self._pages[page.ident] = page
        return page

    def get(self, ident: str) -> PageSpec | None:
        return self._pages.get(ident)

    def all(self) -> list[PageSpec]:
        return list(self._pages.values())

    def ids(self) -> tuple[str, ...]:
        return tuple(self._pages)


@dataclass
class PluginContext:
    """Per-plugin handle passed to ``activate``.

    Use :meth:`register` instead of adding to ``commands`` directly so command
    ids stay namespaced to the plugin.
    """

    plugin_name: str
    host: Host
    commands: CommandRegistry
    pages: PageRegistry = field(default_factory=PageRegistry)
    multae_actions: MultaeActionRegistry = field(default_factory=MultaeActionRegistry)

    def register(
        self,
        ident: str,
        title: str,
        run: Callable[[], None],
        *,
        detail: str = "",
        enabled: Callable[[], bool] | None = None,
        shortcut_key: str | None = None,
    ) -> Command:
        """Register one command in the command palette.

        The final id is ``<plugin>.<ident>``.  Passing an already namespaced id
        is accepted, which keeps reloads/tests predictable.
        """
        prefix = self._prefix()
        full_id = ident if ident.startswith(prefix + ".") else f"{prefix}.{ident}"

        def guarded() -> None:
            try:
                run()
            except Exception as exc:
                diagnostics.report_exception(
                    "PluginContext.register.guarded", exc, level="warning"
                )
                try:
                    self.host.notify(
                        f"插件命令失败（{self.plugin_name}）："
                        f"{type(exc).__name__}: {exc}"
                    )
                except Exception as notify_exc:
                    diagnostics.report_exception(
                        "PluginContext.register.guarded.notify",
                        notify_exc,
                        level="debug",
                    )

        if enabled is None:
            guarded_enabled = None
        else:
            def guarded_enabled() -> bool:
                try:
                    return bool(enabled())
                except Exception as exc:
                    diagnostics.report_exception(
                        "PluginContext.register.guarded_enabled", exc, level="warning"
                    )
                    try:
                        self.host.notify(
                            f"插件命令状态检查失败（{self.plugin_name}）："
                            f"{type(exc).__name__}: {exc}"
                        )
                    except Exception as notify_exc:
                        diagnostics.report_exception(
                            "PluginContext.register.guarded_enabled.notify",
                            notify_exc,
                            level="debug",
                        )
                    return False

        command = Command(
            full_id,
            title,
            guarded,
            shortcut_key=shortcut_key,
            detail=detail,
            enabled=guarded_enabled,
        )
        return self.commands.add(command)

    def register_page(
        self,
        ident: str,
        title: str,
        factory: Callable[[PageContext], object],
        *,
        on_close: Callable[[], bool | None] | None = None,
    ) -> PageSpec:
        """Register a page factory; the id is namespaced like command ids."""
        prefix = self._prefix()
        full_id = ident if ident.startswith(prefix + ".") else f"{prefix}.{ident}"
        return self.pages.add(
            PageSpec(full_id, self.plugin_name, title, factory, on_close)
        )

    def register_multae_action(
        self,
        ident: str,
        title: str,
        run: Callable[[MultaeActionContext], None],
        *,
        enabled: Callable[[], bool] | None = None,
    ) -> MultaeActionSpec:
        """Register one button for every ``.multae`` content page."""
        prefix = self._prefix()
        full_id = ident if ident.startswith(prefix + ".") else f"{prefix}.{ident}"
        return self.multae_actions.add(
            MultaeActionSpec(full_id, self.plugin_name, title, run, enabled)
        )

    def _prefix(self) -> str:
        cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "-", self.plugin_name).strip(".-")
        return cleaned or "plugin"


class _BuiltinEntry:
    """Adapter that lets a module shipped with the app use the plugin loader."""

    def __init__(self, module: object) -> None:
        self.name = str(getattr(module, "PLUGIN_NAME", getattr(module, "__name__", "builtin")))
        self._module = module

    def load(self) -> object:
        return self._module


@dataclass(frozen=True)
class LoadedPlugin:
    name: str
    command_ids: tuple[str, ...]
    page_ids: tuple[str, ...] = ()
    multae_action_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class PluginFailure:
    name: str
    error: str


class PluginManager:
    """Load plugins from entry points and report failures instead of crashing."""

    def __init__(
        self,
        commands: CommandRegistry,
        *,
        group: str = "category.plugins",
    ) -> None:
        self.commands = commands
        self.pages = PageRegistry()
        self.multae_actions = MultaeActionRegistry()
        self.group = group
        self.loaded: list[LoadedPlugin] = []
        self.failures: list[PluginFailure] = []
        self._active: list[tuple[str, object]] = []

    def discover(self) -> Iterable[object]:
        """Return installed entry points, or an empty iterable on old Pythons."""
        try:
            return importlib.metadata.entry_points(group=self.group)
        except TypeError:  # pragma: no cover - Python < 3.10 compatibility
            return importlib.metadata.entry_points().get(self.group, [])
        except Exception as exc:  # metadata is optional for a source checkout
            self.failures.append(PluginFailure("<entry-points>", str(exc)))
            return []

    def close(self) -> None:
        """Run optional plugin deactivate hooks; failures are reported, not raised."""
        active, self._active = self._active, []
        for name, plugin in active:
            deactivate = getattr(plugin, "deactivate", None)
            if not callable(deactivate):
                continue
            try:
                deactivate()
            except Exception as exc:
                self.failures.append(
                    PluginFailure(name, f"deactivate: {type(exc).__name__}: {exc}")
                )

    def load(
        self,
        host: Host,
        *,
        entries: Iterable[object] | None = None,
        builtins: Iterable[object] = (),
    ) -> tuple[list[LoadedPlugin], list[PluginFailure]]:
        """Activate every plugin; a broken plugin never stops the others.

        ``entries`` can be supplied by tests.  Each entry must expose ``name``
        and ``load()``; the loaded object may be a module/class/function with
        ``activate(context)`` or a callable taking the context directly.
        """
        self.loaded.clear()
        self.failures.clear()
        if self._active:
            self.close()
        source = list(self.discover() if entries is None else entries)
        source.extend(_BuiltinEntry(module) for module in builtins)
        for entry in source:
            name = str(getattr(entry, "name", entry))
            before = set(self.commands.ids())
            before_pages = set(self.pages.ids())
            before_actions = set(self.multae_actions.ids())
            try:
                target = entry.load()  # type: ignore[attr-defined]
                plugin = target() if isinstance(target, type) else target
                activate = getattr(plugin, "activate", None)
                if not callable(activate):
                    activate = plugin if callable(plugin) else None
                if activate is None:
                    raise TypeError(
                        "plugin must expose activate(context) or be callable"
                    )
                context = PluginContext(
                    name, host, self.commands, self.pages, self.multae_actions
                )
                activate(context)
                self._active.append((name, plugin))
                after = set(self.commands.ids())
                after_pages = set(self.pages.ids())
                after_actions = set(self.multae_actions.ids())
                self.loaded.append(
                    LoadedPlugin(
                        name,
                        tuple(sorted(after - before)),
                        tuple(sorted(after_pages - before_pages)),
                        tuple(sorted(after_actions - before_actions)),
                    )
                )
            except Exception as exc:
                self.failures.append(
                    PluginFailure(name, f"{type(exc).__name__}: {exc}")
                )
        return list(self.loaded), list(self.failures)
