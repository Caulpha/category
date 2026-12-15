from __future__ import annotations

import pytest

from category_app.multae_blocks import (
    BlockTree,
    escape_heading_lines,
    heading_conflicts,
    parse_blocks,
)

SAMPLE = """front matter

Preamble.

# Alpha

alpha body.

## Beta

beta body.

```python
## not heading
```

### Gamma
gamma
"""


def test_parse_blocks_preserves_preamble_and_bodies() -> None:
    document = parse_blocks(SAMPLE)
    assert document.preamble == "front matter\n\nPreamble.\n\n"
    assert [block.title for block in document.blocks] == ["Alpha", "Beta", "Gamma"]
    assert [block.level for block in document.blocks] == [1, 2, 3]
    assert [block.path for block in document.blocks] == [(0,), (0, 0), (0, 0, 0)]
    assert document.blocks[0].body == "\nalpha body.\n\n"
    assert "## not heading" in document.blocks[1].body
    assert document.blocks[2].body == "gamma\n"


def test_tree_links_and_find_by_path() -> None:
    document = parse_blocks(SAMPLE)
    alpha, beta, gamma = document.blocks
    assert alpha.parent is None
    assert beta.parent is alpha
    assert gamma.parent is beta
    assert alpha.children == [beta]
    assert beta.children == [gamma]
    assert document.find_by_path((0, 0, 0)) is gamma
    assert document.find_by_path((0, 1)) is None


def test_untouched_roundtrip_is_verbatim() -> None:
    document = parse_blocks(SAMPLE)
    assert document.render() == SAMPLE


def test_edited_body_only_changes_that_block() -> None:
    document = parse_blocks(SAMPLE)
    beta = document.blocks[1]
    document.set_body(beta, beta.body.replace("beta body.", "BETA BODY."))
    assert document.render() == SAMPLE.replace("beta body.", "BETA BODY.")


def test_body_without_trailing_newline_is_separated_from_next_heading() -> None:
    document = parse_blocks("# A\nbody\n# B\nnext\n")
    first = document.blocks[0]
    assert first.body == "body\n"
    document.set_body(first, "body")
    assert document.render() == "# A\nbody\n# B\nnext\n"
    assert [block.title for block in parse_blocks(document.render()).blocks] == ["A", "B"]


def test_nested_body_without_newline_is_separated_from_next_sibling() -> None:
    document = parse_blocks("# A\n## B\nbody\n## C\nnext\n")
    first_child = document.find_by_path((0, 0))
    assert first_child is not None
    document.set_body(first_child, "body")
    assert document.render() == "# A\n## B\nbody\n## C\nnext\n"


def test_last_body_without_newline_is_not_padded() -> None:
    document = parse_blocks("# A\nbody")
    document.set_body(document.blocks[0], "body")
    assert document.render() == "# A\nbody"


def test_edited_title_normalizes_only_that_heading() -> None:
    document = parse_blocks(SAMPLE)
    alpha = document.blocks[0]
    document.set_title(alpha, "  ALPHA ###  ")
    rendered = document.render()
    assert rendered.startswith("front matter\n\nPreamble.\n\n# ALPHA\n")
    assert "## Beta" in rendered


def test_no_headings_keeps_whole_document_as_preamble() -> None:
    text = "just text\n\nwithout headings"
    document = parse_blocks(text)
    assert isinstance(document, BlockTree)
    assert document.blocks == []
    assert document.preamble == text
    assert document.render() == text


def test_crlf_roundtrip() -> None:
    text = "# A\r\n\r\nbody\r\n\r\n## B\r\nmore\r\n"
    document = parse_blocks(text)
    assert document.render() == text
    assert document.blocks[0].body == "\r\nbody\r\n\r\n"


def test_heading_conflicts_ignore_fenced_code_and_comments() -> None:
    body = "text\n\n```\n## code\n```\n\n<!--\n## comment\n-->\n\n## real\n"
    conflicts = heading_conflicts(body)
    assert [line for line, _ in conflicts] == [11]


