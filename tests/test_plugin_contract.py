from __future__ import annotations

from category_app.commands import CommandRegistry
from category_app.plugin_api import (
    PageContext,
    PageDocument,
    PageViewControls,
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

    def embed_multae(self, path: str, **kwargs: object) -> object:
        self.events.append(f"embed:{path}")
        return object()

    def open_page(self, page_id: str) -> None:
        self.events.append(f"page:{page_id}")

    def list_tags(self) -> list[dict[str, object]]:
        return [{"tag_id": 1}]

    def list_files(self) -> list[dict[str, object]]:
        return [{"file_id": 1}]

    def plugin_settings(self, name: str) -> dict[str, object]:
        return {"enabled": True}

    def update_plugin_settings(self, name: str, values: dict[str, object]) -> None:
        self.events.append(f"settings:{name}:{values}")

    def create_multae_note(self, path: str, **kwargs: object) -> str:
        self.events.append(f"note:{path}")
        return "/tmp/Notes:x.multae"

    def refresh(self) -> None:
        self.events.append("refresh")

    def notify(self, message: str) -> None:
        self.events.append(f"notify:{message}")

    @property
    def theme(self) -> str:
        return "light"

    def theme_tokens(self) -> dict[str, str]:
        return {"paper": "#f5f1e8", "ink": "#20302d"}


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


def test_page_document_protocol_recognizes_owned_documents() -> None:
    class Document:
        dirty = False

        def save(self) -> None:
            pass

    assert isinstance(Document(), PageDocument)
    assert not isinstance(Document(), PageViewControls)

    class ControlPage:
        def toggle_editor(self) -> bool:
            return True

        def toggle_preview(self) -> bool:
            return False

    assert isinstance(ControlPage(), PageViewControls)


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


def test_multae_action_registry_and_builtin_plugin() -> None:
    from category_app import notes_plugin

    host = Host()
    manager = PluginManager(CommandRegistry())
    loaded, failures = manager.load(host, entries=[], builtins=[notes_plugin])
    assert not failures
    assert any(item.name == "notes" for item in loaded)
    actions = manager.multae_actions.all()
    assert [item.title for item in actions] == ["生成note"]
    action = actions[0]
    assert action.enabled() is True
    action.run(type("A", (), {"plugin_name": "notes", "path": "/tmp/x.multae", "file_id": 7})())
    assert host.events[0].startswith("note:/tmp/x.multae")
