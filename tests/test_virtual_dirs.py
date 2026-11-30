from pathlib import Path
from types import SimpleNamespace

from category_app import virtual_dirs


def test_with_default_format_adds_suffix_only_when_missing() -> None:
    assert virtual_dirs._with_default_format("note", "multae") == "note.multae"
    assert virtual_dirs._with_default_format("notes.md", "multae") == "notes.md"
    assert virtual_dirs._with_default_format("  notes  ", ".md") == "notes.md"
    assert virtual_dirs._with_default_format("", "multae") == ""
    assert virtual_dirs._with_default_format("note", "") == "note.md"


class _Dummy(virtual_dirs.VirtualDirsMixin):
    def __init__(self, fmt: str) -> None:
        self.config = SimpleNamespace(new_file_format=fmt)
        self.error = ""
        self.refreshed = False

    def _error(self, message: str) -> None:
        self.error = message

    def refresh(self) -> None:
        self.refreshed = True

    def _schedule_semantic_refresh(self) -> None:
        pass


def test_virtual_add_creates_multae_container(tmp_path: Path, monkeypatch) -> None:
    calls: list[dict] = []

    def fake_register(**kwargs):
        calls.append(kwargs)
        return 1

    monkeypatch.setattr(virtual_dirs.service, "DEFAULT_DIR", tmp_path)
    monkeypatch.setattr(virtual_dirs.service, "ensure_managed_dirs", lambda: None)
    monkeypatch.setattr(virtual_dirs.operations, "register_file", fake_register)

    dummy = _Dummy("multae")
    dummy._do_add_virtual_file(1, 2, "note")

    target = tmp_path / "note.multae"
    assert target.exists()
    assert target.read_bytes().startswith(b"MULTAE")
    assert calls
    assert calls[0]["rel_path"] == Path("default") / "note.multae"
    assert calls[0]["original_name"] == "note.multae"
    assert calls[0]["tag_ids"] == [2]
    assert dummy.refreshed


def test_virtual_add_keeps_explicit_suffix(tmp_path: Path, monkeypatch) -> None:
    calls: list[dict] = []
    monkeypatch.setattr(virtual_dirs.service, "DEFAULT_DIR", tmp_path)
    monkeypatch.setattr(virtual_dirs.service, "ensure_managed_dirs", lambda: None)
    monkeypatch.setattr(
        virtual_dirs.operations,
        "register_file",
        lambda **kwargs: calls.append(kwargs) or 1,
    )

    dummy = _Dummy("multae")
    dummy._do_add_virtual_file(1, 2, "notes.md")

    assert (tmp_path / "notes.md").read_text(encoding="utf-8") == ""
    assert calls[0]["original_name"] == "notes.md"