def test_invalid_heading_is_reported_and_can_be_escaped() -> None:
    document = parse_blocks("# A\n\nbody\n")
    document.set_body(document.blocks[0], "body\n\n## inserted\n")
    errors = document.validate()
    assert errors and "会被解析为标题" in errors[0]

    escaped, count = escape_heading_lines(document.blocks[0].body)
    assert count == 1
    assert "\\## inserted" in escaped
    document.set_body(document.blocks[0], escaped)
    assert document.validate() == []
    reparsed = parse_blocks(document.render())
    assert [block.title for block in reparsed.blocks] == ["A"]
    assert "\\## inserted" in reparsed.blocks[0].body


def test_heading_at_block_start_is_not_a_conflict() -> None:
    document = parse_blocks("# A\n\n## B\n")
    assert [block.title for block in document.blocks] == ["A", "B"]
    assert document.validate() == []


def test_blank_title_is_rejected() -> None:
    document = parse_blocks("# A\n")
    try:
        document.set_title(document.blocks[0], "   ")
    except ValueError:
        pass
    else:
        raise AssertionError("blank title should be rejected")


def test_move_sibling_reindexes_paths_and_renders() -> None:
    document = parse_blocks("# A\n\n## B\n\n## C\n\n# D\n")
    c = document.blocks[2]
    assert document.move(c, -1)
    assert [block.title for block in document.blocks] == ["A", "C", "B", "D"]
    assert c.path == (0, 0)
    assert document.blocks[2].path == (0, 1)
    rendered = document.render()
    assert rendered.index("## C") < rendered.index("## B")
    assert parse_blocks(rendered).render() == rendered


def test_move_before_reorders_same_parent_siblings() -> None:
    document = parse_blocks("# A\n\n## B\n\n## C\n\n## D\n")
    b, c, d = document.blocks[1:]
    assert document.move_before(d, b)
    assert [block.title for block in document.blocks] == ["A", "D", "B", "C"]
    assert d.path == (0, 0)
    assert document.render().index("## D") < document.render().index("## B")
    assert parse_blocks(document.render()).render() == document.render()


def test_move_before_rejects_different_parents() -> None:
    document = parse_blocks("# A\n\n## B\n\n# C\n")
    b = document.blocks[1]
    c = document.blocks[2]
    assert not document.move_before(b, c)
    assert document.render() == "# A\n\n## B\n\n# C\n"


def test_move_at_edge_is_rejected() -> None:
    document = parse_blocks("# A\n\n## B\n")
    alpha, beta = document.blocks
    assert not document.move(alpha, -1)
    assert not document.move(beta, 1)
    assert document.render() == "# A\n\n## B\n"


def test_remove_block_drops_subtree_and_reindexes() -> None:
    document = parse_blocks("# A\n\n## B\n\nbody\n\n# C\n")
    beta = document.blocks[1]
    assert document.remove(beta)
    assert [block.title for block in document.blocks] == ["A", "C"]
    assert document.render() == "# A\n\n# C\n"


def test_remove_top_block_keeps_preamble() -> None:
    document = parse_blocks("intro\n\n# A\n\n## B\n\n# C\n")
    alpha = document.blocks[0]
    assert document.remove(alpha)
    assert [block.title for block in document.blocks] == ["C"]
    assert document.render().startswith("intro\n\n")
    assert "# C" in document.render()


def test_add_child_appends_block_and_renders() -> None:
    document = parse_blocks("# A\n\n## B\n")
    new = document.add_child(document.blocks[0], "New child")
    assert new.parent is document.blocks[0]
    assert new.level == 2
    assert new.path == (0, 1)
    assert document.dirty
    rendered = document.render()
    assert "## New child" in rendered
    assert parse_blocks(rendered).render() == rendered


def test_add_top_appends_block_and_renders() -> None:
    document = parse_blocks("intro\n\n# A\n")
    new = document.add_top("New top")
    assert new.parent is None
    assert new.level == 1
    assert document.dirty
    rendered = document.render()
    assert rendered.startswith("intro\n\n# A\n")
    assert "# New top" in rendered
    assert parse_blocks(rendered).render() == rendered


def test_add_child_rejects_beyond_max_level() -> None:
    document = parse_blocks(
        "# L1\n\n## L2\n\n### L3\n\n#### L4\n\n##### L5\n\n###### L6\n"
    )
    with pytest.raises(ValueError):
        document.add_child(document.blocks[-1], "too deep")
