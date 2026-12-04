"""UI-flow tests for the Tk tag manager."""

from __future__ import annotations

from typing import Any

import pytest

from category_tk import app as tk_app


class _Tree:
    def __init__(self, *, selection: tuple[str, ...] = (), values: tuple[str, str] = ("", "")) -> None:
        self._selection = selection
        self._values = values
        self.inserted: list[tuple[str, tuple[str, str]]] = []
        self.deleted = False

    def selection(self) -> tuple[str, ...]:
        return self._selection

    def item(self, _iid: str, option: str) -> Any:
        assert option == "values"
        return self._values

    def get_children(self, _parent: str = "") -> tuple[str, ...]:
        return (item[0] for item in self.inserted)

    def delete(self, *_items: str) -> None:
        self.deleted = True

    def insert(self, _parent: str, _index: str, *, iid: str, values: tuple[str, str]) -> None:
        self.inserted.append((iid, values))


class _Hint:
    def __init__(self) -> None:
        self.text = ""

    def configure(self, **kwargs: Any) -> None:
        self.text = kwargs.get("text", self.text)


class _SimpleDialog:
    value: str | None = None

    @classmethod
    def askstring(cls, *_args: Any, **_kwargs: Any) -> str | None:
        return cls.value


class _MessageBox:
    answer = True

    @classmethod
    def askyesno(cls, *_args: Any, **_kwargs: Any) -> bool:
        return cls.answer

    @staticmethod
    def showinfo(*_args: Any, **_kwargs: Any) -> None:
        pass

    @staticmethod
    def showerror(*_args: Any, **_kwargs: Any) -> None:
        pass


class _Conn:
    def __init__(self) -> None:
        self.committed = False
        self.rolled_back = False

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True


def _fake_app(tree: _Tree, conn: _Conn) -> Any:
    app = object.__new__(tk_app.TkApp)
    app.conn = conn
    app._tag_window = object()
    app._tag_tree = tree
    app._tag_hint = _Hint()
    app.messages: list[str] = []
    app._after_tag_change = lambda message: app.messages.append(message)
    app._rollback_quietly = lambda: setattr(conn, "rolled_back", True)
    return app


def test_reload_tag_manager_inserts_public_and_relation_tags(monkeypatch: pytest.MonkeyPatch) -> None:
    tree = _Tree()
    app = _fake_app(tree, _Conn())
    monkeypatch.setattr(
        tk_app.service,
        "list_tags",
        lambda _conn: [
            {"tag_id": 3, "tag_name": "native", "is_relation": False},
            {"tag_id": 5, "tag_name": "links to", "is_relation": True},
        ],
    )

    app._reload_tag_manager()

    assert tree.deleted
    assert tree.inserted == [
        ("3", ("native", "普通")),
        ("5", ("links to", "关系")),
    ]
    assert "共 2 个标签" in app._tag_hint.text


def test_create_tag_commits_and_refreshes(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _Conn()
    app = _fake_app(_Tree(), conn)
    created: list[tuple[Any, str]] = []
    _SimpleDialog.value = "  ideas  "
    monkeypatch.setattr(tk_app, "simpledialog", _SimpleDialog)
    monkeypatch.setattr(tk_app.actions, "create_tag", lambda c, name: created.append((c, name)))

    app._create_tag()

    assert created == [(conn, "ideas")]
    assert conn.committed
    assert app.messages == ["已创建标签：ideas"]


def test_create_relation_tag_commits_with_default_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _Conn()
    app = _fake_app(_Tree(), conn)
    created: list[tuple[Any, str]] = []
    _SimpleDialog.value = "cites"
    monkeypatch.setattr(tk_app, "simpledialog", _SimpleDialog)
    monkeypatch.setattr(
        tk_app.actions, "create_relation_tag", lambda c, name: created.append((c, name))
    )

    app._create_relation_tag()

    assert created == [(conn, "cites")]
    assert conn.committed
    assert "关系标签：cites" in app.messages[0]


def test_rename_tag_uses_the_selected_row(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _Conn()
    tree = _Tree(selection=("5",), values=("links to", "关系"))
    app = _fake_app(tree, conn)
    renamed: list[tuple[Any, int, str]] = []
    _SimpleDialog.value = "references"
    monkeypatch.setattr(tk_app, "simpledialog", _SimpleDialog)
    monkeypatch.setattr(tk_app.actions, "rename_tag", lambda c, i, n: renamed.append((c, i, n)))

    app._rename_tag()

    assert renamed == [(conn, 5, "references")]
    assert conn.committed
    assert "links to → references" in app.messages[0]


def test_delete_relation_tag_warns_and_removes_it(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _Conn()
    tree = _Tree(selection=("5",), values=("links to", "关系"))
    app = _fake_app(tree, conn)
    deleted: list[tuple[Any, int]] = []
    prompts: list[str] = []

    class _Prompt(_MessageBox):
        @classmethod
        def askyesno(cls, _title: str, text: str, **_kwargs: Any) -> bool:
            prompts.append(text)
            return True

    monkeypatch.setattr(tk_app, "messagebox", _Prompt)
    monkeypatch.setattr(tk_app.actions, "delete_tag", lambda c, i: deleted.append((c, i)))

    app._delete_tag()

    assert "同时删除所有相关关系边" in prompts[0]
    assert deleted == [(conn, 5)]
    assert conn.committed
    assert app.messages == ["已删除标签：links to"]


def test_delete_tag_can_be_cancelled(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _Conn()
    tree = _Tree(selection=("3",), values=("native", "普通"))
    app = _fake_app(tree, conn)
    deleted: list[int] = []

    class _No(_MessageBox):
        @classmethod
        def askyesno(cls, *_args: Any, **_kwargs: Any) -> bool:
            return False

    monkeypatch.setattr(tk_app, "messagebox", _No)
    monkeypatch.setattr(tk_app.actions, "delete_tag", lambda _c, i: deleted.append(i))

    app._delete_tag()

    assert deleted == []
    assert not conn.committed
