from __future__ import annotations

import math
from types import SimpleNamespace

from category_app import graph_view as graph_view_module
from category_app.graph_view import GraphView, _Edge, _Highlight, _Node, _NODE_MENU_ITEMS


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


class _Hint:
    def __init__(self) -> None:
        self.text = ""

    def set_text(self, text: str) -> None:
        self.text = text


def _highlight_view() -> GraphView:
    view = _view()
    view._highlight_groups = []
    view._highlight_serial = 0
    view._hint = _Hint()
    view._apply_highlights = lambda: None
    return view


def test_highlight_skips_edges_that_are_already_lit() -> None:
    view = _highlight_view()
    view._highlight_node("t1", "out")
    assert [group.edges for group in view._highlight_groups] == [(0,)]

    view._highlight_node("t1", "out")
    assert [group.edges for group in view._highlight_groups] == [(0,)]
    assert view._hint.text == "该节点的出边已经全部高亮"

    view._highlight_node("t1", "connected")
    assert [group.edges for group in view._highlight_groups] == [(0,), (1,)]
    assert view._highlight_serial == 2


def test_add_highlight_never_duplicates_an_edge() -> None:
    view = _highlight_view()
    view._highlight_groups = [_Highlight("#a", (0,))]
    view._highlight_serial = 1

    view._add_highlight([0, 1], "#b")
    assert [group.edges for group in view._highlight_groups] == [(0,), (1,)]
    assert view._highlight_serial == 2

    view._add_highlight([1], "#c")
    assert [group.edges for group in view._highlight_groups] == [(0,), (1,)]
    assert view._highlight_serial == 2


def test_unhighlight_out_and_in_remove_only_their_edges() -> None:
    view = _highlight_view()
    view._highlight_groups = [
        _Highlight("#a", (0, 2)),
        _Highlight("#b", (1,)),
    ]
    view._highlight_serial = 2

    view._highlight_node("f2", "unhighlight-out")
    assert [group.edges for group in view._highlight_groups] == [(0,), (1,)]
    assert view._hint.text == "已取消该节点的出边高亮"

    view._highlight_node("f2", "unhighlight-in")
    assert [group.edges for group in view._highlight_groups] == [(1,)]
    assert view._hint.text == "已取消该节点的入边高亮"


def test_unhighlight_without_lit_edges_reports_it() -> None:
    view = _highlight_view()
    view._highlight_node("t1", "unhighlight-out")
    assert view._hint.text == "该节点的出边没有高亮"
    assert view._highlight_groups == []


def test_removing_the_last_highlight_resets_the_color_serial() -> None:
    view = _highlight_view()
    view._highlight_groups = [_Highlight("#a", (0,))]
    view._highlight_serial = 1

    view._highlight_node("t1", "unhighlight-out")
    assert view._highlight_groups == []
    assert view._highlight_serial == 0


def test_node_menu_exposes_unhighlight_actions() -> None:
    actions = [action for action, _label in _NODE_MENU_ITEMS]
    assert actions == [
        "open",
        "out",
        "in",
        "connected",
        "unhighlight-out",
        "unhighlight-in",
        "clear",
    ]


class _ChooserDialog:
    last_payload = None

    def __init__(self, *, title: str, with_alpha: bool) -> None:
        self.payload = None

    def choose_rgba(self, _parent, _initial, _cancel, _callback, payload) -> None:
        self.payload = payload
        type(self).last_payload = payload


class _FinishedDialog:
    def __init__(self, rgba) -> None:
        self._rgba = rgba

    def choose_rgba_finish(self, _result):
        return self._rgba


def test_color_choice_payload_carries_graph_generation(monkeypatch) -> None:
    view = _highlight_view()
    view._graph_generation = 7
    view.get_root = lambda: object()
    monkeypatch.setattr(graph_view_module.Gtk, "ColorDialog", _ChooserDialog)

    view._choose_highlight_color([0, 2], ["#8b5cf6"])

    assert _ChooserDialog.last_payload == (7, [0, 2])


def test_stale_color_choice_does_not_touch_the_new_graph() -> None:
    view = _highlight_view()
    view._graph_generation = 5
    rgba = SimpleNamespace(red=1.0, green=0.0, blue=0.0)

    view._on_highlight_color_chosen(_FinishedDialog(rgba), None, (4, [0]))
    assert view._highlight_groups == []

    view._on_highlight_color_chosen(_FinishedDialog(rgba), None, (5, [0]))
    assert [group.edges for group in view._highlight_groups] == [(0,)]


def _dense_view() -> GraphView:
    view = GraphView.__new__(GraphView)
    view._center = "c"
    view._nodes = [
        _Node("c", "Newton's Iteration", "file", True),
        _Node("a", "inverse_function", "tag"),
        _Node("b", "caulpha_benifit_dynamics", "tag"),
        _Node("d", "caulpha_experiments", "file"),
        _Node("e", "caulpha_cost", "tag"),
        _Node("f", "caulpha_benifit", "tag"),
        _Node("g", "caulpha_NLP", "tag"),
        _Node("h", "caulpha_AGI", "tag"),
        _Node("i", "caulpha_PCA_LLM_vocab", "tag"),
        _Node("j", "Optimizer", "file"),
        _Node("k", "AdamW", "tag"),
    ]
    view._edges = [
        _Edge(src, dst, "links", "")
        for src, dst in (
            ("c", "a"),
            ("c", "b"),
            ("c", "d"),
            ("b", "e"),
            ("b", "f"),
            ("a", "j"),
            ("j", "k"),
            ("d", "e"),
            ("e", "f"),
            ("c", "g"),
            ("c", "h"),
            ("c", "i"),
        )
    ]
    return view


