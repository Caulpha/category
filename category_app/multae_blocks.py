"""Block model for the built-in Multae ``tree`` mode.

Headings in the body remain the single source of truth.  This module derives a
tree of blocks without adding anything to the ``.multae`` container:

* every non-empty ATX heading starts a block;
* a block body runs to the next heading at *any* level;
* text before the first heading is kept as a document preamble;
* an untouched document serializes back to the exact original bytes.

The runtime tree uses Python objects with parent/children links.  A compact
left-child/right-sibling encoding can be added later at a persistence boundary
if it is ever actually needed; it is not a good editing model.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .multae_outline import (
    MAX_LEVEL,
    MAX_NODES,
    OutlineNode,
    _FENCE_RE,
    _HEADING_RE,
    _clean_title,
    _sanitize_title,
    parse_outline,
)

MAX_BLOCKS = MAX_NODES


@dataclass(eq=False)
class Block:
    """One Markdown heading and the text directly below it."""

    title: str
    body: str
    level: int
    parent: "Block | None" = field(default=None, repr=False)
    children: list["Block"] = field(default_factory=list)
    line: int = 0
    path: tuple[int, ...] = ()

    @property
    def has_children(self) -> bool:
        return bool(self.children)

    def walk(self):
        for child in self.children:
            yield child
            yield from child.walk()


@dataclass
class BlockTree:
    source: str
    preamble: str
    top: list[Block]
    blocks: list[Block]
    dirty: bool = False

    def walk(self):
        for block in self.top:
            yield block
            yield from block.walk()

    def find_by_path(self, path: tuple[int, ...]) -> Block | None:
        current: Block | None = None
        children = self.top
        for index in path:
            if index < 0 or index >= len(children):
                return None
            current = children[index]
            children = current.children
        return current

    def render(self) -> str:
        """Serialize this tree.

        An untouched tree returns the original source verbatim.  Edited trees
        are rebuilt from the in-memory blocks; only the edited heading/body is
        normalized.
        """

        if not self.dirty:
            return self.source
        parts = [self.preamble]
        if parts[0] and not parts[0].endswith("\n") and self.top:
            parts.append("\n")
        for block in self.top:
            _ensure_block_separator(parts)
            _render_block(block, parts)
        return "".join(parts)

    def mark_dirty(self) -> None:
        self.dirty = True

    def reindex(self) -> None:
        """Refresh paths and the flat preorder list after a tree mutation."""

        blocks: list[Block] = []

        def visit(items: list[Block], parent: Block | None, prefix: tuple[int, ...]) -> None:
            for index, block in enumerate(items):
                block.parent = parent
                block.path = prefix + (index,)
                blocks.append(block)
                visit(block.children, block, block.path)

        visit(self.top, None, ())
        self.blocks = blocks

    def siblings(self, block: Block) -> list[Block]:
        return block.parent.children if block.parent is not None else self.top

    def can_move(self, block: Block, delta: int) -> bool:
        siblings = self.siblings(block)
        try:
            index = siblings.index(block)
        except ValueError:
            return False
        target = index + delta
        return 0 <= target < len(siblings)

    def move(self, block: Block, delta: int) -> bool:
        siblings = self.siblings(block)
        try:
            index = siblings.index(block)
        except ValueError:
            return False
        target = index + delta
        if target < 0 or target >= len(siblings):
            return False
        siblings[index], siblings[target] = siblings[target], siblings[index]
        self.reindex()
        self.dirty = True
        return True

    def move_before(self, block: Block, target: Block) -> bool:
        """Move *block* directly before *target* within the same parent."""

        if block is target:
            return False
        siblings = self.siblings(block)
        if target not in siblings:
            return False
        try:
            siblings.remove(block)
        except ValueError:
            return False
        siblings.insert(siblings.index(target), block)
        self.reindex()
        self.dirty = True
        return True

    def remove(self, block: Block) -> bool:
        siblings = self.siblings(block)
        try:
            siblings.remove(block)
        except ValueError:
            return False
        self.reindex()
        self.dirty = True
        return True

    def add_child(self, parent: Block, title: str = "新块") -> Block:
        """Append a new child block below *parent*.

        The block is inserted as the last child, so an existing subtree keeps
        its order.  Callers are responsible for writing ``render()`` back to
        the document.
        """

        if parent.level >= MAX_LEVEL:
            raise ValueError("目录层级已达上限")
        if len(self.blocks) >= MAX_BLOCKS:
            raise ValueError(f"块数量超过上限（{MAX_BLOCKS}）")
        clean = _sanitize_title(title)
        if clean is not None:
            clean = _clean_title(clean)
        if not clean:
            raise ValueError("块标题不能为空")
        block = Block(
            title=clean,
            body="",
            level=parent.level + 1,
            parent=parent,
        )
        parent.children.append(block)
        self.reindex()
        self.dirty = True
        return block

    def add_top(self, title: str = "新块") -> Block:
        """Append a new top-level block after the existing top-level blocks."""

        if len(self.blocks) >= MAX_BLOCKS:
            raise ValueError(f"块数量超过上限（{MAX_BLOCKS}）")
        clean = _sanitize_title(title)
        if clean is not None:
            clean = _clean_title(clean)
        if not clean:
            raise ValueError("块标题不能为空")
        block = Block(title=clean, body="", level=1)
        self.top.append(block)
        self.reindex()
        self.dirty = True
        return block

    def set_body(self, block: Block, body: str) -> None:
        block.body = body
        self.dirty = True

    def set_title(self, block: Block, title: str) -> None:
        clean = _sanitize_title(title)
        if clean is not None:
            clean = _clean_title(clean)
        if not clean:
            raise ValueError("块标题不能为空")
        block.title = clean
        self.dirty = True

    def validate(self) -> list[str]:
        errors: list[str] = []
        if len(self.blocks) > MAX_BLOCKS:
            errors.append(f"块数量超过上限（{MAX_BLOCKS}）")
        for block in self.blocks:
            label = block.title or "（未命名）"
            if not block.title:
                errors.append(f"第 {block.line + 1} 行的块标题为空")
            if block.level < 1 or block.level > MAX_LEVEL:
                errors.append(f"块「{label}」的层级超出 1–{MAX_LEVEL}")
            for line_no, text in heading_conflicts(block.body):
                errors.append(
                    f"块「{label}」正文第 {line_no} 行会被解析为标题：{text.strip()}"
                )
        return errors


def _line_start(text: str, offset: int) -> int:
    return text.rfind("\n", 0, offset) + 1


def _line_end(text: str, offset: int) -> int:
    end = text.find("\n", offset)
    return len(text) if end < 0 else end


def _build_block(
    node: OutlineNode,
    text: str,
    body_starts: dict[int, int],
    body_ends: dict[int, int],
    parent: Block | None,
    path: tuple[int, ...],
) -> Block:
    block = Block(
        title=node.title,
        body=text[body_starts[id(node)] : body_ends[id(node)]],
        level=node.level,
        parent=parent,
        line=node.line,
        path=path,
    )
    for index, child_node in enumerate(node.children):
        block.children.append(
            _build_block(
                child_node,
                text,
                body_starts,
                body_ends,
                block,
                path + (index,),
            )
        )
    return block


def parse_blocks(text: str) -> BlockTree:
    """Parse *text* into a block tree without changing the source."""

    outline = parse_outline(text)
    nodes = outline.nodes
    if not nodes:
        return BlockTree(source=text, preamble=text, top=[], blocks=[])

    starts: list[int] = []
    body_starts: dict[int, int] = {}
    body_ends: dict[int, int] = {}
    for node in nodes:
        start = _line_start(text, node.offset)
        starts.append(start)
        line_end = _line_end(text, node.offset)
        body_starts[id(node)] = line_end + 1 if line_end < len(text) else len(text)
    for index, node in enumerate(nodes):
        end = starts[index + 1] if index + 1 < len(starts) else len(text)
        body_ends[id(node)] = max(body_starts[id(node)], end)

    preamble = text[: starts[0]] if starts else text
    top: list[Block] = []
    blocks: list[Block] = []
    for index, node in enumerate(outline.root.children):
        block = _build_block(node, text, body_starts, body_ends, None, (index,))
        top.append(block)
        blocks.append(block)
        blocks.extend(block.walk())
    return BlockTree(source=text, preamble=preamble, top=top, blocks=blocks)


def _ensure_block_separator(parts: list[str]) -> None:
    """Keep the next heading on a fresh line after a body without a newline."""

    if parts and parts[-1] and not parts[-1].endswith("\n"):
        parts.append("\n")


def _render_block(block: Block, parts: list[str]) -> None:
    level = max(1, min(MAX_LEVEL, int(block.level)))
    parts.append("#" * level + " " + block.title + "\n")
    parts.append(block.body)
    for child in block.children:
        _ensure_block_separator(parts)
        _render_block(child, parts)


def block_source(block: Block) -> str:
    """Return the Markdown for one block, without its children."""

    level = max(1, min(MAX_LEVEL, int(block.level)))
    return "#" * level + " " + block.title + "\n" + block.body


def parse_block_source(
    text: str, *, level: int | None = None
) -> tuple[Block | None, list[str]]:
    """Parse text for the single-block editor.

    A block edit must describe exactly one Markdown heading and its body.
    The level is checked separately when passed so an edit cannot silently
    re-parent an existing block.
    """

    document = parse_blocks(text)
    errors: list[str] = []
    block: Block | None = None
    source_level: int | None = None
    if document.preamble.strip():
        errors.append("块内容只能包含一个 Markdown 标题块")
    if not document.blocks:
        errors.append("块内容必须以 Markdown 标题行开头")
    elif len(document.blocks) != 1:
        errors.append("块内容只能包含一个 Markdown 标题块")
    else:
        block = document.blocks[0]
        # ``parse_blocks`` normalizes a standalone heading to effective level 1
        # because it has no parent.  Preserve the literal marker count for the
        # single-block editor's level validation.
        lines = text.splitlines()
        if 0 <= block.line < len(lines):
            match = _HEADING_RE.match(lines[block.line])
            if match is not None:
                source_level = len(match.group(2))
                block.level = source_level
        if source_level is None:
            source_level = block.level
        if level is not None and source_level != level:
            errors.append(f"不能修改块标题层级（应保持 {level} 级）")
    if errors:
        return None, errors
    return block, []


def heading_conflicts(body: str) -> list[tuple[int, str]]:
    """Return lines in *body* that would parse as a heading.

    Fenced code blocks and HTML comments are ignored, matching the outline
    parser.  Line numbers are one-based within *body*.
    """

    conflicts: list[tuple[int, str]] = []
    fence: tuple[str, int] | None = None
    in_comment = False
    for line_no, raw_line in enumerate(body.splitlines(), start=1):
        line = raw_line.rstrip("\r")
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
        if _HEADING_RE.match(line) is not None:
            conflicts.append((line_no, raw_line))
    return conflicts


def escape_heading_lines(body: str) -> tuple[str, int]:
    """Escape heading-looking lines in *body* with a standard backslash.

    Returns ``(new_body, escaped_count)``.  This is an explicit user action;
    normal validation never rewrites a block on its own.
    """

    lines = body.splitlines(keepends=True)
    conflicts = {line_no for line_no, _ in heading_conflicts(body)}
    if not conflicts:
        return body, 0
    output: list[str] = []
    escaped = 0
    for index, raw_line in enumerate(lines, start=1):
        if index not in conflicts:
            output.append(raw_line)
            continue
        newline = ""
        line = raw_line
        if line.endswith("\r\n"):
            line, newline = line[:-2], "\r\n"
        elif line.endswith("\n"):
            line, newline = line[:-1], "\n"
        match = _HEADING_RE.match(line)
        if match is None:
            output.append(raw_line)
            continue
        output.append(line[: match.start(2)] + "\\" + line[match.start(2) :] + newline)
        escaped += 1
    return "".join(output), escaped
