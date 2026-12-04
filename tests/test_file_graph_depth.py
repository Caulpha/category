"""Tests for expanding the file relation graph beyond one hop."""

from __future__ import annotations

from typing import Any

import pytest

from category_app import service


def _node(file_id: int, center: bool = False) -> dict[str, Any]:
    return {
        "key": f"f{file_id}",
        "kind": "file",
        "label": f"file{file_id}.md",
        "center": center,
        "file_id": file_id,
        "rel_path": f"file{file_id}.md",
        "root_key": "/tmp",
        "path": f"/tmp/file{file_id}.md",
    }


def _edge(src: int, dst: int, label: str = "links to") -> dict[str, Any]:
    return {"src": f"f{src}", "dst": f"f{dst}", "label": label, "info": ""}


def _graph(file_id: int, nodes: list[int], edges: list[tuple[int, int, str]]) -> dict[str, Any]:
    return {
        "title": f"文件关系：file{file_id}.md",
        "center": f"f{file_id}",
        "nodes": [_node(item, item == file_id) for item in nodes],
        "edges": [_edge(src, dst, label) for src, dst, label in edges],
        "empty": "",
        "mode": "both",
    }


def test_file_graph_depth_merges_two_hops_and_deduplicates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    graphs = {
        1: _graph(1, [1, 2], [(1, 2, "links to")]),
        2: _graph(2, [2, 3, 1], [(2, 3, "cites"), (2, 1, "links to")]),
    }
    monkeypatch.setattr(
        service, "file_graph", lambda _conn, file_id, mode="both": graphs[file_id]
    )

    graph = service.file_graph_depth(object(), 1, 2)

    assert graph["depth"] == 2
    assert {node["file_id"] for node in graph["nodes"]} == {1, 2, 3}
    assert {(edge["src"], edge["dst"]) for edge in graph["edges"]} == {
        ("f1", "f2"),
        ("f2", "f3"),
        ("f2", "f1"),
    }


def test_file_graph_depth_caps_the_node_count(monkeypatch: pytest.MonkeyPatch) -> None:
    graphs = {
        1: _graph(1, [1, 2], [(1, 2, "links to")]),
        2: _graph(2, [2, 3, 1], [(2, 3, "cites")]),
    }
    monkeypatch.setattr(
        service, "file_graph", lambda _conn, file_id, mode="both": graphs[file_id]
    )

    graph = service.file_graph_depth(object(), 1, 2, max_nodes=2)

    assert graph["truncated"] is True
    assert len(graph["nodes"]) == 2


def test_file_graph_depth_one_keeps_the_original_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = _graph(1, [1, 2], [(1, 2, "links to")])
    calls: list[int] = []

    def fake(_conn: object, file_id: int, mode: str = "both") -> dict[str, Any]:
        calls.append(file_id)
        return base

    monkeypatch.setattr(service, "file_graph", fake)

    graph = service.file_graph_depth(object(), 1, 1)

    assert graph is base
    assert graph["depth"] == 1
    assert calls == [1]


def test_file_graph_depth_clamps_to_three(monkeypatch: pytest.MonkeyPatch) -> None:
    graphs = {
        1: _graph(1, [1, 2], [(1, 2, "links to")]),
        2: _graph(2, [2, 1], [(2, 1, "links to")]),
    }
    monkeypatch.setattr(
        service, "file_graph", lambda _conn, file_id, mode="both": graphs[file_id]
    )

    graph = service.file_graph_depth(object(), 1, 99)

    assert graph["depth"] == 3
    assert {node["file_id"] for node in graph["nodes"]} == {1, 2}
