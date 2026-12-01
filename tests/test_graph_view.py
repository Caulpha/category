from __future__ import annotations

from category_app.graph_view import GraphView, _Edge, _Node


class _Config:
    graph_highlight_colors = ["#8b5cf6", "#2f8f4e"]


def _view() -> GraphView:
    view = GraphView.__new__(GraphView)
    view._config = _Config()
    view._nodes = [
        _Node("t1", "Tag", "tag", False),
        _Node("f2", "file.md", "file", False),
        _Node("f3", "other.md", "file", False),
    ]
    view._edges = [
        _Edge("t1", "f2", "child", ""),
        _Edge("f3", "t1", "parent", ""),
        _Edge("f2", "f3", "peer", ""),
    ]
    return view


def test_edge_indexes_follow_direction() -> None:
    view = _view()
    assert view._edge_indexes("t1", "out") == [0]
    assert view._edge_indexes("t1", "in") == [1]
    assert view._edge_indexes("t1", "connected") == [0, 1]
    assert view._edge_indexes("missing", "connected") == []


def test_highlight_colors_default_to_one_purple() -> None:
    view = _view()
    assert view._highlight_colors() == ["#8b5cf6", "#2f8f4e"]


def test_square_border_keeps_arrow_outside_the_node() -> None:
    square = GraphView._border_point((0.0, 0.0, 6.0, True), 100.0, 0.0)
    circle = GraphView._border_point((0.0, 0.0, 6.0, False), 100.0, 0.0)
    assert square[0] > 7.0
    assert square[1] == 0.0
    assert circle[0] < square[0]


def test_square_border_handles_vertical_edges() -> None:
    x, y = GraphView._border_point((10.0, 20.0, 6.0, True), 10.0, 100.0)
    assert x == 10.0
    assert y > 27.0


def test_layout_marks_tag_nodes_as_squares() -> None:
    view = _view()
    view._center = None
    layout = view._layout()
    assert layout["t1"][3] is True
    assert layout["f2"][3] is False
