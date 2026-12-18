#!/usr/bin/env python3
"""Offline checks for the public plugin contract."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from category_app.commands import CommandRegistry  # noqa: E402
from category_app.plugin_api import (  # noqa: E402
    PluginContext,
    PluginFailure,
    PluginManager,
    PageContext,
    PageHost,
)


class FakeHost:
    def __init__(self) -> None:
        self.events: list[tuple[str, object]] = []

    def open_file(self, file_id: int, *, new_tab: bool = True) -> None:
        self.events.append(("open_file", (file_id, new_tab)))

    def open_tag(self, tag_id: int, *, new_tab: bool = True) -> None:
        self.events.append(("open_tag", (tag_id, new_tab)))

    def open_editor(self, path: str) -> None:
        self.events.append(("open_editor", path))

    def open_multae(self, path: str) -> None:
        self.events.append(("open_multae", path))

    def embed_multae(self, path: str, **kwargs: object) -> object:
        self.events.append(("embed_multae", path))
        return object()

    def open_page(self, page_id: str) -> None:
        self.events.append(("open_page", page_id))

    def list_tags(self) -> list[dict[str, object]]:
        self.events.append(("list_tags", None))
        return []

    def list_files(self) -> list[dict[str, object]]:
        self.events.append(("list_files", None))
        return []

    def refresh(self) -> None:
        self.events.append(("refresh", None))

    def notify(self, message: str) -> None:
        self.events.append(("notify", message))

    def plugin_settings(self, name: str) -> dict[str, object]:
        self.events.append(("plugin_settings", name))
        return {}

    def update_plugin_settings(self, name: str, values: dict[str, object]) -> None:
        self.events.append(("update_plugin_settings", (name, values)))

    def create_multae_note(self, path: str, **kwargs: object) -> str:
        self.events.append(("create_multae_note", path))
        return path

    @property
    def theme(self) -> str:
        return "light"

    def theme_tokens(self) -> dict[str, str]:
        return {"paper": "#f5f1e8", "ink": "#20302d"}


class Entry:
    def __init__(self, name: str, target) -> None:
        self.name = name
        self._target = target

    def load(self):
        return self._target


def plugin(context: PluginContext) -> None:
    context.register(
        "hello",
        "Say hello",
        lambda: context.host.notify("hello"),
        detail="plugin test",
    )
    context.register(
        "open",
        "Open file",
        lambda: context.host.open_file(7, new_tab=False),
    )
    context.register_page(
        "dashboard",
        "Dashboard",
        lambda page_context: {"plugin": page_context.plugin_name},
        on_close=lambda: context.host.notify("dashboard closed"),
    )


class ClassPlugin:
    deactivated = False

    def activate(self, context: PluginContext) -> None:
        context.register("class", "From class", lambda: context.host.refresh())

    def deactivate(self) -> None:
        type(self).deactivated = True


def broken_plugin(_context: PluginContext) -> None:
    raise RuntimeError("boom")


def main() -> None:
    commands = CommandRegistry()
    host = FakeHost()
    assert isinstance(host, PageHost), "Host 应满足 PageHost 的最小协议"
    manager = PluginManager(commands)
    loaded, failures = manager.load(
        host,
        entries=[
            Entry("demo", plugin),
            Entry("broken", broken_plugin),
            Entry("klass", ClassPlugin),
        ],
    )
    assert not any(item.name == "broken" for item in loaded), loaded
    assert [(item.name, item.command_ids, item.page_ids) for item in loaded] == [
        ("demo", ("demo.hello", "demo.open"), ("demo.dashboard",)),
        ("klass", ("klass.class",), ()),
    ], loaded
    assert len(failures) == 1 and failures[0].name == "broken", failures
    assert "RuntimeError: boom" in failures[0].error
    assert commands.get("demo.hello") is not None
    assert commands.get("klass.class") is not None
    page = manager.pages.get("demo.dashboard")
    assert page is not None and page.title == "Dashboard"
    page_context = PageContext("demo", host)
    assert page.factory(page_context) == {"plugin": "demo"}
    commands.get("demo.hello").run()
    commands.get("demo.open").run()
    commands.get("klass.class").run()
    assert host.events == [
        ("notify", "hello"),
        ("open_file", (7, False)),
        ("refresh", None),
    ], host.events
    page.on_close()
    assert host.events[-1] == ("notify", "dashboard closed")
    manager.close()
    assert ClassPlugin.deactivated, "deactivate hook was not called"

    # Plugin command failures stay inside the plugin boundary.
    def failing(context: PluginContext) -> None:
        context.register("fail", "Fail", lambda: 1 / 0)

    commands2 = CommandRegistry()
    host2 = FakeHost()
    manager2 = PluginManager(commands2)
    loaded, failures = manager2.load(host2, entries=[Entry("failing", failing)])
    assert len(loaded) == 1 and not failures
    commands2.get("failing.fail").run()
    assert host2.events[0][0] == "notify"
    assert "ZeroDivisionError" in str(host2.events[0][1]), host2.events

    # A collision is reported as a plugin failure, not a crash.
    def duplicate(context: PluginContext) -> None:
        context.register("same", "One", lambda: None)
        context.register("same", "Two", lambda: None)

    loaded, failures = PluginManager(CommandRegistry()).load(
        host, entries=[Entry("collision", duplicate)]
    )
    assert not loaded and len(failures) == 1, (loaded, failures)
    assert "duplicate command id" in failures[0].error

    # Direct context registration also uses the plugin namespace.
    context = PluginContext("my-plugin", host, CommandRegistry())
    command = context.register("do", "Do", lambda: None)
    assert command.ident == "my-plugin.do"
    try:
        context.register_page("do", "Do page", lambda _ctx: None)
        context.register_page("do", "Do page again", lambda _ctx: None)
        raise AssertionError("duplicate page id should fail")
    except ValueError:
        pass
    print("plugin api ok")


if __name__ == "__main__":
    main()
