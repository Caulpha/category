"""语义搜索：本地（fastembed + LanceDB）或远程（OpenAI 兼容 embeddings）。

没有安装依赖时保持关闭：GUI 的星号置灰，基础/关系搜索照常。
"""

from __future__ import annotations

import json
import os
import threading
import urllib.request
from pathlib import Path
from .paths import platform_data_home
from typing import Any

from .config import Config


class SemanticUnavailable(RuntimeError):
    pass


def _category_data_root() -> Path:
    return platform_data_home()


def _data_root() -> Path:
    return _category_data_root() / "vectors"


def vectors_root() -> Path:
    """Return the directory that stores the semantic vector index."""
    return _data_root()


def _model_root() -> Path:
    """Persistent model assets live with category data, not in disposable cache."""
    override = os.environ.get("CATEGORY_MODEL_DIR")
    if override:
        return Path(override).expanduser()
    return _category_data_root() / "models"


def _missing(backend: str = "local") -> list[str]:
    missing: list[str] = []
    try:
        import lancedb  # noqa: F401
    except Exception:
        missing.append("lancedb")
    if backend != "remote":
        try:
            import fastembed  # noqa: F401
        except Exception:
            missing.append("fastembed")
    return missing


def status(config: Config | dict[str, Any]) -> dict[str, Any]:
    sem = config.semantic if hasattr(config, "semantic") else config
    if not sem.get("enabled"):
        return {"available": False, "reason": "语义搜索未启用"}
    missing = _missing(str(sem.get("backend") or "local"))
    if missing:
        return {"available": False, "reason": "缺少依赖：" + "、".join(missing)}
    if sem.get("backend") == "remote" and not sem.get("api_base"):
        return {"available": False, "reason": "远程后端未配置 api_base"}
    return {"available": True, "reason": "", "backend": sem.get("backend"), "model": sem.get("model")}


def _require(config: Config) -> None:
    st = status(config)
    if not st["available"]:
        raise SemanticUnavailable(st["reason"])


MODEL_ALIASES = {"bge-small-zh-v1.5": "BAAI/bge-small-zh-v1.5"}
INDEX_META = "embedding.json"


def _semantic_dict(config: Config | dict[str, Any]) -> dict[str, Any]:
    return config.semantic if hasattr(config, "semantic") else config


def index_identity(config: Config | dict[str, Any]) -> dict[str, str]:
    sem = _semantic_dict(config)
    backend = str(sem.get("backend") or "local")
    model = str(sem.get("model") or "").strip() or "bge-small-zh-v1.5"
    if backend != "remote":
        model = MODEL_ALIASES.get(model, model)
    identity = {"backend": backend, "model": model}
    if backend == "remote":
        identity["api_base"] = str(sem.get("api_base") or "").strip().rstrip("/")
    return identity


def _meta_path() -> Path:
    return _data_root() / INDEX_META


def _read_index_meta() -> dict[str, Any] | None:
    path = _meta_path()
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return raw if isinstance(raw, dict) else {}


