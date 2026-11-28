from __future__ import annotations

from category_app.search_model import SearchTree


def _node(ident: str, *children):
    return {"id": ident, "query": ident, "positions": [], "children": list(children)}


def test_new_node_continues_sequence() -> None:
    tree = SearchTree([_node("n2"), _node("n7")])
    node = tree.new_node("next")
    assert node["id"] == "n8"
    assert node["query"] == "next"
    assert node["children"] == []


def test_walk_is_depth_first() -> None:
    tree = SearchTree([_node("n1", _node("n2"), _node("n3"))])
    assert [n["id"] for n in tree.walk()] == ["n1", "n2", "n3"]


def test_find_parent_list_matches_identity() -> None:
    child = _node("n2")
    tree = SearchTree([_node("n1", child)])
    assert tree.find_parent_list(child) is tree.nodes[0]["children"]
    assert tree.find_parent_list(_node("n1")) is None


def test_persistable_strips_ui_keys_recursively() -> None:
    child = _node("n2")
    child["parent_node"] = _node("n1")
    child["_results"] = {"basic": []}
    tree = SearchTree([_node("n1", child)])
    clean = tree.persistable()
    assert "parent_node" not in clean[0]
    assert "parent_node" not in clean[0]["children"][0]
    assert "_results" not in clean[0]["children"][0]
    assert "parent_node" in child


def test_assemble_links_parent_and_children() -> None:
    child = _node("n2")
    tree = SearchTree([_node("n1", child)])
    tree.assemble()
    assert child["parent_node"] is tree.nodes[0]
    assert tree.nodes[0]["parent_node"] is None


def test_remove_nodes_skips_descendants_and_clears_current() -> None:
    child = _node("n2")
    parent = _node("n1", child)
    sibling = _node("n3")
    tree = SearchTree([parent, sibling], expanded={"n1", "n2", "n3"})
    tree.current = child
    removed, cleared = tree.remove_nodes([parent, child])
    assert [n["id"] for n in removed] == ["n1", "n2"]
    assert cleared is True
    assert tree.current is None
    assert tree.nodes == [sibling]
    assert tree.expanded == {"n3"}


def test_remove_nodes_keeps_unrelated_current() -> None:
    first = _node("n1")
    second = _node("n2")
    tree = SearchTree([first, second])
    tree.current = second
    removed, cleared = tree.remove_nodes([first])
    assert [n["id"] for n in removed] == ["n1"]
    assert cleared is False
    assert tree.current is second


def test_search_page_no_longer_owns_tree_fields() -> None:
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    forbidden_attrs = {
        "search_nodes",
        "current_search_node",
        "search_expanded",
        "_node_seq",
        "_tree_batch_mode",
        "_tree_batch_selected",
        "_tree_batch_order",
        "_result_batch_mode",
        "_result_batch_selected",
        "_result_batch_order",
        "_sem_pending",
        "_semantic_seq",
        "_semantic_backoff_until",
        "_semantic_last_error",
        "_backfill_running",
    }
    forbidden_calls = {
        "_new_node",
        "_walk_nodes",
        "_find_parent_list",
        "_persistable_nodes",
        "_assemble_parent_links",
    }
    for rel in (
        "category_app/search_page.py",
        "category_app/app.py",
        "category_app/settings_page.py",
    ):
        tree = ast.parse((root / rel).read_text())
        for node in ast.walk(tree):
            if not isinstance(node, ast.Attribute):
                continue
            assert node.attr not in forbidden_attrs, f"{rel}: 仍直接访问 {node.attr}"
            if isinstance(node.value, ast.Name) and node.value.id in {"self", "w"}:
                assert node.attr not in forbidden_calls, f"{rel}: 仍调用旧搜索树方法 {node.attr}"


def test_batch_selection_toggle_and_select_all() -> None:
    from category_app.search_model import BatchSelection

    batch = BatchSelection()
    batch.enter(["a", "b"])
    batch.toggle("a", True)
    assert batch.selected == {"a"}
    assert batch.select_all() == {"a", "b"}
    batch.selected.update({"a", "b"})
    assert batch.select_all() == set()


def test_batch_selection_range_and_exit() -> None:
    from category_app.search_model import BatchSelection

    batch = BatchSelection()
    batch.enter(["a", "b", "c", "d"])
    assert batch.range_selection("b", "d", {"a"}) == {"a", "b", "c", "d"}
    assert batch.range_selection("z", "d", {"a"}) == {"a"}
    batch.adopt_order(["a", "b"])
    assert batch.order == ["a", "b"]
    batch.exit()
    assert batch.mode is False
    assert batch.selected == set()


def test_semantic_state_generation_and_refresh() -> None:
    from category_app.search_model import SemanticState

    state = SemanticState()
    first = state.next_generation()
    second = state.next_generation()
    assert first == 1
    assert second == 2
    assert state.is_current(second)
    assert not state.is_current(first)
    assert state.begin_refresh(100.0) is True
    assert state.begin_refresh(101.0) is False
    state.finish_refresh()
    assert state.begin_refresh(102.0) is True


def test_semantic_state_backfill_backoff() -> None:
    from category_app.search_model import SemanticState

    state = SemanticState()
    assert state.begin_backfill(10.0) is True
    assert state.begin_backfill(11.0) is False
    state.finish_backfill("boom", 20.0)
    assert state.last_error == "boom"
    assert state.backoff_until == 320.0
    assert state.begin_backfill(30.0) is False
    assert state.begin_backfill(30.0, force=True) is True
    state.finish_backfill(None, 40.0)
    assert state.last_error == ""
    assert state.backoff_until == 0.0
