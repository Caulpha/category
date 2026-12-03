"""底层 Vim 文本操作、移动与操作符。

从 ``vim.py`` 拆出的第一层：只依赖 ``Gtk.TextBuffer`` 和当前光标状态，
不处理命令模式、搜索或 visual 模式的完整状态机。
"""

from __future__ import annotations

import re

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from .vim_constants import INSERT, NORMAL, VISUAL, VLINE  # noqa: E402
from . import diagnostics


class VimTextMixin:
    """Buffer primitives, motions and operators for :class:`VimEngine`."""

    def _offset(self, line: int, col: int) -> int:
        text = self._text()
        starts = [0]
        for index, char in enumerate(text):
            if char == "\n":
                starts.append(index + 1)
        if line >= len(starts):
            return len(text)
        return starts[line] + max(0, min(len(self._line(line)), col))

    def _pos(self, offset: int) -> tuple[int, int]:
        text = self._text()
        offset = max(0, min(len(text), offset))
        before = text[:offset]
        return before.count("\n"), offset - (before.rfind("\n") + 1)

    def _line_len(self, line: int) -> int:
        return len(self._line(line))

    def _first_nonblank(self, line: int) -> int:
        text = self._line(line)
        return len(text) - len(text.lstrip())

    def _visible_span(self) -> tuple[int, int]:
        try:
            rect = self.view.get_visible_rect()
            if rect.height <= 0:
                raise ValueError
            top = self.view.get_line_at_y(rect.y)[0]
            bottom = self.view.get_line_at_y(rect.y + max(0, rect.height - 1))[0]
            return max(0, top), min(self._line_count() - 1, bottom)
        except Exception:
            return 0, self._line_count() - 1

    def _page_move(self, delta: int) -> None:
        top, bottom = self._visible_span()
        line, col = self.cursor()
        self._set_cursor(max(0, min(self._line_count() - 1, line + delta)), col)
        self.view.scroll_mark_onscreen(self.buffer.get_insert())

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
        if self.mode in (VISUAL, VLINE) and self.visual_anchor and self.visual_cursor:
            self.last_visual = (self.mode, self.visual_anchor, self.visual_cursor)
        self._finish_insert()
        self.mode = NORMAL
        self.replace_mode = False
        self.visual_anchor = None
        self.visual_cursor = None
        self.pending_op = None
        self.pending_op_count = None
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

    @staticmethod
    def _char_kind(char: str, big: bool = False) -> int:
        if char.isspace():
            return 0
        if big or char.isalnum() or char == "_":
            return 1
        return 2

    def _move_word(self, forward: bool, big: bool = False) -> None:
        text = self._text()
        if not text:
            return
        line, col = self.cursor()
        offset = min(len(text), self._offset(line, col))
        if forward:
            i = offset
            if i < len(text) and self._char_kind(text[i], big):
                kind = self._char_kind(text[i], big)
                while i < len(text) and self._char_kind(text[i], big) == kind:
                    i += 1
            while i < len(text) and self._char_kind(text[i], big) == 0:
                i += 1
            if i >= len(text):
                i = max(0, len(text) - 1)
        else:
            i = offset - 1
            while i >= 0 and self._char_kind(text[i], big) == 0:
                i -= 1
            if i >= 0:
                kind = self._char_kind(text[i], big)
                while i > 0 and self._char_kind(text[i - 1], big) == kind:
                    i -= 1
            i = max(0, i)
        self._set_cursor(*self._pos(i))

    def _move_e(self, big: bool = False) -> None:
        text = self._text()
        if not text:
            return
        line, col = self.cursor()
        i = min(len(text), self._offset(line, col))
        if i < len(text) and self._char_kind(text[i], big) == 0:
            while i < len(text) and self._char_kind(text[i], big) == 0:
                i += 1
        if i < len(text):
            kind = self._char_kind(text[i], big)
            while i + 1 < len(text) and self._char_kind(text[i + 1], big) == kind:
                i += 1
        self._set_cursor(*self._pos(max(0, i)))

    def _goto_line(self, line: int, col: int = 0) -> None:
        self._set_cursor(max(0, min(self._line_count() - 1, line)), col)

    def _move_paragraph(self, forward: bool, count: int = 1) -> None:
        line, _ = self.cursor()
        for _ in range(count):
            step = 1 if forward else -1
            target = line
            while 0 <= target + step < self._line_count():
                target += step
                if target != line and not self._line(target).strip():
                    break
            line = max(0, min(self._line_count() - 1, target))
        self._set_cursor(line, 0)

    def _move_sentence(self, forward: bool, count: int = 1) -> None:
        text = self._text()
        offset = self._offset(*self.cursor())
        for _ in range(count):
            if forward:
                match = re.search(r"[.!?](?:\s+|$)", text[offset + 1 :])
                offset = offset + 1 + match.end() if match else len(text)
            else:
                matches = list(re.finditer(r"[.!?](?:\s+|$)", text[:offset]))
                offset = matches[-1].end() if matches else 0
        self._set_cursor(*self._pos(offset))

    def _find_char(self, char: str, forward: bool, till: bool, count: int = 1) -> bool:
        line, col = self.cursor()
        text = self._line(line)
        pos = col
        found = -1
        for _ in range(max(1, count)):
            if forward:
                nxt = text.find(char, pos + 1)
            else:
                nxt = text.rfind(char, 0, pos)
            if nxt < 0:
                return False
            found = nxt
            pos = nxt
        if till:
            found += -1 if forward else 1
        if found < 0:
            return False
        self._set_cursor(line, found)
        self.last_find = (char, forward, till)
        return True

    def _move_e_big(self) -> None:
        line, col = self.cursor()
        text = self._text()
        offset = self._offset(line, col)
        match = re.search(r"\S+", text[offset:])
        if not match:
            return
        target = offset + match.start() + max(0, len(match.group(0)) - 1)
        self._set_cursor(*self._pos(target))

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
        elif key == "^":
            self._set_cursor(line, self._first_nonblank(line))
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
                self._move_e(False)
        elif key == "W":
            for _ in range(count):
                self._move_word(True, big=True)
        elif key == "B":
            for _ in range(count):
                self._move_word(False, big=True)
        elif key == "E":
            for _ in range(count):
                self._move_e(True)
        elif key == "{":
            self._move_paragraph(False, count)
        elif key == "}":
            self._move_paragraph(True, count)
        elif key == "(":
            self._move_sentence(False, count)
        elif key == ")":
            self._move_sentence(True, count)
        elif key == "H":
            top, _ = self._visible_span()
            self._set_cursor(top, 0)
        elif key == "M":
            top, bottom = self._visible_span()
            self._set_cursor((top + bottom) // 2, 0)
        elif key == "L":
            _, bottom = self._visible_span()
            self._set_cursor(max(0, bottom - 1), 0)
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
    def _set_register(self, text: str, linewise: bool) -> None:
        self.register = text
        self.register_linewise = linewise
        if not self.clipboard or not text:
            return
        try:
            display = Gdk.Display.get_default()
            if display is not None:
                display.get_clipboard().set(text)
        except Exception as exc:
            diagnostics.report_exception("VimTextMixin._set_register", exc, level="debug")

    def _yank(self, start: Gtk.TextIter, end: Gtk.TextIter, *, linewise: bool) -> None:
        self._set_register(self.buffer.get_text(start, end, True), linewise)
        self._status("已复制")

    def _delete(self, start: Gtk.TextIter, end: Gtk.TextIter, *, linewise: bool) -> None:
        self._set_register(self.buffer.get_text(start, end, True), linewise)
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
        self._set_register(text, True)
        self._status(f"已复制 {count} 行")

    def _paste(self, before: bool) -> None:
        if self.clipboard:
            self._paste_clipboard(before)
            return
        self._paste_register(self.register, self.register_linewise, before)

    def _paste_clipboard(self, before: bool) -> None:
        try:
            display = Gdk.Display.get_default()
            clipboard = display.get_clipboard() if display is not None else None
        except Exception:
            clipboard = None
        if clipboard is None:
            self._paste_register(self.register, self.register_linewise, before)
            return

        def done(clip, result) -> None:
            try:
                text = clip.read_text_finish(result) or ""
            except GLib.Error:
                text = ""
            if text:
                self._paste_register(text, text.endswith("\n"), before)
            else:
                self._paste_register(self.register, self.register_linewise, before)

        try:
            clipboard.read_text_async(None, done)
        except Exception:
            self._paste_register(self.register, self.register_linewise, before)

    def _paste_register(self, text: str, linewise: bool, before: bool) -> None:
        if not text:
            return
        line, col = self.cursor()
        if linewise:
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
                self.buffer.insert(it, prefix + text)
            finally:
                self._end()
            self._set_cursor(min(target_line, self._line_count() - 1), 0)
        else:
            self._insert_text(text)
            self._set_cursor(line, col)

    def _enter_insert(self, where: str, *, pending: dict | None = None) -> None:
        self.mode = INSERT
        self.replace_mode = False
        self._capture_insert = True
        self.insert_text = ""
        self.insert_record = pending or {"kind": "insert", "where": where}
        self._status("-- INSERT --")

    def _word_bounds(self, offset: int, big: bool = False) -> tuple[int, int] | None:
        pattern = r"\S+" if big else r"\w+"
        for match in re.finditer(pattern, self._text()):
            if match.start() <= offset <= match.end():
                return match.start(), match.end()
        for match in re.finditer(pattern, self._text()):
            if match.start() > offset:
                return match.start(), match.end()
        return None

    def _text_object_range(self, inner: bool, obj: str, count: int) -> tuple[Gtk.TextIter, Gtk.TextIter, bool] | None:
        line, col = self.cursor()
        text = self._text()
        offset = self._offset(line, col)
        if obj in ("w", "W"):
            big = obj == "W"
            bounds = self._word_bounds(offset, big)
            if bounds is None:
                return None
            first, last = bounds
            for _ in range(max(0, count - 1)):
                nxt = self._word_bounds(last + 1, big)
                if nxt is None:
                    break
                last = nxt[1]
            if not inner:
                end = last
                while end < len(text) and text[end].isspace() and text[end] != "\n":
                    end += 1
                if end == last:
                    while first > 0 and text[first - 1].isspace() and text[first - 1] != "\n":
                        first -= 1
                last = end
            return self._iter(*self._pos(first)), self._iter(*self._pos(last)), False
        if obj in ('"', "'", "`"):
            left = text.rfind(obj, 0, offset)
            right = text.find(obj, offset + 1)
            if left < 0 or right < 0 or "\n" in text[left:right]:
                return None
            if inner:
                return self._iter(*self._pos(left + 1)), self._iter(*self._pos(right)), False
            return self._iter(*self._pos(left)), self._iter(*self._pos(right + 1)), False
        if obj in "([{<":
            pairs = {"(": ")", "[": "]", "{": "}", "<": ">"}
            opening, closing = obj, pairs[obj]
            left = -1
            depth = 0
            for i in range(offset, -1, -1):
                if text[i] == opening:
                    depth += 1
                    if depth == 1:
                        left = i
                        break
                elif text[i] == closing and i != offset:
                    depth -= 1
            if left < 0:
                return None
            depth = 0
            right = -1
            for i in range(left, len(text)):
                if text[i] == opening:
                    depth += 1
                elif text[i] == closing:
                    depth -= 1
                    if depth == 0:
                        right = i
                        break
            if right < 0:
                return None
            if inner:
                return self._iter(*self._pos(left + 1)), self._iter(*self._pos(right)), False
            return self._iter(*self._pos(left)), self._iter(*self._pos(right + 1)), False
        if obj == "p":
            first = line
            while first > 0 and self._line(first - 1).strip():
                first -= 1
            last = line
            while last + 1 < self._line_count() and self._line(last + 1).strip():
                last += 1
            start = self._iter(first, 0)
            end = self._iter(last + 1, 0)
            if end.equal(self.buffer.get_end_iter()):
                end = self.buffer.get_end_iter()
            if not inner and last + 1 < self._line_count():
                end = self._iter(min(last + 2, self._line_count() - 1), 0)
                if end.equal(self.buffer.get_end_iter()):
                    end = self.buffer.get_end_iter()
            return start, end, True
        return None

    def _linewise_range(self, first: int, last: int) -> tuple[Gtk.TextIter, Gtk.TextIter, bool]:
        first = max(0, min(self._line_count() - 1, first))
        last = max(0, min(self._line_count() - 1, last))
        if last < first:
            first, last = last, first
        start = self._iter(first, 0)
        end = self._iter(last + 1, 0)
        if end.equal(self.buffer.get_end_iter()):
            end = self.buffer.get_end_iter()
        return start, end, True

    def _operator_range(self, motion: str, count: int) -> tuple[Gtk.TextIter, Gtk.TextIter, bool] | None:
        line, col = self.cursor()
        if motion in ("j", "k"):
            target = line + (count if motion == "j" else -count)
            return self._linewise_range(line, target)
        if motion in ("G", "gg"):
            target = self._line_count() - 1 if motion == "G" else 0
            return self._linewise_range(line, target)
        if motion in ("$", "D"):
            start = self._iter(line, col)
            end = self._iter(line, self._line_len(line))
            return start, end, False
        if motion == "0":
            return self._iter(line, 0), self._iter(line, col), False
        if motion == "^":
            return self._iter(line, 0), self._iter(line, self._first_nonblank(line)), False
        if motion == "h":
            target = max(0, col - count)
            return self._iter(line, target), self._iter(line, col), False
        if motion == "l":
            target = min(self._line_len(line), col + count)
            return self._iter(line, col), self._iter(line, target), False
        if motion == "%":
            saved = self.cursor()
            self._match_bracket()
            target = self.cursor()
            self._set_cursor(*saved)
            if target == saved:
                return None
            start = self._iter(*saved)
            end = self._iter(target[0], target[1] + 1)
            if start.compare(end) > 0:
                start, end = end, start
            return start, end, False
        saved = self.cursor()
        if not self._motion(motion, count):
            return None
        target = self.cursor()
        self._set_cursor(*saved)
        start = self._iter(*saved)
        end = self._iter(*target)
        if motion in ("e", "E"):
            if end.get_line_offset() < self._line_len(end.get_line()):
                end.forward_char()
        if start.compare(end) > 0:
            start, end = end, start
        return start, end, False

    def _apply_operator(self, op: str, motion: str, count: int = 1, *, textobj: tuple[str, str] | None = None, record: bool = True) -> None:
        if textobj is not None:
            rng = self._text_object_range(textobj[0] == "i", textobj[1], count)
        else:
            rng = self._operator_range(motion, count)
        if rng is None:
            self._status("未找到范围")
            return
        start, end, linewise = rng
        saved = self.cursor()
        if op == "y":
            self._yank(start, end, linewise=linewise)
            self._set_cursor(*saved)
            return
        if op == "c":
            if linewise:
                first_line = start.get_line()
                self._begin()
                try:
                    self.buffer.delete(start, end)
                    if start.get_offset() < self.buffer.get_char_count():
                        self.buffer.insert(start, "\n")
                finally:
                    self._end()
                self._set_cursor(first_line, 0)
            else:
                self._delete(start, end, linewise=False)
                self._set_cursor(start.get_line(), start.get_line_offset())
            pending = {"kind": "change", "op": "c", "motion": motion, "count": count, "textobj": textobj, "force": True}
            self._enter_insert("c", pending=pending)
            return
        self._delete(start, end, linewise=linewise)
        self._set_cursor(start.get_line(), start.get_line_offset())
        if record and not self.replaying:
            self.last_change = {"kind": "operator", "op": "d", "motion": motion, "count": count, "textobj": textobj}
        self._status()
