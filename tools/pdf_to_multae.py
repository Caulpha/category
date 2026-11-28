#!/usr/bin/env python3
"""Convert a PDF into category's ``.multae`` format.

The converter is deliberately a thin, inspectable pipeline:

* text: ``pdftotext -raw`` (reading order, UTF-8), lightly reflowed into
  Markdown paragraphs and detected section headings;
* images: ``pdfimages`` extracts embedded raster images, which are normalized
  to PNG with Pillow and stored as MEDIA packets;
* output: one TEXT packet plus one MEDIA packet per kept image, written with
  the same ``multae.write_v1_document`` used by the editor.

Examples::

    # convert next to the PDF
    python tools/pdf_to_multae.py paper.pdf

    # write into category's managed file root and register it in the DB
    python tools/pdf_to_multae.py paper.pdf --register

    # choose an explicit destination
    python tools/pdf_to_multae.py paper.pdf -o out/paper.multae

PDF text extraction is not OCR: scanned PDFs without a text layer will produce
an empty or tiny text body.  Such PDFs should be OCR'd first.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PIL import Image, ImageOps  # noqa: E402

from category_app.multae import (  # noqa: E402
    MediaItem,
    MultaeError,
    MultaeReader,
    token_for_index,
    write_v1_document,
)

_ARXIV_RE = re.compile(r"^\s*arXiv:\s*\d{4}\.\d{4,5}v\d+\b.*$", re.IGNORECASE)
_PAGE_NUMBER_RE = re.compile(r"^\s*\d{1,3}\s*$")
_NUMBERED_HEADING_RE = re.compile(
    r"^(?P<num>\d+(?:\.\d+)*)\.?\s+(?P<title>[A-Z][^.!?]{1,78})$"
)
_APPENDIX_RE = re.compile(r"^Appendix\s+[A-Z]\b")
_SPECIAL_HEADINGS = {
    "abstract",
    "introduction",
    "related work",
    "background",
    "method",
    "methods",
    "experiments",
    "results",
    "discussion",
    "conclusion",
    "conclusions",
    "references",
    "acknowledgments",
    "acknowledgements",
}


@dataclass(frozen=True)
class PdfImage:
    page: int
    number: int
    width: int
    height: int


@dataclass
class ConvertedImage:
    page: int
    number: int
    path: Path
    width: int
    height: int
    mime: str


def _run(command: list[str]) -> str:
    try:
        completed = subprocess.run(
            command,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError as exc:
        raise RuntimeError(
            f"找不到程序 {command[0]}；请安装 poppler-utils（pdftotext/pdfimages）"
        ) from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "").strip()
        raise RuntimeError(
            f"{command[0]} 失败（退出码 {exc.returncode}）"
            + (f"：{detail}" if detail else "")
        ) from exc
    return completed.stdout


def _normalize_text(value: str) -> str:
    return " ".join(value.replace("\u00ad", "").replace("\u0000", "").split())


def _repeated_lines(pages: Iterable[str]) -> set[str]:
    """Find likely running headers/footers repeated across pages.

    A line that occurs on several pages, is short, and has no sentence-ending
    punctuation is almost always page furniture rather than prose.
    """
    seen: dict[str, set[int]] = {}
    for page_number, raw in enumerate(pages, start=1):
        for source_line in raw.replace("\r\n", "\n").replace("\r", "\n").splitlines():
            line = _normalize_text(source_line)
            if not line or len(line) > 140 or line.endswith((".", "?", "!")):
                continue
            seen.setdefault(line.casefold(), set()).add(page_number)
    return {line for line, numbers in seen.items() if len(numbers) >= 2}


def _is_running_header(line: str, title: str, page: int) -> bool:
    if page <= 1 or not title:
        return False
    normalized = _normalize_text(line).casefold().strip(" .:")
    target = _normalize_text(title).casefold().strip(" .:")
    if not normalized or not target:
        return False
    if normalized == target:
        return True
    if len(normalized) >= 20 and (
        normalized.startswith(target[:40]) or target.startswith(normalized[:40])
    ):
        return True
    # Publishers frequently shorten a title in the running head.
    title_words = set(re.findall(r"[a-z][a-z'-]{2,}", target))
    line_words = set(re.findall(r"[a-z][a-z'-]{2,}", normalized))
    return len(title_words & line_words) >= max(4, len(title_words) // 2)


def _is_author_line(line: str, author: str) -> bool:
    if not author or len(line) > 220:
        return False
    surnames = []
    for part in re.split(r"[;,]", author):
        words = re.findall(r"[A-Za-z][A-Za-z'-]+", part)
        if words:
            surnames.append(words[-1].casefold())
    matches = sum(s in line.casefold() for s in surnames)
    if matches >= 2:
        return True
    # PDFs often put each author on its own line with an affiliation marker.
    words = re.findall(r"[A-Za-z][A-Za-z'-]+", line)
    return matches >= 1 and len(line) <= 80 and len(words) <= 5 and bool(re.search(r"\d", line))


def _strip_title_lines(lines: list[str], title: str) -> list[str]:
    """Drop the title block that pdftotext repeats above page 1's abstract."""
    if not title:
        return lines
    target = _normalize_text(title).casefold().rstrip(" .:")
    out: list[str] = []
    for index, line in enumerate(lines):
        normalized = _normalize_text(line).casefold().strip(" .:")
        if (
            index < 8
            and len(normalized) >= 12
            and (target.startswith(normalized) or normalized in target)
        ):
            continue
        out.append(line)
    return out


