"""Read-only service helpers used by the directory sidebar."""

from __future__ import annotations

from pathlib import Path


def test_list_dir_uses_the_registered_root_for_nested_files(tmp_path, monkeypatch):
    from category_app import service

    root = (tmp_path / "Learning").resolve()
    nested = root / "English"
    nested.mkdir(parents=True)
    (nested / "from_paper.md").write_text("paper", encoding="utf-8")
    seen: list[tuple[Path, list[str]]] = []

    def fake_registered(_conn, base, rel_paths):
        seen.append((base, list(rel_paths)))
        return {
            "English/from_paper.md": {
                "file_id": 3, "mime": "text/markdown", "tag_count": 0,
            }
        }

    monkeypatch.setattr(service, "_registered_files", fake_registered)

    data = service.list_dir(object(), nested, roots=[root])

    entries = [entry for entry in data["entries"] if entry["name"] == "from_paper.md"]
    assert entries and entries[0]["registered"] is True
    assert entries[0]["file_id"] == 3
    assert seen == [(root, ["English/from_paper.md"])]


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


def test_graph_directory_builds_roots_and_directed_children(monkeypatch):
    from category_app import service

    rows = [
        {
            "src": 1, "dst": 2,
            "src_name": "A", "src_path": "a.md", "src_mime": "text/markdown",
            "src_root": "/root",
            "dst_name": "B", "dst_path": "b.md", "dst_mime": "text/markdown",
            "dst_root": "/root",
        },
        {
            "src": 3, "dst": 1,
            "src_name": "C", "src_path": "c.md", "src_mime": "text/markdown",
            "src_root": "/root",
            "dst_name": "A", "dst_path": "a.md", "dst_mime": "text/markdown",
            "dst_root": "/root",
        },
    ]
    monkeypatch.setattr(
        service.db, "one",
        lambda *_args, **_kwargs: {"tag_id": 9, "tag_name": "parent"},
    )
    monkeypatch.setattr(
        service.db, "rows",
        lambda *_args, **_kwargs: rows,
    )

    data = service.graph_directory(None, 9)

    assert data is not None
    assert data["roots"] == [3]
    assert data["children"] == {1: [2], 3: [1]}
    assert data["nodes"][2]["label"] == "B"
    assert data["nodes"][2]["path"] == "/root/b.md"


def test_graph_directory_keeps_one_root_for_a_cycle(monkeypatch):
    from category_app import service

    rows = [
        {
            "src": 1, "dst": 2,
            "src_name": "A", "src_path": "a", "src_mime": None, "src_root": "/r",
            "dst_name": "B", "dst_path": "b", "dst_mime": None, "dst_root": "/r",
        },
        {
            "src": 2, "dst": 1,
            "src_name": "B", "src_path": "b", "src_mime": None, "src_root": "/r",
            "dst_name": "A", "dst_path": "a", "dst_mime": None, "dst_root": "/r",
        },
    ]
    monkeypatch.setattr(service.db, "one", lambda *_a, **_k: {"tag_id": 1, "tag_name": "cycle"})
    monkeypatch.setattr(service.db, "rows", lambda *_a, **_k: rows)

    data = service.graph_directory(None, 1)

    assert data is not None
    assert data["roots"] == [1]
    assert data["children"] == {1: [2], 2: [1]}


def test_root_graph_for_graph_directory_omits_the_root_tag(monkeypatch):
    from category_app import service

    monkeypatch.setattr(
        service,
        "get_tag",
        lambda *_a, **_k: {"tag_id": 9, "tag_name": "parent"},
    )
    monkeypatch.setattr(
        service,
        "graph_directory",
        lambda *_a, **_k: {
            "nodes": {
                1: {"file_id": 1, "label": "A", "path": "/root/a", "mime": None},
                2: {"file_id": 2, "label": "B", "path": "/root/b", "mime": None},
            },
            "children": {1: [2]},
            "roots": [1],
        },
    )

    data = service.root_graph(None, 9, "graph")

    assert data["title"] == "关系图：parent"
    assert data["center"] is None
    assert {node["key"] for node in data["nodes"]} == {"f1", "f2"}
    assert [node["kind"] for node in data["nodes"]] == ["file", "file"]
    assert data["edges"] == [{"src": "f1", "dst": "f2", "label": "", "info": ""}]
    assert data["edge_info"] is False


