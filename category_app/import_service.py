"""Import external documents into the managed Category library.

The import layer is intentionally thin: it validates the source, applies a
template's conversion defaults, writes through the existing converter, and
registers the result as one library file.  Format-specific parsing stays in
the importer modules; templates only choose parameters.
"""

from __future__ import annotations

import hashlib
import os
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

from . import operations, service
from .pdf_to_multae import convert


class ImportServiceError(RuntimeError):
    """A user-facing import failure."""


@dataclass(frozen=True)
class ImportTemplate:
    key: str
    label: str
    description: str
    include_images: bool
    min_pixels: int
    min_area: int
    max_image_size: int
    max_images: int


@dataclass(frozen=True)
class ImportResult:
    output: Path
    file_id: int
    title: str
    pages: int
    images: int
    chars: int
    packets: int


PDF_TEMPLATES: tuple[ImportTemplate, ...] = (
    ImportTemplate(
        key="paper",
        label="论文 PDF（推荐）",
        description="提取图表与正文，适合论文、技术报告和带插图的文档。",
        include_images=True,
        min_pixels=120,
        min_area=40_000,
        max_image_size=1800,
        max_images=100,
    ),
    ImportTemplate(
        key="general",
        label="一般 PDF",
        description="默认只导入文字，适合以正文为主的普通文档。",
        include_images=False,
        min_pixels=120,
        min_area=40_000,
        max_image_size=1800,
        max_images=100,
    ),
)
PDF_TEMPLATES_BY_KEY = {template.key: template for template in PDF_TEMPLATES}
DEFAULT_PDF_TEMPLATE = "paper"


def is_pdf(path: str | Path) -> bool:
    """Return whether *path* looks like a PDF, without parsing it fully."""
    try:
        with Path(path).expanduser().open("rb") as handle:
            return handle.read(5) == b"%PDF-"
    except OSError:
        return False


def template_for(key: str) -> ImportTemplate:
    try:
        return PDF_TEMPLATES_BY_KEY[str(key)]
    except KeyError as exc:
        raise ImportServiceError(f"未知 PDF 模板：{key}") from exc


def default_output_name(pdf: str | Path) -> str:
    stem = Path(pdf).stem.strip() or "imported"
    return f"{stem}.multae"


def resolve_output(
    name: str, *, managed_root: str | Path | None = None
) -> Path:
    """Resolve a bare output filename under the managed file root."""
    root = Path(managed_root or service.MANAGED_ROOT).expanduser().resolve()
    text = str(name).strip()
    if not text:
        raise ImportServiceError("输出文件名不能为空")
    if Path(text).name != text:
        raise ImportServiceError("输出文件名不能包含路径分隔符")
    if Path(text).suffix.lower() != ".multae":
        raise ImportServiceError("输出文件名必须以 .multae 结尾")
    return root / text


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _clean_tags(tag_names: Iterable[str]) -> tuple[str, ...]:
    seen: list[str] = []
    for raw in tag_names:
        name = str(raw).strip()
        if name and name not in seen:
            seen.append(name)
    return tuple(seen)


def import_pdf(
    pdf: str | Path,
    *,
    template: str = DEFAULT_PDF_TEMPLATE,
    output_name: str | None = None,
    include_images: bool | None = None,
    tag_names: Iterable[str] = (),
    managed_root: str | Path | None = None,
    converter: Callable[..., dict] = convert,
    register: Callable[..., int] = operations.register_file,
) -> ImportResult:
    """Convert one PDF and register the resulting ``.multae`` file.

    The conversion is written to a hidden temporary file first, then moved into
    place.  If conversion or registration fails, neither a final file nor a
    temporary file is left behind.
    """
    source = Path(pdf).expanduser().resolve()
    if not source.is_file():
        raise ImportServiceError(f"PDF 不存在：{source}")
    if not is_pdf(source):
        raise ImportServiceError(f"不是 PDF 文件：{source}")

    chosen = template_for(template)
    root = Path(managed_root or service.MANAGED_ROOT).expanduser().resolve()
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ImportServiceError(f"无法创建受管目录：{exc}") from exc

    output = resolve_output(output_name or default_output_name(source), managed_root=root)
    if output.exists():
        raise ImportServiceError(f"输出文件已存在：{output.name}")

    temporary = root / f".{output.stem}.{uuid.uuid4().hex}.importing.multae"
    try:
        result = converter(
            source,
            temporary,
            include_images=chosen.include_images if include_images is None else bool(include_images),
            min_pixels=chosen.min_pixels,
            min_area=chosen.min_area,
            max_image_size=chosen.max_image_size,
            max_images=chosen.max_images,
        )
        if not temporary.is_file():
            raise ImportServiceError("转换器没有生成输出文件")
        os.replace(temporary, output)
        try:
            file_id = register(
                root_key=root,
                rel_path=output.relative_to(root).as_posix(),
                original_name=output.name,
                mime="application/x-multae",
                sha256=_sha256(output),
                tag_names=_clean_tags(tag_names),
            )
        except Exception:
            output.unlink(missing_ok=True)
            raise
    except ImportServiceError:
        temporary.unlink(missing_ok=True)
        raise
    except Exception as exc:
        temporary.unlink(missing_ok=True)
        if isinstance(exc, RuntimeError):
            raise ImportServiceError(str(exc)) from exc
        raise ImportServiceError(f"导入失败：{exc}") from exc

    return ImportResult(
        output=output,
        file_id=int(file_id),
        title=str(result.get("title") or output.stem),
        pages=int(result.get("pages") or 0),
        images=int(result.get("images") or 0),
        chars=int(result.get("chars") or 0),
        packets=int(result.get("packets") or 0),
    )