_TITLE_SMALL_WORDS = {
    "a", "an", "and", "as", "at", "by", "for", "from", "in", "into",
    "of", "on", "or", "the", "to", "via", "vs", "with",
}


def _looks_like_section_title(title: str) -> bool:
    if not title or not title[0].isupper():
        return False
    if any(character in title for character in "=<>[]{}±∆≈≤≥′+×/"):
        return False
    if any(character in title for character in ",;"):
        return False
    words = re.findall(r"[A-Za-z][A-Za-z'-]*", title)
    if not words or len(words) > 8:
        return False
    lowercase = sum(
        word[0].islower() and word.casefold() not in _TITLE_SMALL_WORDS
        for word in words
    )
    return lowercase <= 2


def _heading(line: str) -> tuple[int, str] | None:
    """Return (markdown level, text) for a section heading, else None.

    The document title is level 1, so numbered sections become level 2 and
    ``1.1`` becomes level 3.  We intentionally keep this conservative: a
    false heading is more annoying than a missed one.
    """
    text = _normalize_text(line)
    if not text:
        return None
    if text.casefold() in _SPECIAL_HEADINGS:
        return 2, text
    match = _NUMBERED_HEADING_RE.fullmatch(text)
    if match:
        number = match.group("num")
        title = match.group("title").strip()
        if int(number.split(".")[0]) > 99 or not _looks_like_section_title(title):
            return None
        level = 2 + number.count(".")
        return min(level, 4), f"{number} {title}"
    if _APPENDIX_RE.match(text) and len(text) <= 90:
        return 2, text
    return None


_FRONT_MATTER_RE = re.compile(
    r"boston university|university|departments? of|"
    r"electrical\s*&\s*computer engineering|correspondence to|@|"
    r"proceedings of|pmlr|copyright|by the author\(s\)|"
    r"code for reproducing|github\.com|arxiv:|\[cs\.|"
    r"international conference on machine learning",
    re.IGNORECASE,
)


def _page_lines(
    raw: str,
    page: int,
    title: str,
    *,
    author: str = "",
    repeated: frozenset[str] = frozenset(),
    keep_arxiv: bool = False,
) -> list[str]:
    lines = []
    for source_line in raw.replace("\r\n", "\n").replace("\r", "\n").splitlines():
        line = _normalize_text(source_line)
        if not line:
            continue
        if not keep_arxiv and _ARXIV_RE.match(line):
            continue
        if _PAGE_NUMBER_RE.fullmatch(line):
            continue
        if line.casefold() in repeated:
            continue
        if _is_running_header(line, title, page):
            continue
        if _is_author_line(line, author):
            continue
        lines.append(line)
    return _strip_title_lines(lines, title)


def _is_front_start(line: str) -> bool:
    return bool(_FRONT_MATTER_RE.search(line))


def _looks_front_continuation(previous: str, line: str) -> bool:
    if not line or len(line) > 160:
        return False
    if _is_front_start(line):
        return True
    if line[0].islower():
        return False
    if _heading(line) is not None:
        return False
    if re.match(r"^(Figure|Table|Theorem|Lemma|Proof|Algorithm|Definition)\b", line):
        return False
    # Once a front-matter sentence ends, a new capitalized line is body prose.
    if previous.endswith((".", "?", "!", ":")):
        return False
    return bool(re.match(r"^[A-Z0-9(\[]", line)) and len(line.split()) <= 16


