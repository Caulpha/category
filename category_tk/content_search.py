"""Small, dependency-free content search for the Tk frontend."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

_SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    ".venv",
    "venv",
    "node_modules",
}
_MAX_FILE_BYTES = 1_500_000
_MAX_FILES = 4000


@dataclass(frozen=True)
class ContentHit:
    path: Path
    line_number: int
    line: str


def search_contents(
    roots: Iterable[Path],
    query: str,
    *,
    limit: int = 120,
    max_file_bytes: int = _MAX_FILE_BYTES,
    max_files: int = _MAX_FILES,
) -> list[ContentHit]:
    """Search UTF-8 text files below *roots* without a database."""
    needle = query.strip().casefold()
    if not needle:
        return []
    hits: list[ContentHit] = []
    seen: set[Path] = set()
    files = 0
    for root in roots:
        root = Path(root).expanduser()
        if not root.is_dir():
            continue
        for current, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = sorted(
                d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".")
            )
            for name in sorted(filenames):
                if files >= max_files or len(hits) >= limit:
                    return hits
                path = Path(current) / name
                try:
                    resolved = path.resolve()
                    if path.is_symlink() or resolved in seen:
                        continue
                    seen.add(resolved)
                    if path.stat().st_size > max_file_bytes:
                        continue
                    data = path.read_bytes()
                except OSError:
                    continue
                if b"\x00" in data:
                    continue
                try:
                    text = data.decode("utf-8")
                except UnicodeDecodeError:
                    continue
                files += 1
                for number, line in enumerate(text.splitlines(), 1):
                    if needle in line.casefold():
                        hits.append(
                            ContentHit(
                                path=path,
                                line_number=number,
                                line=line.strip()[:240],
                            )
                        )
                        if len(hits) >= limit:
                            return hits
    return hits