def _write_index_meta(identity: dict[str, str]) -> None:
    path = _meta_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(identity, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def index_matches(config: Config | dict[str, Any]) -> bool:
    meta = _read_index_meta()
    if meta is None:
        return True
    return bool(meta) and meta == index_identity(config)


_EMBEDDER_CACHE: dict[tuple[str, str, bool], Any] = {}
_EMBEDDER_LOCK = threading.Lock()


def _embed_local(texts: list[str], model: str, allow_download: bool = False) -> list[list[float]]:
    from fastembed import TextEmbedding

    model_name = MODEL_ALIASES.get(model, model)
    local_only = not allow_download
    cache_dir = _model_root()
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise SemanticUnavailable(f"无法创建模型缓存目录 {cache_dir}：{exc}") from exc
    key = (str(cache_dir), model_name, local_only)
    with _EMBEDDER_LOCK:
        embedder = _EMBEDDER_CACHE.get(key)
        if embedder is None:
            try:
                embedder = TextEmbedding(
                    model_name=model_name,
                    cache_dir=str(cache_dir),
                    local_files_only=local_only,
                )
            except Exception as exc:
                if local_only:
                    raise SemanticUnavailable(
                        "本地语义模型未缓存；如需下载，设置 semantic.allow_download=true "
                        "或环境变量 CATEGORY_SEMANTIC_ALLOW_DOWNLOAD=1 后重试"
                    ) from exc
                raise SemanticUnavailable(f"本地语义模型加载失败：{exc}") from exc
            _EMBEDDER_CACHE[key] = embedder
    return [list(map(float, vec)) for vec in embedder.embed(texts)]


def _embed_remote(texts: list[str], sem: dict[str, Any]) -> list[list[float]]:
    body = json.dumps({"model": sem.get("model"), "input": texts}).encode()
    request = urllib.request.Request(
        sem["api_base"].rstrip("/") + "/embeddings",
        data=body,
        headers={"Content-Type": "application/json"},
    )
    key = sem.get("api_key") or os.environ.get("CATEGORY_SEMANTIC_KEY")
    if key:
        request.add_header("Authorization", f"Bearer {key}")
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = json.loads(response.read().decode())
    return [list(map(float, item["embedding"])) for item in payload["data"]]


def embed(config: Config, texts: list[str]) -> list[list[float]]:
    _require(config)
    sem = config.semantic
    if sem.get("backend") == "remote":
        return _embed_remote(texts, sem)
    allow_download = bool(sem.get("allow_download")) or os.environ.get(
        "CATEGORY_SEMANTIC_ALLOW_DOWNLOAD", ""
    ).strip().lower() in {"1", "true", "yes", "on"}
    return _embed_local(
        texts,
        sem.get("model") or "bge-small-zh-v1.5",
        allow_download=allow_download,
    )


def _open_table(config: Config):
    import lancedb

    root = _data_root()
    root.mkdir(parents=True, exist_ok=True)
    database = lancedb.connect(str(root))
    if TABLE in database.table_names():
        return database.open_table(TABLE)
    return None


def _table_for(config: Config, rows: list[dict[str, Any]]):
    import lancedb

    if not index_matches(config):
        raise SemanticUnavailable("语义索引的嵌入模型已变更，请重新回填")
    table = _open_table(config)
    if table is not None:
        if _read_index_meta() is None:
            _write_index_meta(index_identity(config))
        return table
    root = _data_root()
    database = lancedb.connect(str(root))
    table = database.create_table(TABLE, data=rows)
    _write_index_meta(index_identity(config))
    return table


TABLE = "items_v2"


def _index_table_exists() -> bool:
    root = _data_root()
    if not root.exists():
        return False
    try:
        import lancedb

        database = lancedb.connect(str(root))
        return TABLE in database.table_names()
    except Exception:
        return False


def reset_index() -> None:
    """删除语义向量表和模型元数据，下一次回填会从空索引重建。"""
    root = _data_root()
    if root.exists():
        try:
            import lancedb
        except Exception:
            lancedb = None
        if lancedb is not None:
            database = lancedb.connect(str(root))
            database.drop_table(TABLE, ignore_missing=True)
    _meta_path().unlink(missing_ok=True)


def prepare_index(config: Config) -> bool:
    """确保向量表与当前嵌入配置匹配；不匹配时清空并要求全量回填。"""
    meta = _read_index_meta()
    if meta is not None:
        if not meta or meta != index_identity(config):
            reset_index()
            return True
        return False
    if _index_table_exists():
        _write_index_meta(index_identity(config))
    return False


def _text_for_tag(tag: dict[str, Any]) -> str:
    return " ".join(x for x in (tag.get("tag_name"), tag.get("tag_info")) if x)


def upsert_tags(config: Config, tags: list[dict[str, Any]]) -> None:
    _require(config)
    if not tags:
        return
    texts: list[str] = []
    keys: list[tuple[dict[str, Any], str]] = []
    for tag in tags:
        texts.append(tag["tag_name"])
        keys.append((tag, "tag_name"))
        info = (tag.get("tag_info") or "").strip()
        if info:
            texts.append(info)
            keys.append((tag, "tag_info"))
    vectors = embed(config, texts)
    rows = [
        {
            "key": f"tag:{int(tag['tag_id'])}:{kind}",
            "kind": kind,
            "item_id": int(tag["tag_id"]),
            "text": text,
            "vector": v,
        }
        for (tag, kind), text, v in zip(keys, texts, vectors)
    ]
    table = _table_for(config, rows)
    table.merge_insert("key").when_matched_update_all().when_not_matched_insert_all().execute(rows)


def upsert_files(config: Config, files: list[dict[str, Any]]) -> None:
    _require(config)
    if not files:
        return
    texts = [f.get("original_name") or Path(f["rel_path"]).name for f in files]
    vectors = embed(config, texts)
    rows = [
        {
            "key": f"file:{int(f['file_id'])}",
            "kind": "file",
            "item_id": int(f["file_id"]),
            "text": t,
            "vector": v,
        }
        for f, t, v in zip(files, texts, vectors)
    ]
    table = _table_for(config, rows)
    table.merge_insert("key").when_matched_update_all().when_not_matched_insert_all().execute(rows)


def update_tag(config: Config, tag: dict[str, Any]) -> None:
    """重建单个标签的名称/备注向量；备注被清空时删除旧的备注行。"""
    _require(config)
    upsert_tags(config, [tag])
    if not (tag.get("tag_info") or "").strip():
        table = _open_table(config)
        if table is not None:
            table.delete(f"key = 'tag:{int(tag['tag_id'])}:tag_info'")


def update_file(config: Config, file_row: dict[str, Any]) -> None:
    _require(config)
    upsert_files(config, [file_row])


def _delete_keys(table, keys: list[str]) -> int:
    if not keys:
        return 0
    quoted = ", ".join("'" + key.replace("'", "''") + "'" for key in keys)
    table.delete(f"key IN ({quoted})")
    return len(keys)


def remove_entities(
    config: Config,
    file_ids: list[int] | tuple[int, ...] = (),
    tag_ids: list[int] | tuple[int, ...] = (),
) -> int:
    """记录被注销/删除后，同步删除对应向量，避免语义搜索找回已不存在的实体。"""
    _require(config)
    table = _open_table(config)
    if table is None:
        return 0
    keys = [f"file:{int(fid)}" for fid in file_ids]
    for tid in tag_ids:
        keys.append(f"tag:{int(tid)}:tag_name")
        keys.append(f"tag:{int(tid)}:tag_info")
    return _delete_keys(table, keys)


def prune(config: Config, tags: list[dict[str, Any]], files: list[dict[str, Any]]) -> int:
    """删除索引中已不在数据库里的实体（例如旧版本遗留的失效向量）。"""
    _require(config)
    table = _open_table(config)
    if table is None:
        return 0
    try:
        existing = list(table.to_arrow().column("key").to_pylist())
    except Exception:
        return 0
    valid: set[str] = {f"file:{int(f['file_id'])}" for f in files}
    for tag in tags:
        valid.add(f"tag:{int(tag['tag_id'])}:tag_name")
        if (tag.get("tag_info") or "").strip():
            valid.add(f"tag:{int(tag['tag_id'])}:tag_info")
    stale = [key for key in dict.fromkeys(existing) if key not in valid]
    return _delete_keys(table, stale)


def count(config: Any) -> int:
    """当前索引进度：表不存在或读取失败按 0 处理。"""
    try:
        import lancedb

        db = lancedb.connect(str(_data_root()))
        table = db.open_table(TABLE)
        return int(table.count_rows())
    except Exception:
        return 0


def search(config: Config, query: str, top_k: int | None = None) -> list[dict[str, Any]]:
    _require(config)
    if not index_matches(config):
        raise SemanticUnavailable("语义索引的嵌入模型已变更，请重新回填")
    limit = int(top_k or config.top_k)
    table = _open_table(config)
    if table is None:
        return []
    vector = embed(config, [query])[0]
    rows = table.search(vector).limit(limit).to_list()
    results = []
    for row in rows:
        if int(row.get("item_id", 0)) <= 0:
            continue
        distance = row.get("_distance")
        score = 1.0 / (1.0 + float(distance)) if distance is not None else None
        results.append(
            {
                "kind": row.get("kind"),
                "id": int(row.get("item_id", 0)),
                "text": row.get("text", ""),
                "score": score,
            }
        )
    return results