def test_dense_graph_labels_do_not_overlap() -> None:
    view = _dense_view()
    circles = view._layout()
    labels = view._label_layout(circles)
    placements = list(labels.values())
    for index, first in enumerate(placements):
        for second in placements[index + 1 :]:
            assert not GraphView._boxes_overlap(first.box, second.box)

    left, top, width, height = view._view_bounds(circles, labels)
    for placement in placements:
        assert placement.box[0] >= left
        assert placement.box[1] >= top
        assert placement.box[2] <= left + width
        assert placement.box[3] <= top + height


def test_long_labels_wrap_without_truncation() -> None:
    node = _Node("b", "caulpha_benifit_dynamics", "tag")
    lines = GraphView._label_lines(node)
    assert len(lines) > 1
    assert "".join(lines) == "caulpha_benifit_dynamics"
    assert "…" not in "".join(lines)
    assert all(GraphView._text_width(line) <= 120.0 for line in lines)

def test_far_label_gets_a_leader_line() -> None:
    circle = (100.0, 100.0, 6.0, False)
    near = GraphView._make_label_placement(100.0, 88.0, "middle", 60.0)
    far = GraphView._make_label_placement(100.0, 190.0, "middle", 60.0)
    assert GraphView._label_leader(circle, near) is None
    leader = GraphView._label_leader(circle, far)
    assert leader is not None
    start_x, start_y, end_x, end_y = leader
    assert start_y > 100.0
    assert end_y < far.box[1]
    assert 0.0 < start_x < 200.0
    assert 0.0 < end_x < 200.0


def test_render_cache_key_tracks_graph_state() -> None:
    view = _dense_view()
    view._edges = []
    view._kind = "file"
    view._entity_id = 1
    view._root_source = None
    view._file_mode = "both"
    view._tag_mode = "both"
    view._show_edge_info = True
    view._highlight_groups = []
    first = view._render_key()
    assert first == view._render_key()
    view._highlight_groups = [_Highlight("#abc", (0,))]
    assert view._render_key() != first
    view._highlight_groups = []
    view._nodes[1] = _Node("a", "renamed", "tag")
    assert view._render_key() != first


def test_static_layout_is_deterministic() -> None:
    view = _dense_view()
    view._edges = []
    first = view._layout()
    second = view._layout()
    assert first == second
    assert len({(round(x, 3), round(y, 3)) for x, y, _r, _s in first.values()}) > 1


def test_force_layout_uses_edges() -> None:
    view = _view()
    view._center = "t1"
    with_edges = view._layout()
    view._edges = []
    without_edges = view._layout()
    assert with_edges != without_edges


def test_disconnected_components_keep_their_internal_spacing() -> None:
    view = GraphView.__new__(GraphView)
    view._center = None
    view._nodes = [
        _Node("a", "alpha", "file"),
        _Node("b", "beta", "tag"),
        _Node("c", "gamma", "file"),
        _Node("d", "delta", "tag"),
        _Node("e", "epsilon", "file"),
        _Node("f", "zeta", "tag"),
    ]
    view._edges = [
        _Edge("a", "b", "links", ""),
        _Edge("c", "d", "links", ""),
        _Edge("e", "f", "links", ""),
    ]
    circles = view._layout()
    for first, second in (("a", "b"), ("c", "d"), ("e", "f")):
        first_x, first_y = circles[first][:2]
        second_x, second_y = circles[second][:2]
        assert math.hypot(first_x - second_x, first_y - second_y) > 50.0


def test_layout_span_uses_labels_instead_of_a_fixed_size() -> None:
    short = GraphView.__new__(GraphView)
    short._center = None
    short._nodes = [_Node("a", "a", "tag"), _Node("b", "b", "tag")]
    short._edges = [_Edge("a", "b", "links", "")]
    long = GraphView.__new__(GraphView)
    long._center = None
    long._nodes = [
        _Node("a", "a_very_long_label_for_layout", "tag"),
        _Node("b", "another_long_label_for_layout", "tag"),
    ]
    long._edges = [_Edge("a", "b", "links", "")]
    assert long._layout_span() > short._layout_span()


def test_layout_span_grows_with_the_number_of_nodes() -> None:
    small = GraphView.__new__(GraphView)
    small._center = None
    small._nodes = [_Node(f"n{i}", f"caulpha_topic_{i}", "tag") for i in range(3)]
    small._edges = []
    large = GraphView.__new__(GraphView)
    large._center = None
    large._nodes = [_Node(f"n{i}", f"caulpha_topic_{i}", "tag") for i in range(12)]
    large._edges = []
    assert large._layout_span() > small._layout_span()
