"""Read-only service helpers used by the directory sidebar."""

from __future__ import annotations

from pathlib import Path


def test_list_dir_uses_the_registered_root_for_nested_files(tmp_path, monkeypatch):
    from category_app import service

    root = (tmp_path / "Learning").resolve()
    nested = root / "English"
    nested.mkdir(parents=True)
    (nested / "from_paper.md").write_text("paper", encoding="utf-8")
    seen: list[tuple[Path, str]] = []

    def fake_registered(_conn, base, rel_path):
        seen.append((base, rel_path))
        return {"file_id": 3, "mime": "text/markdown", "tag_count": 0}

    monkeypatch.setattr(service, "_registered_file", fake_registered)

    data = service.list_dir(None, nested, roots=[root])

    entries = [entry for entry in data["entries"] if entry["name"] == "from_paper.md"]
    assert entries and entries[0]["registered"] is True
    assert entries[0]["file_id"] == 3
    assert seen == [(root, "English/from_paper.md")]


def test_resolve_root_uses_the_most_specific_candidate(tmp_path):
    from category_app import service

    managed = (tmp_path / "file").resolve()
    root = (managed / "Learning").resolve()
    nested = (root / "English").resolve()
    nested.mkdir(parents=True)

    assert service.resolve_root(nested, [managed, root]) == root
    assert service.resolve_root(root, [managed, root]) == root
    assert service.resolve_root(nested, [managed]) == managed
    assert service.resolve_root(nested, [tmp_path / "other"]) == nested