def test_root_graph_for_virtual_directory_hides_root_and_links_files(monkeypatch):
    from category_app import service

    tag_rows = [
        {
            "src": 9, "dst": 1, "src_name": "root", "src_info": "",
            "dst_name": "A", "dst_info": "",
        },
        {
            "src": 1, "dst": 2, "src_name": "A", "src_info": "",
            "dst_name": "B", "dst_info": "",
        },
    ]
    file_rows = [
        {
            "tag_id": 9, "file_id": 4, "name": "direct", "rel_path": "direct",
            "mime": None, "root_key": "/root",
        },
        {
            "tag_id": 1, "file_id": 5, "name": "child", "rel_path": "child",
            "mime": None, "root_key": "/root",
        },
    ]

    def fake_rows(_conn, sql, *_args, **_kwargs):
        if "from category.file_tag" in sql:
            return file_rows
        if "from category.tag_rel" in sql:
            return tag_rows
        return []

    monkeypatch.setattr(service, "get_tag", lambda *_a, **_k: {"tag_id": 9, "tag_name": "root"})
    monkeypatch.setattr(service.db, "rows", fake_rows)

    data = service.root_graph(None, 9, "virtual")

    assert data["title"] == "关系图：root"
    assert data["center"] is None
    assert {node["key"] for node in data["nodes"]} == {"t1", "t2", "f4", "f5"}
    assert "t9" not in {node["key"] for node in data["nodes"]}
    assert data["edges"] == [
        {"src": "t1", "dst": "t2", "label": "", "info": ""},
        {"src": "t1", "dst": "f5", "label": "", "info": ""},
    ]
    assert data["edge_info"] is False


def test_graph_directory_cache_is_revision_aware(monkeypatch):
    from category_app import service

    service.clear_graph_directory_cache()

    class _Info:
        dbname = "category-cache-test"

    class _Conn:
        info = _Info()

    conn = _Conn()
    calls: list[int] = []
    revisions = {1: 1, 2: 1}
    meta = [0]

    def fake_directory(_conn, tag_id):
        calls.append(tag_id)
        return {
            "tag_id": tag_id,
            "tag_name": f"tag-{tag_id}",
            "nodes": {},
            "children": {},
            "roots": [],
        }

    monkeypatch.setattr(service, "graph_directory", fake_directory)
    monkeypatch.setattr(service.db, "scalar", lambda *_args, **_kwargs: meta[0])
    monkeypatch.setattr(
        service.db,
        "rows",
        lambda *_args, **_kwargs: [
            {"tag_id": tag_id, "revision": revision}
            for tag_id, revision in revisions.items()
        ],
    )

    try:
        first = service.graph_directories_cached(conn, [1, 2])
        assert calls == [1, 2]
        assert first[1]["tag_name"] == "tag-1"

        second = service.graph_directories_cached(conn, [1, 2])
        assert calls == [1, 2]
        assert second[1]["tag_name"] == "tag-1"

        revisions[1] += 1
        service.graph_directories_cached(conn, [1, 2])
        assert calls == [1, 2, 1]

        meta[0] += 1
        service.graph_directories_cached(conn, [1, 2])
        assert calls == [1, 2, 1, 1, 2]
    finally:
        service.clear_graph_directory_cache()


def test_list_dir_batches_registered_file_lookup(tmp_path, monkeypatch):
    from category_app import service

    root = (tmp_path / "Learning").resolve()
    root.mkdir(parents=True)
    (root / "a.md").write_text("a", encoding="utf-8")
    (root / "b.md").write_text("b", encoding="utf-8")
    seen: list[list[str]] = []

    def fake_registered(_conn, _base, rel_paths):
        seen.append(sorted(rel_paths))
        return {
            "a.md": {"file_id": 1, "mime": "text/markdown", "tag_count": 2},
            "b.md": {"file_id": 2, "mime": "text/markdown", "tag_count": 0},
        }

    monkeypatch.setattr(service, "_registered_files", fake_registered)

    data = service.list_dir(object(), root, roots=[root])
    by_name = {entry["name"]: entry for entry in data["entries"]}
    assert seen == [["a.md", "b.md"]]
    assert by_name["a.md"]["file_id"] == 1
    assert by_name["a.md"]["tag_count"] == 2
    assert by_name["b.md"]["registered"] is True


