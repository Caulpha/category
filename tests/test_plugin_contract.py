from __future__ import annotations

from category_app.commands import CommandRegistry
from category_app.plugin_api import (
    PageContext,
    PluginContext,
    PluginManager,
)


class Host:
    def __init__(self) -> None:
        self.events: list[str] = []

    def open_file(self, file_id: int, *, new_tab: bool = True) -> None:
        self.events.append(f"file:{file_id}")

    def open_tag(self, tag_id: int, *, new_tab: bool = True) -> None:
        self.events.append(f"tag:{tag_id}")

    def open_editor(self, path: str) -> None:
        self.events.append(f"editor:{path}")

    def open_multae(self, path: str) -> None:
        self.events.append(f"multae:{path}")

    def open_page(self, page_id: str) -> None:
        self.events.append(f"page:{page_id}")

    def list_tags(self) -> list[dict[str, object]]:
        return [{"tag_id": 1}]

    def list_files(self) -> list[dict[str, object]]:
        return [{"file_id": 1}]

    def refresh(self) -> None:
        self.events.append("refresh")

    def notify(self, message: str) -> None:
        self.events.append(f"notify:{message}")


class Entry:
    def __init__(self, name: str, target: object) -> None:
        self.name = name
        self._target = target

    def load(self) -> object:
        return self._target


def test_command_errors_are_reported_inside_the_plugin_boundary() -> None:
    def plugin(context: PluginContext) -> None:
        context.register("boom", "Boom", lambda: 1 / 0)

    registry = CommandRegistry()
    host = Host()
    manager = PluginManager(registry)
    loaded, failures = manager.load(host, entries=[Entry("demo", plugin)])
    assert loaded and not failures
    registry.get("demo.boom").run()
    assert host.events == ["notify:插件命令失败（demo）：ZeroDivisionError: division by zero"]


def test_page_close_and_deactivate_hooks() -> None:
    closed: list[str] = []

    class Plugin:
        def activate(self, context: PluginContext) -> None:
            context.register_page(
                "page", "Page", lambda ctx: ctx.plugin_name, on_close=lambda: closed.append("page")
            )

        def deactivate(self) -> None:
            closed.append("deactivate")

    manager = PluginManager(CommandRegistry())
    loaded, failures = manager.load(Host(), entries=[Entry("demo", Plugin)])
    assert loaded and not failures
    page = manager.pages.get("demo.page")
    page.on_close()
    manager.close()
    assert closed == ["page", "deactivate"]
