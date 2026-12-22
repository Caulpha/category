from pathlib import Path

from category_app import semantic
from category_app.config import Config


def test_model_root_prefers_explicit_directory(monkeypatch, tmp_path: Path) -> None:
    target = tmp_path / "models"
    monkeypatch.setenv("CATEGORY_MODEL_DIR", str(target))
    assert semantic._model_root() == target


def test_model_root_uses_xdg_data_home(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("CATEGORY_MODEL_DIR", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    assert semantic._model_root() == tmp_path / "data" / "category" / "models"


def test_index_identity_distinguishes_local_and_remote() -> None:
    local = {"backend": "local", "model": "bge-small-zh-v1.5", "api_base": "http://ignored"}
    assert semantic.index_identity(local) == {
        "backend": "local",
        "model": "BAAI/bge-small-zh-v1.5",
    }
    remote = {
        "backend": "remote",
        "model": "Qwen/Qwen3-Embedding-0.6B",
        "api_base": "http://localhost:8000/v1/",
    }
    assert semantic.index_identity(remote) == {
        "backend": "remote",
        "model": "Qwen/Qwen3-Embedding-0.6B",
        "api_base": "http://localhost:8000/v1",
    }
    remote_key = dict(remote, api_key="secret")
    assert semantic.index_identity(remote_key) == semantic.index_identity(remote)


def test_index_metadata_detects_model_changes(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    local = {"backend": "local", "model": "bge-small-zh-v1.5"}
    remote = {"backend": "remote", "model": "bge-small-zh-v1.5", "api_base": "http://x/v1"}
    assert semantic.index_matches(local)
    semantic._write_index_meta(semantic.index_identity(local))
    assert semantic.index_matches(local)
    assert not semantic.index_matches(remote)
    assert not semantic.index_matches({"backend": "local", "model": "Qwen/Qwen3-Embedding-0.6B"})
    semantic._meta_path().write_text("{bad", encoding="utf-8")
    assert semantic._read_index_meta() == {}
    assert not semantic.index_matches(local)


def test_prepare_index_resets_when_identity_changes(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    resets: list[str] = []
    monkeypatch.setattr(semantic, "reset_index", lambda: resets.append("reset"))
    current = {"backend": "local", "model": "bge-small-zh-v1.5"}
    changed = {"backend": "local", "model": "Qwen/Qwen3-Embedding-0.6B"}
    semantic._write_index_meta(semantic.index_identity(current))
    assert semantic.prepare_index(current) is False
    assert resets == []
    assert semantic.prepare_index(changed) is True
    assert resets == ["reset"]


def test_prepare_index_adopts_legacy_table(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(semantic, "_index_table_exists", lambda: True)
    config = {"backend": "local", "model": "bge-small-zh-v1.5"}
    assert semantic.prepare_index(config) is False
    assert semantic._read_index_meta() == semantic.index_identity(config)


def test_remote_status_requires_endpoint(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(semantic, "_missing", lambda backend: [])
    config = Config(tmp_path / "config.json")
    config.data["semantic"].update({"enabled": True, "backend": "remote", "api_base": ""})
    state = semantic.status(config)
    assert state["available"] is False
    assert "api_base" in state["reason"]
    config.data["semantic"]["api_base"] = "http://localhost:8000/v1"
    assert semantic.status(config)["available"] is True
