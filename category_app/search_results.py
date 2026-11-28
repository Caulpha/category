"""Pure preparation of search-result entries and batch item lists.

The GTK view still builds widgets, but the merge/rank bookkeeping lives here
so it can be tested without a display or a database.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


def collect_tag_ids(
    basic: dict[str, Any],
    related: list[dict[str, Any]],
    semantic_hits: list[dict[str, Any]],
) -> set[int]:
    ids: set[int] = set()
    for hit in semantic_hits:
        if hit.get("kind") in {"tag_name", "tag_info"}:
            ids.add(int(hit["id"]))
    for tag in [*basic.get("tags_name", []), *basic.get("tags_info", [])]:
        ids.add(int(tag["tag_id"]))
    for item in related:
        if item.get("kind") == "tag":
            ids.add(int(item["id"]))
    return ids


def _semantic_badge(label: str, score: Any) -> str:
    if isinstance(score, (int, float)):
        return f"{label} {score * 100:.1f}%"
    return label


def merge_file_entries(
    files: list[dict[str, Any]], semantic_files: list[dict[str, Any]]
) -> dict[int, dict[str, Any]]:
    entries: dict[int, dict[str, Any]] = {}
    for item in files:
        fid = int(item["file_id"])
        entry = entries.setdefault(
            fid, {"name": item["original_name"] or item["rel_path"], "badges": []}
        )
        entry["badges"].append("匹配")
    for hit in semantic_files:
        fid = int(hit["id"])
        entry = entries.setdefault(fid, {"name": hit.get("text", ""), "badges": []})
        entry["badges"].append(_semantic_badge("语义匹配", hit.get("score")))
    return entries


def merge_tag_entries(
    tags_name: list[dict[str, Any]],
    tags_info: list[dict[str, Any]],
    sem_names: list[dict[str, Any]],
    sem_infos: list[dict[str, Any]],
    names: dict[int, str],
) -> dict[int, dict[str, Any]]:
    entries: dict[int, dict[str, Any]] = {}

    def add_tag(tag_id: int, name: str, badge: str) -> None:
        entry = entries.setdefault(int(tag_id), {"name": name, "badges": []})
        if badge not in entry["badges"]:
            entry["badges"].append(badge)

    for tag in tags_name:
        add_tag(tag["tag_id"], tag["tag_name"], "名称匹配")
    for tag in tags_info:
        add_tag(tag["tag_id"], tag["tag_name"], "备注匹配")
    for hit in sem_names:
        tag_id = int(hit["id"])
        add_tag(
            tag_id,
            names.get(tag_id, hit.get("text", "")),
            _semantic_badge("名称语义匹配", hit.get("score")),
        )
    for hit in sem_infos:
        tag_id = int(hit["id"])
        add_tag(
            tag_id,
            names.get(tag_id, hit.get("text", "")),
            _semantic_badge("备注语义匹配", hit.get("score")),
        )
    return entries


def batch_items(
    file_entries: dict[int, dict[str, Any]],
    tag_entries: dict[int, dict[str, Any]],
) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    files = [(int(fid), entry["name"]) for fid, entry in file_entries.items()]
    tags = [(int(tid), entry["name"]) for tid, entry in tag_entries.items()]
    return files, tags


@dataclass(slots=True)
class PreparedResults:
    file_entries: dict[int, dict[str, Any]]
    tag_entries: dict[int, dict[str, Any]]
    file_batch: list[tuple[int, str]]
    tag_batch: list[tuple[int, str]]
    batch_keys: set[tuple[str, int]]


def prepare(
    basic: dict[str, Any],
    related: list[dict[str, Any]],
    semantic_hits: list[dict[str, Any]],
    names: dict[int, str],
    infos: dict[int, str],
) -> PreparedResults:
    sem_files = [h for h in semantic_hits if h.get("kind") == "file"]
    sem_names = [h for h in semantic_hits if h.get("kind") == "tag_name"]
    sem_infos = [h for h in semantic_hits if h.get("kind") == "tag_info"]
    file_entries = merge_file_entries(basic["files"], sem_files)
    tag_entries = merge_tag_entries(
        basic.get("tags_name", []),
        basic.get("tags_info", []),
        sem_names,
        sem_infos,
        names,
    )
    for tid, entry in tag_entries.items():
        entry["info"] = infos.get(tid, "")
    file_batch, tag_batch = batch_items(file_entries, tag_entries)
    batch_keys = {
        ("file", int(fid)) for fid, _name in file_batch
    } | {
        ("tag", int(tid)) for tid, _name in tag_batch
    }
    return PreparedResults(
        file_entries=file_entries,
        tag_entries=tag_entries,
        file_batch=file_batch,
        tag_batch=tag_batch,
        batch_keys=batch_keys,
    )
