from pathlib import Path
from types import SimpleNamespace

from category_app.file_actions import FileActionsMixin


def test_convertible_file_detection() -> None:
    actions = FileActionsMixin()
    assert actions._can_convert_to_multae(Path("notes"))
    assert actions._can_convert_to_multae(Path("notes.md"), "text/markdown")
    assert actions._can_convert_to_multae(Path("notes.bin"), "text/plain")
    assert not actions._can_convert_to_multae(Path("notes.png"), "image/png")
    assert not actions._can_convert_to_multae(Path("notes.multae"))


class _Dummy(FileActionsMixin):
    def __init__(self, fmt: str) -> None:
        self.config = SimpleNamespace(new_file_format=fmt)
        self.error = ""

    def _error(self, message: str) -> None:
        self.error = message

    def _root_for(self, path: Path) -> Path:
        return path.parent

    def _run(self, _fn, success: str | None = None) -> bool:
        return True


def test_multae_target_drops_text_suffix() -> None:
    actions = FileActionsMixin()
    assert actions._multae_target(Path("notes")) == Path("notes.multae")
    assert actions._multae_target(Path("notes.md")) == Path("notes.multae")
    assert actions._multae_target(Path("notes.txt")) == Path("notes.multae")
    assert actions._multae_target(Path("archive.tar.gz")) == Path("archive.tar.multae")


def test_create_file_uses_default_format(tmp_path: Path) -> None:
    dummy = _Dummy("md")
    dummy._create_file(tmp_path, "note")
    assert (tmp_path / "note.md").exists()

    multae = _Dummy("multae")
    multae._create_file(tmp_path, "container")
    target = tmp_path / "container.multae"
    assert target.exists()
    assert target.read_bytes().startswith(b"MULTAE")
