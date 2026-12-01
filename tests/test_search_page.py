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


def test_compute_node_memoizes_raw_results_and_parent_filters(monkeypatch):
    calls: list[tuple[str, str, tuple[str, ...]]] = []

    def fake_basic(_conn, query):
        calls.append(("basic", query, ()))
        return {"files": [{"file_id": 1, "name": query}], "tags": []}

    def fake_relation(_conn, query, positions):
        calls.append(("relation", query, tuple(sorted(positions))))
        return []

    monkeypatch.setattr(search_page.service, "basic_search", fake_basic)
    monkeypatch.setattr(search_page.service, "relation_search", fake_relation)

    class Dummy(search_page.SearchPageMixin):
        pass

    dummy = Dummy()
    parent = {"query": "x", "positions": []}
    child = {"query": "y", "positions": [], "parent_node": parent}

    result = dummy._compute_node(child, conn=object())
    assert result["basic"]["files"][0]["file_id"] == 1
    assert calls == [("basic", "y", ()), ("basic", "x", ())]

    dummy._compute_node(child, conn=object())
    assert calls == [("basic", "y", ()), ("basic", "x", ())]

    parent["query"] = "z"
    dummy._compute_node(child, conn=object())
    assert calls[-1] == ("basic", "z", ())
    assert calls.count(("basic", "y", ())) == 1

    child["positions"] = ["tag"]
    dummy._compute_node(child, conn=object())
    assert calls.count(("basic", "y", ())) == 2
    assert ("relation", "y", ("tag",)) in calls
