from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from category_app import actions, dialogs, service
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
    view._new_relation_target("file", field, 7, source_kind="file")
    assert view.form_calls == [("新建文件", [("文件名", "")])]
    assert view.created == (Path("/library/notes"), "新文件.md")
    assert view.selected == (23, "新文件.md")


def test_new_relation_target_uses_default_dir_for_tag_source(monkeypatch) -> None:
    view = _Quick()
    field = object()
    monkeypatch.setattr(dialogs.db, "connect", lambda: nullcontext(object()))
    monkeypatch.setattr(dialogs.service, "file_page", lambda _conn, _id: None)
    view._new_relation_target("file", field, 7, source_kind="tag")
    assert view.created == (service.DEFAULT_DIR, "新文件.md")


class _FakeEntry:
    def __init__(self) -> None:
        self._sel = None
        self._suppress = False
        self.text = ""

    def get_text(self) -> str:
        return self.text

    def set_text(self, text: str) -> None:
        self.text = text


class _FakeField:
    def __init__(self) -> None:
        self._entry = _FakeEntry()
        self._sel = None
        self._excluded_id = None
        self._on_change = None

    def _render(self) -> None:
        pass


def test_visible_candidates_hide_excluded_identity() -> None:
    field = SimpleNamespace(_excluded_id=7)
    items = {
        ("file", 7): {"name": "self", "badges": []},
        ("file", 8): {"name": "other", "badges": []},
    }
    visible = DialogsMixin._visible_candidates(field, items)
    assert [key[1] for key, _item in visible] == [8]


def test_pick_file_and_tag_reject_excluded_identity() -> None:
    view = DialogsMixin()
    entry = _FakeEntry()
    entry._sel = (7, "self")
    entry.text = "self"
    field = SimpleNamespace(_entry=entry, _excluded_id=7)

    with pytest.raises(actions.ActionError, match="同一个文件"):
        view._pick_file(field)
    with pytest.raises(actions.ActionError, match="同一个标签"):
        view._pick_tag(field)


def test_linked_relation_fields_exclude_and_clear_counterpart() -> None:
    view = DialogsMixin()
    src = _FakeField()
    dst = _FakeField()
    view._link_relation_fields(src, dst)

    view._select_candidate(src, 7, "A")
    assert src._entry._sel == (7, "A")
    assert dst._excluded_id == 7

    # A direct selection of the excluded id is ignored, leaving the target
    # empty; clearing the source selection must release the target filter.
    view._select_candidate(dst, 7, "A")
    assert dst._entry._sel is None
    assert src._entry._sel == (7, "A")
    assert dst._excluded_id == 7
    src._entry._sel = None
    src._sel = None
    src._on_change()
    assert dst._excluded_id is None
