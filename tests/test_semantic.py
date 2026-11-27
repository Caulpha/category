from pathlib import Path

from category_app import semantic


def test_model_root_prefers_explicit_directory(monkeypatch, tmp_path: Path) -> None:
    target = tmp_path / "models"
    monkeypatch.setenv("CATEGORY_MODEL_DIR", str(target))
    assert semantic._model_root() == target


def test_model_root_uses_xdg_data_home(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("CATEGORY_MODEL_DIR", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    assert semantic._model_root() == tmp_path / "data" / "category" / "models"
