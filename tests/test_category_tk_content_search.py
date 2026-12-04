from pathlib import Path

from category_tk.content_search import search_contents


def test_content_search_is_case_insensitive_and_reports_lines(tmp_path: Path) -> None:
    note = tmp_path / "note.md"
    note.write_text("# Header\nA Needle here\nother\n", encoding="utf-8")
    hits = search_contents([tmp_path], "needle")
    assert len(hits) == 1
    assert hits[0].path == note
    assert hits[0].line_number == 2
    assert "Needle" in hits[0].line


def test_content_search_skips_binary_and_hidden_files(tmp_path: Path) -> None:
    (tmp_path / "binary.dat").write_bytes(b"needle\x00")
    hidden = tmp_path / ".hidden"
    hidden.mkdir()
    (hidden / "note.md").write_text("needle\n", encoding="utf-8")
    (tmp_path / "visible.txt").write_text("nothing\n", encoding="utf-8")
    assert search_contents([tmp_path], "needle") == []


def test_content_search_honours_the_limit(tmp_path: Path) -> None:
    for index in range(5):
        (tmp_path / f"{index}.md").write_text(f"needle {index}\n", encoding="utf-8")
    hits = search_contents([tmp_path], "needle", limit=2)
    assert len(hits) == 2


def test_content_search_ignores_empty_queries(tmp_path: Path) -> None:
    (tmp_path / "note.md").write_text("needle\n", encoding="utf-8")
    assert search_contents([tmp_path], "   ") == []