def _extract_front_matter(lines: list[str]) -> tuple[list[str], list[str]]:
    """Pull affiliations, footnotes, and publisher metadata out of page 1."""
    blocks: list[str] = []
    marked: set[int] = set()
    index = 0
    while index < len(lines):
        if not _is_front_start(lines[index]):
            index += 1
            continue
        end = index
        while end + 1 < len(lines) and _looks_front_continuation(
            lines[end], lines[end + 1]
        ):
            end += 1
        blocks.append(" ".join(lines[index : end + 1]))
        marked.update(range(index, end + 1))
        index = end + 1
    body = [line for position, line in enumerate(lines) if position not in marked]
    return blocks, body


def _reflow(lines: list[str]) -> list[str]:
    # PDF converters often end a line with a hyphen split inside a word.
    merged: list[str] = []
    for line in lines:
        if (
            merged
            and merged[-1].endswith("-")
            and len(merged[-1]) > 2
            and line
            and line[0].islower()
        ):
            merged[-1] = merged[-1][:-1] + line
        else:
            merged.append(line)

    output: list[str] = []
    paragraph: list[str] = []
    in_references = False

    def flush() -> None:
        nonlocal paragraph
        if paragraph:
            output.append(" ".join(paragraph))
            output.append("")
            paragraph = []

    for line in merged:
        heading = None if in_references and _NUMBERED_HEADING_RE.fullmatch(line) else _heading(line)
        if heading is not None:
            flush()
            level, heading_text = heading
            output.extend(["#" * level + " " + heading_text, ""])
            if heading_text.casefold() == "references":
                in_references = True
            continue
        if (
            paragraph
            and len(paragraph[-1]) >= 40
            and paragraph[-1].endswith((".", "?", "!", ":"))
            and line[:1].isupper()
        ):
            flush()
        paragraph.append(line)
    flush()
    while output and output[-1] == "":
        output.pop()
    return output


def _clean_page(
    raw: str,
    page: int,
    title: str,
    *,
    author: str = "",
    repeated: frozenset[str] = frozenset(),
) -> list[str]:
    """Clean one page and return Markdown lines (already paragraph-reflowed)."""
    return _reflow(
        _page_lines(raw, page, title, author=author, repeated=repeated)
    )


def _extract_text(pdf: Path, pdftotext: str) -> list[str]:
    raw = _run([pdftotext, "-raw", "-enc", "UTF-8", str(pdf), "-"])
    pages = raw.split("\f")
    if pages and not pages[-1].strip():
        pages.pop()
    if not pages:
        raise RuntimeError("pdftotext 没有返回任何页面")
    return pages


def _image_records(pdf: Path, pdfimages: str) -> list[PdfImage]:
    listing = _run([pdfimages, "-list", str(pdf)])
    records: list[PdfImage] = []
    for line in listing.splitlines():
        if not line or line.startswith(("page", "---")):
            continue
        parts = line.split()
        if len(parts) < 6:
            continue
        try:
            page = int(parts[0])
            number = int(parts[1])
            kind = parts[2]
            width = int(parts[3])
            height = int(parts[4])
        except ValueError:
            continue
        if kind != "image":
            continue
        records.append(PdfImage(page=page, number=number, width=width, height=height))
    return records


def _normalize_image(source: Path, destination: Path, max_size: int) -> tuple[int, int]:
    with Image.open(source) as opened:
        image = ImageOps.exif_transpose(opened)
        if max(image.size) > max_size:
            image.thumbnail((max_size, max_size), Image.Resampling.LANCZOS)
        if image.mode in ("RGBA", "LA") or (
            image.mode == "P" and "transparency" in image.info
        ):
            image = image.convert("RGBA")
        else:
            image = image.convert("RGB")
        image.save(destination, "PNG", optimize=True)
        return image.size


