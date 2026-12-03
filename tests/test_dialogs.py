from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path
from category_app import dialogs, service
from category_app.dialogs import DialogsMixin


class _Quick(DialogsMixin):
    def __init__(self) -> None:
        self.selected: tuple[int, str] | None = None
        self.created: tuple[Path, str] | None = None
        self.form_calls: list[tuple[str, list[tuple[str, str]]]] = []
        self.tag_calls = 0

    def _tag_create_dialog(self, *, initial_name: str = "", on_created=None) -> None:
        self.tag_calls += 1
        assert initial_name == ""
        assert on_created is not None
        on_created(17, "新标签")

    def _form(self, title: str, fields: list[tuple[str, str]], on_ok) -> None:
        self.form_calls.append((title, fields))
        on_ok({"文件名": "新文件.md"})

    def _create_file(self, base: Path, name: str, *, on_created=None) -> None:
        self.created = (base, name)
        assert on_created is not None
        on_created(23, name)

    def _select_candidate(self, _field, ident: int, name: str) -> None:
        self.selected = (ident, name)


def test_new_relation_target_can_create_tag(monkeypatch) -> None:
    view = _Quick()
    field = object()
    view._new_relation_target("tag", field, 1)
    assert view.tag_calls == 1
    assert view.selected == (17, "新标签")


def test_new_relation_target_can_create_file_in_source_directory(monkeypatch) -> None:
    view = _Quick()
    field = object()
    source = Path("/library/notes/current.md")
    monkeypatch.setattr(dialogs.db, "connect", lambda: nullcontext(object()))
    monkeypatch.setattr(
        dialogs.service,
        "file_page",
        lambda _conn, _id: {"file": {"root_key": "/library", "rel_path": "notes/current.md"}},
    )
    view._new_relation_target("file", field, 7)
    assert view.form_calls == [("新建文件", [("文件名", "")])]
    assert view.created == (Path("/library/notes"), "新文件.md")
    assert view.selected == (23, "新文件.md")


def test_new_relation_target_uses_default_dir_for_tag_source(monkeypatch) -> None:
    view = _Quick()
    field = object()
    monkeypatch.setattr(dialogs.db, "connect", lambda: nullcontext(object()))
    monkeypatch.setattr(dialogs.service, "file_page", lambda _conn, _id: None)
    view._new_relation_target("file", field, 7)
    assert view.created == (service.DEFAULT_DIR, "新文件.md")
