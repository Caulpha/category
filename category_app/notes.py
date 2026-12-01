"""Create note documents that derive their outline from another multae file."""

from __future__ import annotations

from pathlib import Path
from . import db, multae, operations, service
from .multae_outline import parse_outline

NOTE_PREFIX = "Notes:"
NOTE_RELATION = "note"


class NoteError(Exception):
    """A note could not be created; the message is safe to show in the UI."""


def note_name(source: Path) -> str:
    return f"{NOTE_PREFIX}{source.name}"


def skeleton(text: str) -> str:
    """Return a heading-only Markdown outline for *text*.

    The note keeps the source's section structure but deliberately does not
    copy body paragraphs or media; those remain in the source document.
    """
    outline = parse_outline(text)
    lines: list[str] = []
    for node in outline.walk():
        lines.append(f"{'#' * max(1, min(6, node.level))} {node.title}")
        lines.append("")
    return "\n".join(lines).rstrip() + ("\n" if lines else "")


def _unique_name(conn, source: Path, root_key: str, parent_rel: Path) -> str:
    base = source.name
    stem = Path(base).stem
    suffix = Path(base).suffix
    candidate = f"{NOTE_PREFIX}{base}"
    counter = 2
    while True:
        path_taken = (Path(root_key) / parent_rel / candidate).exists()
        name_taken = db.one(
            conn,
            "select 1 from category.file where lower(original_name) = lower(%s) limit 1",
            (candidate,),
        )
        if not path_taken and name_taken is None:
            return candidate
        candidate = f"{NOTE_PREFIX}{stem} ({counter}){suffix}"
        counter += 1


def create_note(
    source_path: str | Path,
    *,
    file_id: int | None = None,
    copy_tags: bool = True,
    copy_edges: bool = True,
    tag_id: int | None = None,
) -> Path:
    """Write a skeleton note beside *source_path* and register it."""
    source = Path(source_path).expanduser().resolve()
    if not source.is_file():
        raise NoteError(f"原文件不存在：{source}")
    if source.suffix.lower() != ".multae":
        raise NoteError("只有 .multae 文件可以生成 note")

    try:
        reader = multae.MultaeReader(source)
        text = getattr(reader, "_v1_text", "")
    except Exception as exc:
        raise NoteError(f"无法读取原 multae 文件：{exc}") from exc

    with db.connect() as lookup:
        source_id = int(file_id) if file_id is not None else None
        if source_id is None:
            source_id = _file_id_for_path(lookup, source)
        page = service.file_page(lookup, source_id) if source_id is not None else None
        if page is None:
            raise NoteError("原文件尚未登记，无法生成 note")
        row = page["file"]
        root_key = str(row["root_key"])
        rel_path = Path(str(row["rel_path"]))
        parent_rel = rel_path.parent
        filename = _unique_name(lookup, source, root_key, parent_rel)
        target = Path(root_key) / parent_rel / filename

    if target.exists():
        raise NoteError(f"note 文件已存在：{target}")
    try:
        multae.write_v1_document(target, skeleton(text), [], allow_empty=True)
        operations.create_note_file(
            int(source_id),
            root_key=root_key,
            rel_path=(parent_rel / filename).as_posix(),
            original_name=filename,
            copy_tags=copy_tags,
            copy_edges=copy_edges,
            tag_id=tag_id,
            relation_name=NOTE_RELATION,
        )
        return target
    except Exception as exc:
        target.unlink(missing_ok=True)
        if isinstance(exc, NoteError):
            raise
        raise NoteError(f"生成 note 失败：{exc}") from exc


def _file_id_for_path(conn, path: Path) -> int | None:
    """Find a registered row by matching the file's on-disk path."""
    row = db.one(
        conn,
        """
        select file_id from category.file
        where root_key || '/' || rel_path = %s
        limit 1
        """,
        (str(path),),
    )
    return int(row["file_id"]) if row else None
