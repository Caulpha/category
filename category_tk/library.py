"""Small, UI-free helpers shared by the Tk frontend and its tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable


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


def relation_view(row: dict[str, Any], inbound: bool) -> tuple[str, str, str]:
    """Return the direction, relation name and target label for a file edge."""
    target = row.get("other_name") or row.get("other_path") or f"#{row.get('other_id')}"
    return (
        "←" if inbound else "→",
        str(row.get("rel_name") or ""),
        str(target),
    )


def validate_file_name(name: str) -> str:
    """Return a safe single path component, raising ValueError when invalid."""
    clean = name.strip()
    if not clean or clean in {".", ".."}:
        raise ValueError("文件名不能为空")
    if any(ch in clean for ch in ("/", "\\", "\x00")):
        raise ValueError("文件名不能包含路径分隔符")
    if any(ch in clean for ch in ':?*"<>|'):
        raise ValueError("文件名不能包含 : ? * \" < > |")
    if any(ord(ch) < 32 for ch in clean):
        raise ValueError("文件名不能包含控制字符")
    return clean