def test_tag_rows_fetches_virtual_children_in_one_query(monkeypatch):
    from category_app import service

    seen = []
    rows = [
        {"tag_id": 3, "tag_name": "three", "tag_info": None},
        {"tag_id": 1, "tag_name": "one", "tag_info": None},
    ]

    def fake_rows(_conn, _sql, params):
        seen.append(params)
        return rows

    monkeypatch.setattr(service.db, "rows", fake_rows)

    result = service._tag_rows(object(), [3, 1, 3])

    assert seen == [([3, 1],)]
    assert set(result) == {1, 3}
    assert result[3]["tag_name"] == "three"


def test_virtual_root_batches_child_tag_lookup(monkeypatch):
    from category_app import service

    child_calls: list[list[int]] = []
    root_calls: list[int] = []

    def fake_tag_row(_conn, tag_id):
        root_calls.append(tag_id)
        return {"tag_id": tag_id, "tag_name": "root", "tag_info": None}

    def fake_tag_rows(_conn, tag_ids):
        child_calls.append(list(tag_ids))
        return {
            2: {"tag_id": 2, "tag_name": "two", "tag_info": None},
            3: {"tag_id": 3, "tag_name": "three", "tag_info": None},
        }

    monkeypatch.setattr(service, "_tag_row", fake_tag_row)
    monkeypatch.setattr(service, "_tag_rows", fake_tag_rows)
    monkeypatch.setattr(service.db, "one", lambda *_a, **_k: {"is_symmetric": False})
    monkeypatch.setattr(
        service,
        "_virtual_edges",
        lambda *_a, **_k: [{"src": 1, "dst": 2}, {"src": 1, "dst": 3}],
    )
    monkeypatch.setattr(service, "_virtual_files", lambda *_a, **_k: [])

    data = service.virtual_root(None, 1)

    assert data is not None
    assert root_calls == [1]
    assert child_calls == [[2, 3]]
    assert [child["tag_name"] for child in data["children"]] == ["two", "three"]


def test_virtual_root_graph_keeps_more_than_two_hundred_units(monkeypatch):
    from category_app import service

    tag_rows = [
        {
            "src": 9,
            "dst": 1000 + index,
            "src_name": "root",
            "src_info": "",
            "dst_name": f"tag-{index}",
            "dst_info": "",
        }
        for index in range(201)
    ]
    file_rows = [
        {
            "tag_id": 1000,
            "file_id": 2000 + index,
            "name": f"file-{index}.md",
            "rel_path": f"file-{index}.md",
            "mime": None,
            "root_key": "/root",
        }
        for index in range(201)
    ]

    def fake_rows(_conn, sql, *_args, **_kwargs):
        if "from category.file_tag" in sql:
            return file_rows
        if "from category.tag_rel" in sql:
            return tag_rows
        return []

    monkeypatch.setattr(
        service, "get_tag", lambda *_a, **_k: {"tag_id": 9, "tag_name": "root"}
    )
    monkeypatch.setattr(service.db, "rows", fake_rows)

    data = service.root_graph(None, 9, "virtual")

    assert len(data["nodes"]) == 402
    assert len(data["edges"]) == 201


def test_graph_queries_do_not_apply_row_limits(monkeypatch):
    from category_app import service

    captured: list[str] = []
    center = {
        "tag_id": 1,
        "tag_name": "tag",
        "tag_info": "",
        "file_id": 1,
        "original_name": None,
        "rel_path": "a.md",
        "mime": None,
        "root_key": "/root",
    }

    def fake_rows(_conn, sql, *_args, **_kwargs):
        captured.append(sql)
        return []

    monkeypatch.setattr(service.db, "rows", fake_rows)
    monkeypatch.setattr(service.db, "one", lambda *_a, **_k: center)
    monkeypatch.setattr(service, "get_tag", lambda *_a, **_k: center)

    service.graph_directory(None, 1)
    service.root_graph(None, 1, "virtual")
    service.file_graph(None, 1)
    service.tag_graph(None, 1, "both")
    service.tag_graph(None, 1, "relation")

    assert captured
    assert all("limit" not in sql.lower() for sql in captured)
