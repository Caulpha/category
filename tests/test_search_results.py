from __future__ import annotations

from category_app import search_results


def test_collect_tag_ids_deduplicates_all_sources():
    basic = {
        "tags_name": [{"tag_id": 1}],
        "tags_info": [{"tag_id": 2}],
    }
    related = [{"kind": "tag", "id": 2}, {"kind": "file", "id": 9}]
    semantic = [
        {"kind": "tag_name", "id": 3},
        {"kind": "tag_info", "id": 4},
        {"kind": "file", "id": 8},
    ]
    assert search_results.collect_tag_ids(basic, related, semantic) == {1, 2, 3, 4}


def test_merge_file_entries_keeps_match_and_semantic_badges():
    entries = search_results.merge_file_entries(
        [
            {"file_id": 1, "original_name": "A.md", "rel_path": "a.md"},
            {"file_id": 2, "original_name": "", "rel_path": "sub/b.md"},
        ],
        [
            {"kind": "file", "id": 1, "text": "A 语义", "score": 0.876},
            {"kind": "file", "id": 3, "text": "C", "score": None},
        ],
    )
    assert entries[1]["name"] == "A.md"
    assert entries[1]["badges"] == ["匹配", "语义匹配 87.6%"]
    assert entries[2]["name"] == "sub/b.md"
    assert entries[3] == {"name": "C", "badges": ["语义匹配"]}


def test_merge_tag_entries_deduplicates_badges_and_prefers_loaded_name():
    entries = search_results.merge_tag_entries(
        [{"tag_id": 1, "tag_name": "旧名"}],
        [{"tag_id": 1, "tag_name": "旧名"}],
        [{"kind": "tag_name", "id": 1, "text": "语义名", "score": 0.5}],
        [{"kind": "tag_info", "id": 2, "text": "备注命中"}],
        {1: "数据库名", 2: "数据库备注名"},
    )
    assert entries[1]["name"] == "旧名"
    assert entries[1]["badges"] == ["名称匹配", "备注匹配", "名称语义匹配 50.0%"]
    assert entries[2]["name"] == "数据库备注名"
    assert entries[2]["badges"] == ["备注语义匹配"]


def test_batch_items_preserve_entry_order_and_ids():
    files, tags = search_results.batch_items(
        {2: {"name": "B"}, 1: {"name": "A"}},
        {4: {"name": "T"}},
    )
    assert files == [(2, "B"), (1, "A")]
    assert tags == [(4, "T")]
