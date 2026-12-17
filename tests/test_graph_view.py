from __future__ import annotations

import json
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
    assert math.isclose(square[0], graph_view_module._NODE_HALF + graph_view_module._EDGE_GAP)
    assert square[1] == 0.0
    assert math.isclose(circle[0], graph_view_module._NODE_RADIUS + graph_view_module._EDGE_GAP)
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


def test_virtual_root_layers_count_files_and_group_the_ungrouped() -> None:
    nodes = [
        _Node("t1", "A", "tag"),
        _Node("f1", "a.md", "file"),
        _Node("f2", "b.md", "file"),
        _Node("f3", "c.md", "file"),
    ]
    edges = [_Edge("t1", "f1", "", "")]

    layered_nodes, layered_edges, counts = GraphView._virtual_root_layers(nodes, edges)

    assert [node.key for node in layered_nodes] == ["t1", "f1", "f2", "f3", "g_ungrouped"]
    assert counts == {"t1": 1, "g_ungrouped": 2}
    assert {(edge.src, edge.dst) for edge in layered_edges} == {
        ("t1", "f1"),
        ("g_ungrouped", "f2"),
        ("g_ungrouped", "f3"),
    }


def test_virtual_root_layers_leave_a_fully_tagged_graph_alone() -> None:
    nodes = [_Node("t1", "A", "tag"), _Node("f1", "a.md", "file")]
    edges = [_Edge("t1", "f1", "", "")]

    layered_nodes, layered_edges, counts = GraphView._virtual_root_layers(nodes, edges)

    assert layered_nodes == nodes
    assert layered_edges == edges
    assert counts == {"t1": 1}


def test_camera_message_keeps_only_valid_finite_camera_state() -> None:
    class _JSValue:
        def __init__(self, payload: dict) -> None:
            self.payload = payload

        def to_string(self) -> str:
            return json.dumps(self.payload)

    class _Result:
        def __init__(self, payload: dict) -> None:
            self.value = _JSValue(payload)

        def get_js_value(self):
            return self.value

    view = _view()
    view._kind = "root"
    view._entity_id = 1
    view._root_source = "virtual"
    view._file_mode = "both"
    view._tag_mode = "both"
    view._camera = None
    scope = view._camera_scope_key()

    view._on_camera_message(None, _Result({"scope": scope, "scale": 2.0, "cx": 4.0, "cy": -3.0}))
    assert view._camera == (2.0, 4.0, -3.0)

    view._on_camera_message(None, _Result({"scope": "other", "scale": 3.0, "cx": 1.0, "cy": 1.0}))
    assert view._camera == (2.0, 4.0, -3.0)

    view._on_camera_message(None, _Result({"scope": scope, "scale": "nope", "cx": 1.0, "cy": 1.0}))
    view._on_camera_message(None, _Result({"scope": scope, "scale": float("inf"), "cx": 0.0, "cy": 0.0}))
    assert view._camera == (2.0, 4.0, -3.0)

    view._on_camera_message(None, _Result({"scope": scope, "scale": 20.0, "cx": 0.0, "cy": 0.0}))
    assert view._camera == (8.0, 0.0, 0.0)


def _render_view():
    view = GraphView.__new__(GraphView)
    view._kind = "root"
    view._entity_id = 314159
    view._root_source = "virtual"
    view._file_mode = "both"
    view._tag_mode = "both"
    view._center = None
    view._empty = "empty"
    view._show_edge_info = False
    view._highlight_groups = []
    view._highlight_serial = 0
    view._camera = (1.2, 30.0, -10.0)
    view._rendered_key = None
    view._layout_positions = {}
    view._layout_scope = None
    view._layout_previous = None
    view._layout_signature = None
    view._node_data = {}
    nodes = [
        _Node("t1", "A", "tag"),
        _Node("f1", "a.md", "file"),
        _Node("f2", "b.md", "file"),
    ]
    edges = [_Edge("t1", "f1", "", "")]
    view._nodes, view._edges, view._node_counts = GraphView._virtual_root_layers(nodes, edges)
    view._is_virtual_root = True
    pages: list[str] = []
    view._webview = SimpleNamespace(load_html=lambda html, base: pages.append(html))
    graph_view_module._RENDER_CACHE.clear()
    view._render()
    return view, pages


def test_virtual_root_page_has_lod_group_and_camera_state() -> None:
    _view_render, pages = _render_view()

    assert len(pages) == 1
    page = pages[0]
    assert "<body class='virtual-root'>" in page
    assert "body.virtual-root.lod .count" in page
    assert 'class="node group"' in page
    assert 'class="count"' in page
    assert 'id="world"' in page
    assert "const initialCamera=[1.2, 30.0, -10.0];" in page
    assert 'const graphScope="root|314159|virtual|both|both";' in page


def test_arrow_markers_use_a_fixed_world_size() -> None:
    _view_render, pages = _render_view()
    page = pages[0]
    size = f"{graph_view_module._ARROW_MARKER_SIZE:g}"

    assert 'markerUnits="userSpaceOnUse"' in page
    assert f'markerWidth="{size}"' in page
    assert f'markerHeight="{size}"' in page
    assert "m.setAttribute('markerUnits','userSpaceOnUse')" in page
    assert f"m.setAttribute('markerWidth','{size}')" in page
    assert f"m.setAttribute('markerHeight','{size}')" in page


def test_layout_reuses_previous_positions_after_incremental_change() -> None:
    view = _view()
    view._center = None
    first = view._layout()
    view._layout_previous = {key: (value[0], value[1]) for key, value in first.items()}
    view._nodes.append(_Node("f4", "new.md", "file"))
    view._edges.append(_Edge("t1", "f4", "child", ""))

    second = view._layout()

    for key in first:
        assert second[key][:2] == first[key][:2]
    assert "f4" in second
