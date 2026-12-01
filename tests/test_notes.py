from __future__ import annotations

from category_app.notes import skeleton


def test_skeleton_keeps_only_headings():
    text = "# Paper\n\nintro\n\n## Method\n\nbody\n"
    assert skeleton(text) == "# Paper\n\n## Method\n"


def test_skeleton_is_empty_without_headings():
    assert skeleton("plain text\n") == ""
