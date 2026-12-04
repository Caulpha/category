"""Small, UI-free helpers shared by the Tk frontend and its tests."""

from __future__ import annotations

from pathlib import Path
from typing import Iterable


def path_identity(path: Path, roots: Iterable[str | Path]) -> tuple[Path, str] | None:
    """Return ``(root, relative_path)`` when *path* is inside a registered root."""
    target = Path(path).expanduser().resolve()
    candidates = [Path(root).expanduser().resolve() for root in roots]
    matching = [root for root in candidates if target == root or root in target.parents]
    if not matching:
        return None
    root = max(matching, key=lambda item: len(item.parts))
    return root, target.relative_to(root).as_posix()


def file_path(root_key: str | Path, rel_path: str | Path) -> Path:
    """Resolve a database file row back to its on-disk path."""
    return Path(root_key).expanduser() / Path(rel_path)
