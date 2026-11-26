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

API_VERSION = 1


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

    def refresh(self) -> None:
        ...

    def notify(self, message: str) -> None:
        ...


@runtime_checkable
class Host(PageHost, Protocol):
    """The application services a plugin command is allowed to call.

    This protocol is the contract.  It is deliberately made of intents (open,
    refresh, notify) rather than widgets or database handles.
    """

    def open_page(self, page_id: str) -> None:
        ...


@dataclass(frozen=True)
class PageSpec:
    """A page factory contributed by a plugin."""

    ident: str
    plugin_name: str
    title: str
    factory: Callable[["PageContext"], object]


@dataclass
class PageContext:
    """Context passed to a page factory when the page is opened."""

    plugin_name: str
    host: PageHost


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
        command = Command(
            full_id,
            title,
            run,
            shortcut_key=shortcut_key,
            detail=detail,
            enabled=enabled,
        )
        return self.commands.add(command)

    def register_page(
        self,
        ident: str,
        title: str,
        factory: Callable[[PageContext], object],
    ) -> PageSpec:
        """Register a page factory; the id is namespaced like command ids."""
        prefix = self._prefix()
        full_id = ident if ident.startswith(prefix + ".") else f"{prefix}.{ident}"
        return self.pages.add(PageSpec(full_id, self.plugin_name, title, factory))

    def _prefix(self) -> str:
        cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "-", self.plugin_name).strip(".-")
        return cleaned or "plugin"


@dataclass(frozen=True)
class LoadedPlugin:
    name: str
    command_ids: tuple[str, ...]
    page_ids: tuple[str, ...] = ()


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
        self.group = group
        self.loaded: list[LoadedPlugin] = []
        self.failures: list[PluginFailure] = []

    def discover(self) -> Iterable[object]:
        """Return installed entry points, or an empty iterable on old Pythons."""
        try:
            return importlib.metadata.entry_points(group=self.group)
        except TypeError:  # pragma: no cover - Python < 3.10 compatibility
            return importlib.metadata.entry_points().get(self.group, [])
        except Exception as exc:  # metadata is optional for a source checkout
            self.failures.append(PluginFailure("<entry-points>", str(exc)))
            return []

    def load(
        self,
        host: Host,
        *,
        entries: Iterable[object] | None = None,
    ) -> tuple[list[LoadedPlugin], list[PluginFailure]]:
        """Activate every plugin; a broken plugin never stops the others.

        ``entries`` can be supplied by tests.  Each entry must expose ``name``
        and ``load()``; the loaded object may be a module/class/function with
        ``activate(context)`` or a callable taking the context directly.
        """
        self.loaded.clear()
        self.failures.clear()
        source = self.discover() if entries is None else entries
        for entry in source:
            name = str(getattr(entry, "name", entry))
            before = set(self.commands.ids())
            before_pages = set(self.pages.ids())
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
                context = PluginContext(name, host, self.commands, self.pages)
                activate(context)
                after = set(self.commands.ids())
                after_pages = set(self.pages.ids())
                self.loaded.append(
                    LoadedPlugin(
                        name,
                        tuple(sorted(after - before)),
                        tuple(sorted(after_pages - before_pages)),
                    )
                )
            except Exception as exc:
                self.failures.append(
                    PluginFailure(name, f"{type(exc).__name__}: {exc}")
                )
        return list(self.loaded), list(self.failures)