def _extract_images(
    pdf: Path,
    pdfimages: str,
    workdir: Path,
    *,
    min_pixels: int,
    min_area: int,
    max_size: int,
    max_images: int,
) -> list[ConvertedImage]:
    records = _image_records(pdf, pdfimages)
    if not records:
        return []
    prefix = workdir / "image"
    _run([pdfimages, "-png", str(pdf), str(prefix)])
    extracted: dict[int, Path] = {}
    for path in workdir.glob("image-*.png"):
        try:
            number = int(path.stem.rsplit("-", 1)[1])
        except (IndexError, ValueError):
            continue
        extracted[number] = path

    kept: list[ConvertedImage] = []
    seen: set[str] = set()
    for record in records:
        if record.width < min_pixels or record.height < min_pixels:
            continue
        if record.width * record.height < min_area:
            continue
        source = extracted.get(record.number)
        if source is None:
            continue
        destination = workdir / f"normalized-{record.number:04d}.png"
        try:
            width, height = _normalize_image(source, destination, max_size)
        except Exception as exc:
            print(f"skip image {record.number}: {exc}", file=sys.stderr)
            continue
        digest = hashlib.sha256(destination.read_bytes()).hexdigest()
        if digest in seen:
            continue
        seen.add(digest)
        kept.append(
            ConvertedImage(
                page=record.page,
                number=record.number,
                path=destination,
                width=width,
                height=height,
                mime="image/png",
            )
        )
        if len(kept) >= max_images:
            break
    return kept


def _metadata(pdf: Path) -> tuple[str, str]:
    """Read title/author via pypdf when available, with a filename fallback."""
    title = pdf.stem
    author = ""
    try:
        from pypdf import PdfReader  # type: ignore

        reader = PdfReader(str(pdf))
        info = reader.metadata or {}
        raw_title = info.get("/Title")
        raw_author = info.get("/Author")
        if isinstance(raw_title, str) and raw_title.strip():
            title = _normalize_text(raw_title)
        if isinstance(raw_author, str) and raw_author.strip():
            author = _normalize_text(raw_author)
    except Exception:
        pass
    return title, author


def _markdown_escape_heading(value: str) -> str:
    return _normalize_text(value).lstrip("#").strip()


def build_document(
    pdf: Path,
    *,
    title: str,
    author: str,
    pages: list[str],
    images: list[ConvertedImage],
) -> tuple[str, list[MediaItem]]:
    images_by_page: dict[int, list[ConvertedImage]] = {}
    for image in images:
        images_by_page.setdefault(image.page, []).append(image)

    lines: list[str] = []
    title_text = _markdown_escape_heading(title) or pdf.stem
    lines.extend([f"# {title_text}", ""])
    if author:
        lines.extend([f"*作者：{author}*", ""])
    lines.extend([f"*来源：{pdf.name}*", ""])

    repeated = frozenset(_repeated_lines(pages))
    front_matter: list[str] = []
    media: list[MediaItem] = []
    for page_number, raw in enumerate(pages, start=1):
        page_lines = _page_lines(
            raw,
            page_number,
            title_text,
            author=author,
            repeated=repeated,
            keep_arxiv=page_number == 1,
        )
        if page_number == 1:
            page_front, page_lines = _extract_front_matter(page_lines)
            front_matter.extend(page_front)
        body = _reflow(page_lines)
        lines.extend(body)
        page_images = images_by_page.get(page_number, [])
        if page_images:
            lines.append("")
            for image in page_images:
                token = token_for_index(len(media))
                label = f"图 {len(media) + 1}"
                lines.extend([f"**{label}**", "", token, ""])
                media.append(
                    MediaItem(
                        source=image.path,
                        mime=image.mime,
                        title=label,
                        role="diagram",
                        meta=f"w={min(image.width, 640)}|align=center",
                    )
                )
        lines.append("")

    if front_matter:
        front_lines = ["*出版与脚注信息：*", ""]
        for block in front_matter:
            front_lines.extend([f"- {block}", ""])
        # The title/author/source block stays first, but all PDF furniture goes
        # before the body instead of being stranded in the middle of a column.
        insert_at = 0
        for position, line in enumerate(lines):
            if line.startswith("*来源："):
                insert_at = position + 1
                break
        while insert_at < len(lines) and lines[insert_at] == "":
            insert_at += 1
        lines[insert_at:insert_at] = front_lines

    # Collapse excessive blank lines while preserving paragraph breaks.
    text = re.sub(r"\n{4,}", "\n\n\n", "\n".join(lines)).strip() + "\n"
    return text, media


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _register(output: Path) -> int:
    from category_app import actions, db, service

    root = service.MANAGED_ROOT.resolve()
    try:
        relative = output.resolve().relative_to(root)
    except ValueError as exc:
        raise RuntimeError(
            f"--register 要求输出位于 category 受管根内：{root}"
        ) from exc
    with db.connect() as conn:
        with conn.transaction():
            file_id = actions.create_file_record(
                conn,
                root_key=root,
                rel_path=relative.as_posix(),
                original_name=output.name,
                mime=None,
                sha256=_file_sha256(output),
            )
    return file_id


