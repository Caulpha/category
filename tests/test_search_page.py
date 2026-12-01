"""Search tree computation should reuse one connection for the parent chain."""

from __future__ import annotations

from contextlib import contextmanager

from category_app import search_page


def test_compute_node_reuses_one_connection_for_parent_chain(monkeypatch):
    connects = 0

    @contextmanager
    def fake_connect():
        nonlocal connects
        connects += 1
        yield object()

    calls: list[str] = []

    def fake_basic(_conn, query):
        calls.append(query)
        return {"files": [{"file_id": 1, "name": "x"}], "tags": []}

    def fake_relation(_conn, _query, _positions):
        return []

    monkeypatch.setattr(search_page.db, "connect", fake_connect)
    monkeypatch.setattr(search_page.service, "basic_search", fake_basic)
    monkeypatch.setattr(search_page.service, "relation_search", fake_relation)

    class Dummy(search_page.SearchPageMixin):
        pass

    node = {
        "query": "x",
        "positions": [],
        "parent_node": {"query": "x", "positions": []},
    }
    result = Dummy()._compute_node(node)

    assert connects == 1
    assert calls == ["x", "x"]
    assert result["basic"]["files"][0]["file_id"] == 1
