"""Derive a document outline from Markdown-like headings.

The outline is deliberately not stored in the ``.multae`` file.  Headings in
the body remain the single source of truth; this module only turns them into
an in-memory tree and provides small, undo-friendly text edits for creating or
renaming headings from the outline sidebar.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

MAX_LEVEL = 6
MAX_TITLE = 200
MAX_NODES = 2000

_HEADING_RE = re.compile(r"^( {0,3})(#{1,6})([ \t]+)(.*?)[ \t]*$")
_FENCE_RE = re.compile(r"^( {0,3})(`{3,}|~{3,})(.*)$")
_CLOSING_HASHES_RE = re.compile(r"[ \t]+#+[ \t]*$")
_DEFAULT_TITLE = "新节点"


@dataclass
class OutlineNode:
    """One heading in the document, or the synthetic document root."""

    title: str
    level: int
    offset: int
    title_offset: int
    line: int
    end_offset: int = 0
    children: list["OutlineNode"] = field(default_factory=list)
    synthetic: bool = False
    index: int = -1
    path: tuple[int, ...] = ()

    @property
    def has_children(self) -> bool:
        return bool(self.children)


@dataclass
class Outline:
    root: OutlineNode
    nodes: list[OutlineNode]
    skipped: int = 0
    truncated: bool = False
    truncated_titles: int = 0

    def walk(self):
        """Yield nodes depth-first, excluding the synthetic root."""

        yield from _walk(self.root)

    def find_by_path(self, path: tuple[int, ...]) -> OutlineNode | None:
        node = self.root
        for part in path:
            if part < 0 or part >= len(node.children):
                return None
            node = node.children[part]
        return node

    def node_at_offset(self, offset: int) -> OutlineNode | None:
        """Return the deepest heading whose title starts at/before *offset*."""

        found = self.root
        for node in self.walk():
            if node.offset > offset:
                break
            found = node
        return found if found is not self.root else None


def _walk(node: OutlineNode):
    for child in node.children:
        yield child
        yield from _walk(child)


def _clean_title(raw: str) -> str:
    title = raw.strip()
    title = _CLOSING_HASHES_RE.sub("", title).strip()
    return title


def _sanitize_title(title: str) -> str | None:
    title = " ".join(str(title).splitlines()).strip()
    title = "".join(ch for ch in title if ch == "\t" or ord(ch) >= 32)
    if not title:
        return None
    return title[:MAX_TITLE]


def parse_outline(
    text: str,
    *,
    max_nodes: int = MAX_NODES,
    max_title: int = MAX_TITLE,
) -> Outline:
    """Parse headings and build a deterministic tree.

    A heading is a line with one to six leading ``#`` characters followed by
    whitespace and a non-empty title.  Lines in fenced code blocks and HTML
    comments are ignored.  If a heading jumps more than one level below its
    parent, it is attached at ``parent.level + 1`` rather than inventing
    placeholder nodes.
    """

    root = OutlineNode(
        title="",
        level=0,
        offset=0,
        title_offset=0,
        line=-1,
        synthetic=True,
    )
    stack: list[OutlineNode] = [root]
    nodes: list[OutlineNode] = []
    skipped = 0
    truncated = False
    truncated_titles = 0
    fence: tuple[str, int] | None = None
    in_comment = False
    offset = 0

    for line_no, raw_line in enumerate(text.splitlines(keepends=True)):
        line = raw_line.rstrip("\r\n")
        line_offset = offset
        offset += len(raw_line)

        fence_match = _FENCE_RE.match(line)
        if fence is not None:
            if (
                fence_match is not None
                and fence_match.group(2)[0] == fence[0]
                and len(fence_match.group(2)) >= fence[1]
            ):
                fence = None
            continue
        if fence_match is not None:
            marker = fence_match.group(2)
            fence = (marker[0], len(marker))
            continue

        if in_comment:
            if "-->" in line:
                in_comment = False
            continue
        comment_at = line.find("<!--")
        if comment_at >= 0:
            if "-->" not in line[comment_at + 4 :]:
                in_comment = True
            continue

        match = _HEADING_RE.match(line)
        if match is None:
            continue
        if len(nodes) >= max_nodes:
            truncated = True
            break

        title = _clean_title(match.group(4))
        if not title:
            skipped += 1
            continue
        if len(title) > max_title:
            title = title[:max_title]
            truncated_titles += 1

        level = len(match.group(2))
        while len(stack) > 1 and stack[-1].level >= level:
            stack.pop()
        parent = stack[-1]
        effective = min(level, parent.level + 1, MAX_LEVEL)
        node = OutlineNode(
            title=title,
            level=effective,
            offset=line_offset + match.start(2),
            title_offset=line_offset + match.start(4),
            line=line_no,
            index=len(nodes),
            path=parent.path + (len(parent.children),),
        )
        parent.children.append(node)
        stack.append(node)
        nodes.append(node)

    _set_end_offsets(nodes, len(text))
    return Outline(
        root=root,
        nodes=nodes,
        skipped=skipped,
        truncated=truncated,
        truncated_titles=truncated_titles,
    )


def _set_end_offsets(nodes: list[OutlineNode], document_length: int) -> None:
    stack: list[OutlineNode] = []
    for node in nodes:
        while stack and stack[-1].level >= node.level:
            stack.pop().end_offset = node.offset
        stack.append(node)
    for node in stack:
        node.end_offset = document_length


def heading_line(level: int, title: str) -> str:
    level = max(1, min(MAX_LEVEL, int(level)))
    return "#" * level + " " + title


def insertion_for(
    text: str,
    node: OutlineNode | None,
    mode: str,
    title: str = _DEFAULT_TITLE,
) -> tuple[int, str, int, str]:
    """Return ``(position, block, title_start, clean_title)`` for an insert.

    ``block`` includes the heading line and the blank-line padding needed at
    ``position``.  ``title_start`` is relative to the start of ``block``, so
    callers can select the placeholder title in a text buffer.
    """

    clean = _sanitize_title(title)
    if clean is None:
        raise ValueError("标题不能为空")
    if mode not in ("child", "sibling", "top"):
        raise ValueError("未知的目录操作")
    if node is None or node.synthetic:
        mode = "top"
        node = None

    if node is None:
        level = 1
        position = len(text)
    elif mode == "child":
        level = node.level + 1
        if level > MAX_LEVEL:
            raise ValueError("目录层级已达上限")
        position = node.end_offset
    elif mode == "sibling":
        level = node.level
        position = node.end_offset
    else:
        level = 1
        position = len(text)

    prefix = text[:position]
    suffix = text[position:]
    leading = ""
    if prefix and not prefix.endswith("\n"):
        leading = "\n"
    if prefix and not (prefix + leading).endswith("\n\n"):
        leading += "\n"
    block = leading + heading_line(level, clean) + "\n"
    if suffix and not suffix.startswith("\n"):
        block += "\n"
    return position, block, len(leading) + level + 1, clean


def insert_heading(
    text: str,
    node: OutlineNode | None,
    mode: str,
    title: str = _DEFAULT_TITLE,
) -> tuple[str, int, int]:
    """Insert a heading near *node* and return ``(text, start, end)``.

    ``mode`` is ``child``, ``sibling`` or ``top``.  Child and sibling headings
    are appended at the end of the selected node's subtree.  The returned
    offsets select the title so the caller can focus the editor and let the
    user type over it.
    """

    position, block, title_start, clean = insertion_for(text, node, mode, title)
    start = position + title_start
    return text[:position] + block + text[position:], start, start + len(clean)


def replace_heading_title(
    text: str,
    node: OutlineNode,
    title: str,
) -> tuple[str, int, int]:
    clean = _sanitize_title(title)
    if clean is None:
        raise ValueError("标题不能为空")
    start = node.title_offset
    end = start + len(node.title)
    if text[start:end] != node.title:
        raise ValueError("标题位置已失效，请重新载入目录")
    return text[:start] + clean + text[end:], start, start + len(clean)
