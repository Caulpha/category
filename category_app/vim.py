"""一个刻意做小的 Vim 层：只覆盖项目约定的第一版按键。"""

from __future__ import annotations

import re
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("GtkSource", "5")
from gi.repository import Gtk  # noqa: E402

NORMAL = "NORMAL"
INSERT = "INSERT"
VISUAL = "VISUAL"
VLINE = "VLINE"
COMMAND = "COMMAND"


class VimEngine:
    """直接操作 Gtk.TextView 的 Gtk.TextBuffer。

    这不是完整 Vim：命名寄存器、宏、marks、文本对象等都不实现。
    """

    def __init__(
        self,
        view: Gtk.TextView,
        *,
        on_status: Callable[[], None] | None = None,
        on_save: Callable[[], None] | None = None,
        on_quit: Callable[[], None] | None = None,
    ) -> None:
        self.view = view
        self.buffer = view.get_buffer()
        self.on_status = on_status
        self.on_save = on_save
        self.on_quit = on_quit
        self.mode = NORMAL
        self.count = ""
        self.pending_op: str | None = None
        self.pending_g = False
        self.command_prefix = ""
        self.command_text = ""
        self.message = ""
        self.register = ""
        self.register_linewise = False
        self.visual_anchor: tuple[int, int] | None = None
        self.visual_cursor: tuple[int, int] | None = None
        self.last_search: str | None = None
        self.last_search_forward = True

    # -- 光标与文本 -------------------------------------------------
    def _text(self) -> str:
        start = self.buffer.get_start_iter()
        end = self.buffer.get_end_iter()
        return self.buffer.get_text(start, end, True)

    def _line_count(self) -> int:
        return max(1, self.buffer.get_line_count())

    def _line_iter(self, line: int) -> Gtk.TextIter:
        result = self.buffer.get_iter_at_line(line)
        return result[1] if isinstance(result, tuple) else result

    def _line(self, line: int) -> str:
        line = max(0, min(self._line_count() - 1, line))
        start = self._line_iter(line)
        end = self._line_iter(line)
        if not end.ends_line():
            end.forward_to_line_end()
        return self.buffer.get_text(start, end, True)

    def _iter(self, line: int, col: int) -> Gtk.TextIter:
        if line >= self._line_count():
            return self.buffer.get_end_iter()
        line = max(0, line)
        it = self._line_iter(line)
        length = len(self._line(line))
        it.set_line_offset(max(0, min(length, col)))
        return it

    def cursor(self) -> tuple[int, int]:
        if self.mode in (VISUAL, VLINE) and self.visual_cursor is not None:
            return self.visual_cursor
        it = self.buffer.get_iter_at_mark(self.buffer.get_insert())
        return it.get_line(), it.get_line_offset()

    def _set_cursor(self, line: int, col: int) -> None:
        line = max(0, min(self._line_count() - 1, line))
        col = max(0, min(len(self._line(line)), col))
        self.buffer.place_cursor(self._iter(line, col))
        self.view.scroll_mark_onscreen(self.buffer.get_insert())
        if self.mode in (VISUAL, VLINE):
            self.visual_cursor = (line, col)
            self._select_visual()

    def _select_visual(self) -> None:
        if self.mode not in (VISUAL, VLINE):
            return
        if self.visual_anchor is None or self.visual_cursor is None:
            return
        a_line, a_col = self.visual_anchor
        c_line, c_col = self.visual_cursor
        if self.mode == VLINE:
            start = self._iter(min(a_line, c_line), 0)
            end = self._iter(max(a_line, c_line) + 1, 0)
            if end.equal(self.buffer.get_end_iter()):
                end = self.buffer.get_end_iter()
        else:
            start = self._iter(a_line, a_col)
            end = self._iter(c_line, c_col)
            if start.compare(end) > 0:
                start, end = end, start
        self.buffer.select_range(start, end)
        self.view.scroll_mark_onscreen(self.buffer.get_insert())

    def _visual_bounds(self) -> tuple[Gtk.TextIter, Gtk.TextIter]:
        if self.visual_anchor is None or self.visual_cursor is None:
            return self.buffer.get_iter_at_mark(self.buffer.get_insert()), self.buffer.get_iter_at_mark(self.buffer.get_insert())
        a_line, a_col = self.visual_anchor
        c_line, c_col = self.visual_cursor
        if self.mode == VLINE:
            start = self._iter(min(a_line, c_line), 0)
            end = self._iter(max(a_line, c_line) + 1, 0)
            if end.equal(self.buffer.get_end_iter()):
                end = self.buffer.get_end_iter()
        else:
            start = self._iter(a_line, a_col)
            end = self._iter(c_line, c_col)
            if start.compare(end) > 0:
                start, end = end, start
        return start, end

    def _status(self, message: str | None = None) -> None:
        if message is not None:
            self.message = message
        if self.on_status is not None:
            self.on_status()

    def _enter_normal(self, *, move_left: bool = False) -> None:
        self.mode = NORMAL
        self.visual_anchor = None
        self.visual_cursor = None
        self.pending_op = None
        self.pending_g = False
        self.count = ""
        if move_left:
            line, col = self.cursor()
            if col > 0:
                self._set_cursor(line, col - 1)
            else:
                self.buffer.place_cursor(self._iter(line, col))
        else:
            it = self.buffer.get_iter_at_mark(self.buffer.get_insert())
            self.buffer.place_cursor(it)
        self._status("-- NORMAL --")

    def _begin(self) -> None:
        self.buffer.begin_user_action()

    def _end(self) -> None:
        self.buffer.end_user_action()
        self._after_change()

    def _after_change(self) -> None:
        self._status()

    def _insert_text(self, text: str, *, linewise: bool = False) -> None:
        line, col = self.cursor()
        self._set_cursor(line, col)
        self._begin()
        try:
            self.buffer.insert(self.buffer.get_iter_at_mark(self.buffer.get_insert()), text)
        finally:
            self._end()

    def _delete_range(self, start: Gtk.TextIter, end: Gtk.TextIter) -> str:
        removed = self.buffer.get_text(start, end, True)
        self._begin()
        try:
            self.buffer.delete(start, end)
        finally:
            self._end()
        return removed

    def _word_starts(self, text: str) -> list[int]:
        return [m.start() for m in re.finditer(r"\w+", text)]

    def _move_word(self, forward: bool, big: bool = False) -> None:
        line, col = self.cursor()
        text = self._text()
        # 用整篇文本的位置，避免跨行边界单独处理
        starts = [0]
        for index, char in enumerate(text):
            if char == "\n":
                starts.append(index + 1)
        line_starts = starts
        if line >= len(line_starts):
            return
        offset = line_starts[line] + col
        pattern = r"\w+" if not big else r"\S+"
        if forward:
            match = re.search(pattern, text[offset + 1 :])
            target = offset + 1 + match.start() if match else len(text)
        else:
            matches = list(re.finditer(pattern, text[:offset]))
            target = matches[-1].start() if matches else 0
        target = max(0, min(len(text) - 1, target))
        before = text[:target]
        new_line = before.count("\n")
        new_col = target - (before.rfind("\n") + 1)
        self._set_cursor(new_line, new_col)

    def _move_e(self) -> None:
        line, col = self.cursor()
        text = self._text()
        starts = [0]
        for index, char in enumerate(text):
            if char == "\n":
                starts.append(index + 1)
        offset = starts[line] + col
        match = re.search(r"\w+", text[offset:])
        if not match:
            return
        target = offset + match.start() + max(0, len(match.group(0)) - 1)
        before = text[:target]
        self._set_cursor(before.count("\n"), target - (before.rfind("\n") + 1))

    def _motion(self, key: str, count: int = 1) -> bool:
        line, col = self.cursor()
        if key == "h":
            self._set_cursor(line, col - count)
        elif key == "l":
            self._set_cursor(line, col + count)
        elif key == "j":
            self._set_cursor(line + count, col)
        elif key == "k":
            self._set_cursor(line - count, col)
        elif key == "0":
            self._set_cursor(line, 0)
        elif key == "$":
            self._set_cursor(line, len(self._line(line)))
        elif key == "G":
            self._set_cursor(self._line_count() - 1, 0)
        elif key == "gg":
            self._set_cursor(0, 0)
        elif key == "w":
            for _ in range(count):
                self._move_word(True)
        elif key == "b":
            for _ in range(count):
                self._move_word(False)
        elif key == "e":
            for _ in range(count):
                self._move_e()
        elif key == "%":
            self._match_bracket()
        else:
            return False
        return True

    def _match_bracket(self) -> None:
        line, col = self.cursor()
        text = self._text()
        offset = sum(len(x) + 1 for x in text.split("\n")[:line]) + col
        if offset >= len(text):
            return
        pairs = {"(": ")", "[": "]", "{": "}"}
        closing = {v: k for k, v in pairs.items()}
        char = text[offset]
        if char in pairs:
            depth = 0
            for i in range(offset, len(text)):
                if text[i] == char:
                    depth += 1
                elif text[i] == pairs[char]:
                    depth -= 1
                    if depth == 0:
                        self._goto_offset(i)
                        return
        elif char in closing:
            depth = 0
            for i in range(offset, -1, -1):
                if text[i] == char:
                    depth += 1
                elif text[i] == closing[char]:
                    depth -= 1
                    if depth == 0:
                        self._goto_offset(i)
                        return
        self._status("没有匹配的括号")

    def _goto_offset(self, offset: int) -> None:
        text = self._text()
        before = text[: max(0, offset)]
        self._set_cursor(before.count("\n"), offset - (before.rfind("\n") + 1))

    # -- 寄存器与编辑 -----------------------------------------------
    def _yank(self, start: Gtk.TextIter, end: Gtk.TextIter, *, linewise: bool) -> None:
        self.register = self.buffer.get_text(start, end, True)
        self.register_linewise = linewise
        self._status("已复制")

    def _delete(self, start: Gtk.TextIter, end: Gtk.TextIter, *, linewise: bool) -> None:
        self.register = self.buffer.get_text(start, end, True)
        self.register_linewise = linewise
        self._delete_range(start, end)

    def _delete_line(self, line: int, count: int = 1) -> None:
        end_line = min(self._line_count() - 1, line + count - 1)
        start = self._iter(line, 0)
        end = self._iter(end_line + 1, 0)
        if end.equal(self.buffer.get_end_iter()):
            end = self.buffer.get_end_iter()
        self._delete(start, end, linewise=True)
        self._set_cursor(min(line, self._line_count() - 1), 0)

    def _yank_line(self, line: int, count: int = 1) -> None:
        end_line = min(self._line_count() - 1, line + count - 1)
        start = self._iter(line, 0)
        end = self._iter(end_line + 1, 0)
        if end.equal(self.buffer.get_end_iter()):
            end = self.buffer.get_end_iter()
        text = self.buffer.get_text(start, end, True)
        if not text.endswith("\n"):
            text += "\n"
        self.register = text
        self.register_linewise = True
        self._status(f"已复制 {count} 行")

    def _paste(self, before: bool) -> None:
        if not self.register:
            return
        line, col = self.cursor()
        if self.register_linewise:
            if before:
                target_line = line
            else:
                target_line = line + 1
            it = self._iter(min(target_line, self._line_count()), 0)
            prefix = ""
            if target_line >= self._line_count() and not self._text().endswith("\n"):
                prefix = "\n"
            self._begin()
            try:
                self.buffer.insert(it, prefix + self.register)
            finally:
                self._end()
            self._set_cursor(min(target_line, self._line_count() - 1), 0)
        else:
            self._insert_text(self.register)
            self._set_cursor(line, col)

    def _operator(self, op: str, motion: str, count: int) -> None:
        line, col = self.cursor()
        if motion == op:
            if op == "y":
                self._yank_line(line, count)
            else:
                self._delete_line(line, count)
            return
        start = self._iter(line, col)
        # 复数次移动后的目标
        saved = (line, col)
        for _ in range(count):
            if not self._motion(motion):
                self._set_cursor(*saved)
                return
        end_line, end_col = self.cursor()
        end = self._iter(end_line, end_col)
        if motion in ("w", "b", "e", "G", "gg"):
            if end.compare(start) > 0:
                end.forward_char()
        if start.compare(end) > 0:
            start, end = end, start
        if op == "y":
            self._yank(start, end, linewise=False)
            self._set_cursor(*saved)
        else:
            self._delete(start, end, linewise=False)
            self._set_cursor(line, col)

    # -- 搜索 -------------------------------------------------------
    def _run_search(self, pattern: str, forward: bool = True) -> None:
        self.last_search = pattern
        self.last_search_forward = forward
        if not pattern:
            return
        text = self._text()
        line, col = self.cursor()
        offset = sum(len(x) + 1 for x in text.split("\n")[:line]) + col
        try:
            regex = re.compile(pattern)
            literal = False
        except re.error:
            regex = re.compile(re.escape(pattern))
            literal = True
        if forward:
            match = regex.search(text, offset + 1)
            if match is None:
                match = regex.search(text, 0, offset + 1)
        else:
            matches = list(regex.finditer(text, 0, offset))
            match = matches[-1] if matches else None
            if match is None:
                matches = list(regex.finditer(text, offset + 1))
                match = matches[-1] if matches else None
        if match is None:
            self._status(f"找不到：{pattern}")
            return
        self._goto_offset(match.start())
        prefix = "?" if not forward else "/"
        self._status(f"{prefix}{pattern}")

    # -- 命令模式 ---------------------------------------------------
    def _execute_command(self) -> None:
        raw = self.command_text
        prefix = self.command_prefix
        self.mode = NORMAL
        self.command_text = ""
        if prefix in ("/", "?"):
            self._run_search(raw, forward=prefix == "/")
            return
        if prefix != ":":
            return
        command = raw.strip()
        if not command:
            return
        if command in ("w", "write"):
            if self.on_save:
                self.on_save()
            return
        if command in ("q", "quit"):
            if self.on_quit:
                self.on_quit()
            return
        if command in ("wq", "x"):
            if self.on_save:
                self.on_save()
            if self.on_quit:
                self.on_quit()
            return
        if command[-1] in ("d", "y"):
            range_text = command[:-1].strip()
            rest = command[-1]
        else:
            index = command.rfind("s/")
            if index < 0:
                self._status("无法识别命令")
                return
            range_text = command[:index].strip()
            rest = command[index:]
        lines = self._parse_range(range_text)
        if lines is None:
            self._status("范围无效")
            return
        first, last = lines
        if rest == "d":
            count = last - first + 1
            self._delete_line(first, count)
        elif rest == "y":
            count = last - first + 1
            self._yank_line(first, count)
        elif rest.startswith("s/"):
            self._substitute(first, last, rest)
        else:
            self._status(f"未实现命令：{rest}")

    def _parse_range(self, spec: str) -> tuple[int, int] | None:
        current, _ = self.cursor()
        if spec in ("",):
            return current, current
        if spec == "%":
            return 0, self._line_count() - 1
        if "," in spec:
            left, right = spec.split(",", 1)
            return self._range_point(left, current, 0), self._range_point(right, current, self._line_count() - 1)
        point = self._range_point(spec, current, current)
        return point, point

    def _range_point(self, text: str, current: int, default: int) -> int:
        text = text.strip()
        if not text:
            return default
        if text == ".":
            return current
        if text == "$":
            return self._line_count() - 1
        if text.isdigit():
            return max(0, int(text) - 1)
        if text.startswith("/") and text.endswith("/") and len(text) > 1:
            pattern = text[1:-1]
            for line in range(current, self._line_count()):
                if re.search(pattern, self._line(line)):
                    return line
            return default
        if text.startswith("?") and text.endswith("?") and len(text) > 1:
            pattern = text[1:-1]
            for line in range(current, -1, -1):
                if re.search(pattern, self._line(line)):
                    return line
        return default

    def _substitute(self, first: int, last: int, command: str) -> None:
        parts = command.split("/")
        if len(parts) < 3:
            self._status("替换格式：s/old/new/g")
            return
        old, new, flags = parts[1], parts[2], "/".join(parts[3:])
        global_flag = "g" in flags
        changed = 0
        self._begin()
        try:
            for line in range(first, last + 1):
                text = self._line(line)
                if old not in text:
                    continue
                replaced = text.replace(old, new) if global_flag else text.replace(old, new, 1)
                if replaced == text:
                    continue
                start = self._iter(line, 0)
                end = self._iter(line, 0)
                end.forward_to_line_end()
                self.buffer.delete(start, end)
                self.buffer.insert(self._iter(line, 0), replaced)
                changed += 1
        finally:
            self._end()
        self._status(f"替换 {changed} 行")

    # -- 按键 -------------------------------------------------------
    def handle_key(self, key: str, ctrl: bool = False, alt: bool = False) -> bool:  # noqa: C901
        if self.mode == INSERT:
            if key == "Escape":
                self._enter_normal(move_left=True)
                return True
            return False
        if self.mode == COMMAND:
            if key == "Escape":
                self.mode = NORMAL
                self.command_text = ""
                self.command_prefix = ""
                self._status()
                return True
            if key == "Return":
                self._execute_command()
                return True
            if key == "BackSpace":
                self.command_text = self.command_text[:-1]
                self._status()
                return True
            if len(key) == 1 and not ctrl and not alt:
                self.command_text += key
                self._status()
                return True
            return True
        if ctrl:
            if key == "r":
                self.buffer.redo()
                self._status()
                return True
            return False
        if alt:
            return True

        if self.mode in (VISUAL, VLINE):
            return self._handle_visual(key)
        return self._handle_normal(key)

    def _handle_normal(self, key: str) -> bool:  # noqa: C901
        if self.pending_g:
            self.pending_g = False
            if key == "g":
                self._motion("gg")
                self._status()
            return True
        if self.pending_op is not None:
            op = self.pending_op
            self.pending_op = None
            if key.isdigit() and key != "0":
                self.count += key
                self.pending_op = op
                return True
            count = int(self.count or "1")
            self.count = ""
            if key in ("d", "y") and key == op:
                line, _ = self.cursor()
                if op == "y":
                    self._yank_line(line, count)
                else:
                    self._delete_line(line, count)
                self._status()
                return True
            if key in ("h", "j", "k", "l", "w", "b", "e", "0", "$", "G", "%"):
                self._operator(op, key, count)
                self._status()
            else:
                self._status("未实现的操作符动作")
            return True

        if key.isdigit() and (key != "0" or self.count):
            self.count += key
            self._status()
            return True

        if key == "g":
            self.pending_g = True
            return True
        if key == "G":
            count = int(self.count or "1")
            self.count = ""
            self._set_cursor(self._line_count() - 1, 0)
            self._status()
            return True
        if key in ("h", "j", "k", "l", "w", "b", "e", "0", "$", "%"):
            count = int(self.count or "1")
            self.count = ""
            self._motion(key, count)
            self._status()
            return True
        if key == "i":
            self.mode = INSERT
            self._status("-- INSERT --")
            return True
        if key == "I":
            line, _ = self.cursor()
            text = self._line(line)
            self._set_cursor(line, len(text) - len(text.lstrip()))
            self.mode = INSERT
            self._status("-- INSERT --")
            return True
        if key == "a":
            line, col = self.cursor()
            self._set_cursor(line, min(len(self._line(line)), col + 1))
            self.mode = INSERT
            self._status("-- INSERT --")
            return True
        if key == "A":
            line, _ = self.cursor()
            self._set_cursor(line, len(self._line(line)))
            self.mode = INSERT
            self._status("-- INSERT --")
            return True
        if key in ("o", "O"):
            line, _ = self.cursor()
            if key == "o":
                self._set_cursor(line, len(self._line(line)))
                self._insert_text("\n")
                self._set_cursor(line + 1, 0)
            else:
                self._set_cursor(line, 0)
                self._insert_text("\n")
                self._set_cursor(line, 0)
            self.mode = INSERT
            self._status("-- INSERT --")
            return True
        if key == "x":
            line, col = self.cursor()
            if col < len(self._line(line)):
                self._delete_range(self._iter(line, col), self._iter(line, col + 1))
            self._status()
            return True
        if key == "s":
            line, col = self.cursor()
            if col < len(self._line(line)):
                self._delete_range(self._iter(line, col), self._iter(line, col + 1))
            self.mode = INSERT
            self._status("-- INSERT --")
            return True
        if key == "d":
            self.pending_op = "d"
            return True
        if key == "y":
            self.pending_op = "y"
            return True
        if key in ("p", "P"):
            self._paste(before=key == "P")
            self._status()
            return True
        if key == "u":
            self.buffer.undo()
            self._status()
            return True
        if key == "v":
            self.mode = VISUAL
            self.visual_anchor = self.cursor()
            self.visual_cursor = self.cursor()
            self._select_visual()
            self._status("-- VISUAL --")
            return True
        if key == "V":
            self.mode = VLINE
            self.visual_anchor = self.cursor()
            self.visual_cursor = self.cursor()
            self._select_visual()
            self._status("-- VISUAL LINE --")
            return True
        if key in ("/", "?", ":"):
            self.mode = COMMAND
            self.command_prefix = key
            self.command_text = ""
            self._status()
            return True
        if key == "n":
            if self.last_search:
                self._run_search(self.last_search, self.last_search_forward)
            return True
        if key == "N":
            if self.last_search:
                self._run_search(self.last_search, not self.last_search_forward)
            return True
        if key == "*":
            line, col = self.cursor()
            text = self._line(line)
            m = re.search(r"\w+", text[max(0, col) :])
            if m:
                self._run_search(r"\b" + re.escape(m.group(0)) + r"\b", True)
            return True
        if key == "Escape":
            self._enter_normal()
            return True
        if len(key) == 1:
            self._status(f"未实现：{key}")
            return True
        return False

    def _handle_visual(self, key: str) -> bool:
        if key == "Escape":
            self._enter_normal()
            return True
        if key in ("v", "V"):
            if (key == "v" and self.mode == VISUAL) or (key == "V" and self.mode == VLINE):
                self._enter_normal()
            else:
                self.mode = VISUAL if key == "v" else VLINE
                self._select_visual()
                self._status()
            return True
        if key in ("h", "j", "k", "l", "w", "b", "e", "0", "$", "G", "%"):
            self._motion(key)
            self._select_visual()
            self._status()
            return True
        if key == "d":
            start, end = self._visual_bounds()
            self._delete(start, end, linewise=self.mode == VLINE)
            self._enter_normal()
            return True
        if key == "y":
            start, end = self._visual_bounds()
            self._yank(start, end, linewise=self.mode == VLINE)
            self._enter_normal()
            return True
        if key == "s":
            start, end = self._visual_bounds()
            self._delete(start, end, linewise=self.mode == VLINE)
            self._enter_normal()
            self.mode = INSERT
            self._status("-- INSERT --")
            return True
        if key == "o":
            if self.visual_anchor and self.visual_cursor:
                self.visual_anchor, self.visual_cursor = self.visual_cursor, self.visual_anchor
                self._select_visual()
            return True
        return True

    def status_text(self) -> str:
        if self.mode == COMMAND:
            return self.command_prefix + self.command_text
        if self.mode == INSERT:
            return "-- INSERT --"
        if self.mode == VLINE:
            return "-- VISUAL LINE --"
        if self.mode == VISUAL:
            return "-- VISUAL --"
        return self.message or "-- NORMAL --"
