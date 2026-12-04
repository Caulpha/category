"""Tests for the UI-free relation-graph geometry."""

from __future__ import annotations

from category_tk.graph import edge_midpoint, graph_layout


def test_graph_layout_centers_the_center_node():
    nodes = [{"key": "f1", "center": True}, {"key": "f2"}, {"key": "f3"}]
    positions = graph_layout(nodes, 800, 600)
    assert positions["f1"] == (400.0, 300.0)
    assert len(positions) == 3
    assert len(set(positions.values())) == 3


def test_graph_layout_handles_a_single_node_and_empty_graph():
    assert graph_layout([], 800, 600) == {}
    assert graph_layout([{"key": "f1", "center": True}], 800, 600) == {
        "f1": (400.0, 300.0)
    }


def test_graph_edges_have_a_midpoint():
    assert edge_midpoint((0.0, 10.0), (20.0, 30.0)) == (10.0, 20.0)
