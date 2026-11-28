from dataclasses import fields

from category_app.multae_outline import (
    MAX_LEVEL,
    OutlineNode,
    insert_heading,
    parse_outline,
    replace_heading_title,
)
from category_app.multae_outline_graph import OutlineEdge, build_outline_layout


def test_parse_nested_headings() -> None:
    text = "# A\nalpha\n## B\nbeta\n### C\ngamma\n## D\ndelta\n# E\nepsilon\n"
    outline = parse_outline(text)
    assert [node.title for node in outline.nodes] == ["A", "B", "C", "D", "E"]
    assert [node.level for node in outline.nodes] == [1, 2, 3, 2, 1]
    assert outline.root.children[0].title == "A"
    assert [child.title for child in outline.root.children[0].children] == ["B", "D"]
    assert outline.nodes[0].end_offset == text.index("# E")
    assert outline.nodes[1].end_offset == text.index("## D")
    assert outline.nodes[-1].end_offset == len(text)
    assert outline.find_by_path((0, 0, 0)).title == "C"
    assert outline.find_by_path((9,)) is None


def test_level_jump_is_clamped() -> None:
    outline = parse_outline("# A\n### C\n")
    node = outline.nodes[1]
    assert node.title == "C"
    assert node.level == 2
    assert node.path == (0, 0)


def test_fenced_code_and_comments_are_ignored() -> None:
    text = "# A\n```\n# not a heading\n```\n<!--\n## hidden\n-->\n## B\n"
    outline = parse_outline(text)
    assert [node.title for node in outline.nodes] == ["A", "B"]


def test_inline_comment_skips_heading_line() -> None:
    text = "# A <!-- hidden -->\n## B\n"
    outline = parse_outline(text)
    assert [node.title for node in outline.nodes] == ["B"]


def test_empty_and_closing_hash_titles() -> None:
    text = "# \n# Valid ###\n## \n"
    outline = parse_outline(text)
    assert [node.title for node in outline.nodes] == ["Valid"]
    assert outline.skipped == 2


def test_crlf_offsets_and_title_offsets() -> None:
    text = "# A\r\nbody\r\n## B\r\n"
    outline = parse_outline(text)
    assert [node.title for node in outline.nodes] == ["A", "B"]
    assert text[outline.nodes[0].title_offset :].startswith("A")
    assert text[outline.nodes[1].title_offset :].startswith("B")


def test_node_cap() -> None:
    text = "\n".join(f"# H{index}" for index in range(5)) + "\n"
    outline = parse_outline(text, max_nodes=3)
    assert [node.title for node in outline.nodes] == ["H0", "H1", "H2"]
    assert outline.truncated


def test_insert_child_and_sibling() -> None:
    text = "# A\n\nbody\n"
    outline = parse_outline(text)
    child_text, start, end = insert_heading(text, outline.nodes[0], "child", "B")
    assert child_text[start:end] == "B"
    child_outline = parse_outline(child_text)
    assert [node.title for node in child_outline.nodes] == ["A", "B"]
    assert child_outline.nodes[1].level == 2

    sibling_text, start, end = insert_heading(child_text, child_outline.nodes[1], "sibling", "C")
    assert sibling_text[start:end] == "C"
    sibling_outline = parse_outline(sibling_text)
    assert [node.title for node in sibling_outline.nodes] == ["A", "B", "C"]
    assert sibling_outline.nodes[2].level == 2


def test_insert_top_level_after_document() -> None:
    text = "# A\n\nbody"
    outline = parse_outline(text)
    new_text, start, end = insert_heading(text, outline.nodes[0], "top", "B")
    assert new_text[start:end] == "B"
    assert parse_outline(new_text).nodes[-1].title == "B"


def test_insert_at_level_cap() -> None:
    node = OutlineNode(
        title="leaf",
        level=MAX_LEVEL,
        offset=0,
        title_offset=2,
        line=0,
    )
    try:
        insert_heading("# leaf\n", node, "child")
    except ValueError as exc:
        assert "上限" in str(exc)
    else:
        raise AssertionError("expected level cap error")


def test_replace_heading_title_checks_offset() -> None:
    text = "# A\nbody\n"
    outline = parse_outline(text)
    new_text, start, end = replace_heading_title(text, outline.nodes[0], "Renamed")
    assert new_text[:start] == "# "
    assert new_text[start:end] == "Renamed"
    assert parse_outline(new_text).nodes[0].title == "Renamed"

    stale = OutlineNode(
        title="A",
        level=1,
        offset=0,
        title_offset=2,
        line=0,
    )
    try:
        replace_heading_title("# B\n", stale, "C")
    except ValueError as exc:
        assert "失效" in str(exc)
    else:
        raise AssertionError("expected stale offset error")


def test_outline_graph_layout_has_parent_child_edges_only() -> None:
    outline = parse_outline("# A\nalpha\n## B\nbeta\n### C\ngamma\n## D\ndelta\n# E\nepsilon\n")
    layout = build_outline_layout(outline, root_title="文档")

    assert len(layout.nodes) == len(outline.nodes) + 1
    assert len(layout.edges) == len(outline.nodes)
    assert layout.nodes[0].node.synthetic
    assert layout.nodes[0].label == "文档"
    assert [item.label for item in layout.nodes[1:]] == ["A", "E", "B", "D", "C"]
    assert {field.name for field in fields(OutlineEdge)} == {"source", "target"}
    assert all(edge.source.synthetic or edge.source.level < edge.target.level
               for edge in layout.edges)
    positions = {(item.node.title, item.depth) for item in layout.nodes}
    assert ("C", 3) in positions
    assert ("B", 2) in positions


def test_outline_graph_layout_is_capped_and_keeps_edges_inside() -> None:
    outline = parse_outline("\n".join(f"# H{index}" for index in range(10)) + "\n")
    layout = build_outline_layout(outline, root_title="文档", max_nodes=4)
    assert len(layout.nodes) == 4
    assert layout.truncated
    allowed = {id(item.node) for item in layout.nodes}
    assert all(id(edge.source) in allowed and id(edge.target) in allowed
               for edge in layout.edges)