def convert(
    pdf: Path,
    output: Path,
    *,
    title: str | None = None,
    author: str | None = None,
    include_images: bool = True,
    min_pixels: int = 120,
    min_area: int = 40_000,
    max_image_size: int = 1800,
    max_images: int = 100,
    pdftotext: str = "pdftotext",
    pdfimages: str = "pdfimages",
) -> dict[str, Any]:
    if not pdf.is_file():
        raise RuntimeError(f"PDF 不存在：{pdf}")
    detected_title, detected_author = _metadata(pdf)
    title_text = _normalize_text(title or detected_title) or pdf.stem
    author_text = _normalize_text(author or detected_author)

    pages = _extract_text(pdf, pdftotext)
    images: list[ConvertedImage] = []
    with tempfile.TemporaryDirectory(prefix="category-pdf-") as temporary:
        if include_images:
            images = _extract_images(
                pdf,
                pdfimages,
                Path(temporary),
                min_pixels=min_pixels,
                min_area=min_area,
                max_size=max_image_size,
                max_images=max_images,
            )
        text, media = build_document(
            pdf, title=title_text, author=author_text, pages=pages, images=images
        )
        if not text.strip():
            raise RuntimeError("没有提取到文字；扫描版 PDF 请先 OCR")
        output.parent.mkdir(parents=True, exist_ok=True)
        write_v1_document(output, text, media)

    with MultaeReader(output) as reader:
        reader.verify()
        packet_count = len(reader)
    return {
        "output": output,
        "title": title_text,
        "author": author_text,
        "pages": len(pages),
        "images": len(media),
        "chars": len(text),
        "packets": packet_count,
    }


def _default_output(pdf: Path, register: bool) -> Path:
    if not register:
        return pdf.with_suffix(".multae")
    from category_app import service

    return service.MANAGED_ROOT / f"{pdf.stem}.multae"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="把 PDF 转成 category 的 .multae（文字 + 内嵌图片媒体）"
    )
    parser.add_argument("pdf", type=Path, help="输入 PDF")
    parser.add_argument("-o", "--output", type=Path, help="输出 .multae 路径")
    parser.add_argument(
        "--register",
        action="store_true",
        help="写入 category 受管 file/ 根并登记到数据库（默认输出到 PDF 旁）",
    )
    parser.add_argument("--title", help="覆盖标题（默认 PDF metadata）")
    parser.add_argument("--author", help="覆盖作者（默认 PDF metadata）")
    parser.add_argument("--no-images", action="store_true", help="只提取文字")
    parser.add_argument(
        "--min-pixels", type=int, default=120, help="图片最小边长，默认 120"
    )
    parser.add_argument(
        "--min-area", type=int, default=40_000, help="图片最小像素面积，默认 40000"
    )
    parser.add_argument(
        "--max-image-size", type=int, default=1800, help="图片最长边上限，默认 1800"
    )
    parser.add_argument(
        "--max-images", type=int, default=100, help="最多保留图片数，默认 100"
    )
    parser.add_argument("--force", action="store_true", help="覆盖已存在的输出文件")
    args = parser.parse_args(argv)

    pdf = args.pdf.expanduser().resolve()
    output = (args.output or _default_output(pdf, args.register)).expanduser().resolve()
    if output.exists() and not args.force:
        print(f"error: 输出已存在：{output}（使用 --force 覆盖）", file=sys.stderr)
        return 2
    try:
        result = convert(
            pdf,
            output,
            title=args.title,
            author=args.author,
            include_images=not args.no_images,
            min_pixels=args.min_pixels,
            min_area=args.min_area,
            max_image_size=args.max_image_size,
            max_images=args.max_images,
        )
        file_id = None
        if args.register:
            file_id = _register(output)
    except (RuntimeError, OSError, ValueError, MultaeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(f"output: {result['output']}")
    print(
        f"pages={result['pages']} images={result['images']} "
        f"chars={result['chars']} packets={result['packets']}"
    )
    if file_id is not None:
        print(f"registered: file_id={file_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
