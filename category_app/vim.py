"""一个刻意做小的 Vim 层：只覆盖项目约定的第一版按键。"""

from __future__ import annotations

import re
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("GtkSource", "5")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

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
        on_force_quit: Callable[[], None] | None = None,
        on_reload: Callable[[bool], None] | None = None,
        clipboard: bool = False,
    ) -> None:
        self.view = view
        self.buffer = view.get_buffer()
        self.on_status = on_status
        self.on_save = on_save
        self.on_quit = on_quit
        self.on_force_quit = on_force_quit
        self.on_reload = on_reload
        self.clipboard = bool(clipboard)
        self.mode = NORMAL
        self.count = ""
        self.pending_op: str | None = None
        self.pending_op_count: int | None = None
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
        self.search_history: list[str] = []
        self.search_tag = self.buffer.create_tag("vim-search", background="#fff3a3")
        self.command_history: list[str] = []
        self.command_index = 0
        self.command_cursor = 0
        self.pending_textobj: str | None = None
        self.pending_g_op: str | None = None
        self.pending_find: dict | None = None
        self.pending_replace: str | None = None
        self.last_find: tuple[str, bool, bool] | None = None  # char, forward, till
        self.last_change: dict | None = None
        self.replaying = False
        self.insert_record: dict | None = None
        self.insert_text = ""
        self._capture_insert = False
        self._internal_insert = False
        self.replace_mode = False
        self.last_visual: tuple[str, tuple[int, int], tuple[int, int]] | None = None
        self.buffer.connect("insert-text", self._on_insert_text)

    # -- 插入捕获与位置 ---------------------------------------------
    def _on_insert_text(self, _buffer, _location, text, _length) -> None:
        if self.mode == INSERT and self._capture_insert and not self._internal_insert:
            self.insert_text += text

    def _finish_insert(self) -> None:
        if not self._capture_insert:
            return
        text = self.insert_text
        record = self.insert_record or {}
        self._capture_insert = False
        self.insert_record = None
        self.insert_text = ""
        if record.get("kind") == "change" and record.get("op"):
            record = dict(record)
            record["text"] = text
            record["kind"] = "change"
        elif record.get("kind") == "insert" and record.get("where"):
            record = dict(record)
            record["text"] = text
        else:
            return
        if not self.replaying and (text or record.get("force")):
            self.last_change = record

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
        except Exception:
            pass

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

    def _delete_char(self, count: int = 1) -> None:
        line, col = self.cursor()
        end_col = min(self._line_len(line), col + max(1, count))
        if end_col <= col:
            return
        self._delete(self._iter(line, col), self._iter(line, end_col), linewise=False)
        if not self.replaying:
            self.last_change = {"kind": "delete_char", "count": count}
        self._status()
    # -- 搜索 -------------------------------------------------------
    def _highlight_search(self, pattern: str) -> None:
        try:
            regex = re.compile(pattern)
        except re.error:
            regex = re.compile(re.escape(pattern))
        start = self.buffer.get_start_iter()
        end = self.buffer.get_end_iter()
        self.buffer.remove_tag(self.search_tag, start, end)
        text = self._text()
        for match in regex.finditer(text):
            if match.end() <= match.start():
                continue
            begin = self.buffer.get_iter_at_offset(match.start())
            finish = self.buffer.get_iter_at_offset(match.end())
            self.buffer.apply_tag(self.search_tag, begin, finish)

    def _clear_search(self) -> None:
        self.buffer.remove_tag(
            self.search_tag, self.buffer.get_start_iter(), self.buffer.get_end_iter()
        )

    def _run_search(self, pattern: str, forward: bool = True, *, remember: bool = True) -> None:
        if not pattern:
            pattern = self.last_search or ""
        if not pattern:
            self._status("没有搜索模式")
            return
        if remember:
            self.last_search = pattern
            self.last_search_forward = forward
            if not self.search_history or self.search_history[-1] != pattern:
                self.search_history.append(pattern)
        text = self._text()
        line, col = self.cursor()
        offset = self._offset(line, col)
        try:
            regex = re.compile(pattern)
        except re.error:
            regex = re.compile(re.escape(pattern))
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
        self._highlight_search(pattern)
        self._goto_offset(match.start())
        prefix = "?" if not forward else "/"
        self._status(f"{prefix}{pattern}")

    # -- 命令模式 ---------------------------------------------------
    def _execute_command(self) -> None:
        raw = self.command_text
        prefix = self.command_prefix
        self.mode = NORMAL
        self.command_text = ""
        self.command_cursor = 0
        if prefix in ("/", "?"):
            if raw:
                self.command_history.append(prefix + raw)
                self.command_index = len(self.command_history)
            self._run_search(raw, forward=prefix == "/")
            return
        if prefix != ":":
            return
        command = raw.strip()
        if not command:
            return
        self.command_history.append(":" + command)
        self.command_index = len(self.command_history)
        self.command_index = max(0, self.command_index)
        if command in ("q!", "quit!"):
            callback = getattr(self, "on_force_quit", None) or self.on_quit
            if callback:
                callback()
            return
        if command in ("q", "quit"):
            if self.on_quit:
                self.on_quit()
            return
        if command in ("w", "write"):
            if self.on_save:
                self.on_save()
            return
        if command in ("wq", "x"):
            if self.on_save:
                self.on_save()
            if self.on_quit:
                self.on_quit()
            return
        if command in ("e", "edit"):
            callback = getattr(self, "on_reload", None)
            if callback:
                callback(False)
            else:
                self._status("没有重新加载回调")
            return
        if command in ("e!", "edit!"):
            callback = getattr(self, "on_reload", None)
            if callback:
                callback(True)
            else:
                self._status("没有重新加载回调")
            return
        if command in ("noh", "nohlsearch"):
            self._clear_search()
            self._status("已清除搜索高亮")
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
            self.last_change = {"kind": "delete_line", "count": count}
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

    # -- 编辑辅助 ---------------------------------------------------
    def _word_at_cursor(self) -> str:
        line, col = self.cursor()
        text = self._line(line)
        for match in re.finditer(r"\w+", text):
            if match.start() <= col <= match.end():
                return match.group(0)
        match = re.search(r"\w+", text[col:])
        return match.group(0) if match else ""

    def _find_operator(self, op: str, kind: str, char: str, count: int) -> None:
        saved = self.cursor()
        forward = kind in ("f", "t")
        till = kind in ("t", "T")
        if not self._find_char(char, forward, False, count):
            self._status(f"找不到：{char}")
            return
        target = self.cursor()
        if forward:
            start = self._iter(*saved)
            end = self._iter(*target)
            if not till:
                end.forward_char()
        else:
            start = self._iter(*target) if not till else self._iter(target[0], target[1] + 1)
            end = self._iter(*saved)
            if not till:
                end.forward_char()
        if start.compare(end) > 0:
            start, end = end, start
        if op == "y":
            self._yank(start, end, linewise=False)
            self._set_cursor(*saved)
            return
        if op == "c":
            self._delete(start, end, linewise=False)
            self._set_cursor(start.get_line(), start.get_line_offset())
            self._enter_insert("c", pending={"kind": "change", "op": "c", "motion": "find", "count": count, "force": True})
            return
        self._delete(start, end, linewise=False)
        self._set_cursor(start.get_line(), start.get_line_offset())
        if not self.replaying:
            self.last_change = {"kind": "find", "motion": kind, "char": char, "count": count}
        self._status()

    def _visual_delete_bounds(self) -> tuple[Gtk.TextIter, Gtk.TextIter]:
        start, end = self._visual_bounds()
        if self.mode == VISUAL:
            line = end.get_line()
            if end.get_line_offset() < self._line_len(line):
                end.forward_char()
        return start, end

    def _indent_selection(self, dedent: bool = False) -> None:
        if self.mode == VLINE and self.visual_anchor and self.visual_cursor:
            first = min(self.visual_anchor[0], self.visual_cursor[0])
            last = max(self.visual_anchor[0], self.visual_cursor[0])
        else:
            start, end = self._visual_bounds()
            first = start.get_line()
            last = end.get_line()
        if self.mode != VLINE and end.get_line_offset() == 0:
            last = max(first, last - 1)
        self._begin()
        try:
            for line in range(first, last + 1):
                it = self._iter(line, 0)
                if dedent:
                    text = self._line(line)
                    remove = 0
                    while remove < 4 and remove < len(text) and text[remove] == " ":
                        remove += 1
                    if remove:
                        self.buffer.delete(it, self._iter(line, remove))
                else:
                    self.buffer.insert(it, "    ")
        finally:
            self._end()
        self._enter_normal()
        self._set_cursor(first, 0)
        if not self.replaying:
            self.last_change = {"kind": "indent", "dedent": dedent, "lines": last - first + 1}

    def _join_lines(self, first: int, last: int) -> None:
        if last <= first:
            return
        self._begin()
        try:
            for line in range(first, last):
                start = self._iter(line, self._line_len(line))
                end = self._iter(line + 1, 0)
                if end.get_line_offset() == 0:
                    self.buffer.delete(start, end)
                    self.buffer.insert(start, " ")
                else:
                    break
        finally:
            self._end()
        self._set_cursor(first, 0)
        if not self.replaying:
            self.last_change = {"kind": "join", "count": last - first + 1}
        self._status()

    def _toggle_selection(self) -> None:
        start, end = self._visual_delete_bounds()
        text = self.buffer.get_text(start, end, True)
        if not text:
            return
        self._begin()
        try:
            self.buffer.delete(start, end)
            self.buffer.insert(start, text.swapcase())
        finally:
            self._end()
        self._enter_normal()
        self._status()

    def _replace_chars(self, char: str, count: int) -> None:
        if self.mode in (VISUAL, VLINE):
            start, end = self._visual_delete_bounds()
            text = self.buffer.get_text(start, end, True)
            if not text:
                return
            replaced = "".join(char if ch != "\n" else ch for ch in text)
            self._begin()
            try:
                self.buffer.delete(start, end)
                self.buffer.insert(start, replaced)
            finally:
                self._end()
            self._enter_normal()
            self._status()
            return
        line, col = self.cursor()
        text = self._line(line)
        if col >= len(text):
            return
        stop = min(len(text), col + max(1, count))
        new = text[:col] + char * (stop - col) + text[stop:]
        self._begin()
        try:
            start = self._iter(line, 0)
            end = self._iter(line, len(text))
            self.buffer.delete(start, end)
            self.buffer.insert(start, new)
        finally:
            self._end()
        self._set_cursor(line, stop - 1)
        if not self.replaying:
            self.last_change = {"kind": "replace", "char": char, "count": count}
        self._status()

    def _repeat_change(self, count: int = 1) -> None:
        record = self.last_change
        if record is None:
            self._status("没有可重复的修改")
            return
        self.replaying = True
        try:
            for _ in range(max(1, count)):
                kind = record.get("kind")
                if kind == "operator":
                    self._apply_operator("d", record["motion"], record.get("count", 1), textobj=record.get("textobj"), record=False)
                elif kind == "find":
                    self._find_operator("d", record["motion"], record["char"], record.get("count", 1))
                elif kind == "change":
                    self._replay_change(record)
                elif kind == "delete_char":
                    self._delete_char(record.get("count", 1))
                elif kind == "delete_line":
                    line, _ = self.cursor()
                    self._delete_line(line, record.get("count", 1))
                elif kind == "paste":
                    self._paste(record.get("before", False))
                elif kind == "insert":
                    self._replay_insert(record)
                elif kind == "replace":
                    self._replace_chars(record.get("char", ""), record.get("count", 1))
                elif kind == "join":
                    line, _ = self.cursor()
                    self._join_lines(line, min(self._line_count() - 1, line + record.get("count", 2) - 1))
                elif kind == "indent":
                    self._indent_current(record.get("dedent", False), record.get("lines", 1))
        finally:
            self.replaying = False
        self._status()

    def _replay_insert(self, record: dict) -> None:
        text = record.get("text", "")
        where = record.get("where", "i")
        line, col = self.cursor()
        if where == "o":
            self._set_cursor(line, self._line_len(line))
            self.buffer.insert(self.buffer.get_iter_at_mark(self.buffer.get_insert()), "\n")
            line += 1
            col = 0
        elif where == "O":
            self._set_cursor(line, 0)
            self.buffer.insert(self.buffer.get_iter_at_mark(self.buffer.get_insert()), "\n")
            col = 0
        elif where == "A":
            col = self._line_len(line)
        elif where == "I":
            col = self._first_nonblank(line)
        self._set_cursor(line, col)
        if text:
            self._internal_insert = True
            try:
                self.buffer.insert(self.buffer.get_iter_at_mark(self.buffer.get_insert()), text)
            finally:
                self._internal_insert = False
            self._set_cursor(*self._pos(self._offset(line, col) + len(text)))

    def _replay_change(self, record: dict) -> None:
        text = record.get("text", "")
        motion = record.get("motion", "l")
        count = record.get("count", 1)
        textobj = record.get("textobj")
        if textobj is not None:
            rng = self._text_object_range(textobj[0] == "i", textobj[1], count)
        elif motion == "line":
            line, _ = self.cursor()
            rng = self._linewise_range(line, line + count - 1)
        elif motion == "v":
            return
        elif motion == "find":
            motion = "w"
            rng = self._operator_range(motion, 1)
        else:
            rng = self._operator_range(motion, count)
        if rng is None:
            return
        start, end, linewise = rng
        line_start = start.get_line()
        offset = start.get_offset()
        self._delete(start, end, linewise=linewise)
        if linewise:
            self._set_cursor(line_start, 0)
        else:
            self._set_cursor(*self._pos(offset))
        if text:
            self._internal_insert = True
            self._begin()
            try:
                self.buffer.insert(self.buffer.get_iter_at_mark(self.buffer.get_insert()), text)
            finally:
                self._end()
                self._internal_insert = False
            self._set_cursor(*self._pos((offset if not linewise else self._offset(line_start, 0)) + len(text)))

    def _indent_current(self, dedent: bool, lines: int) -> None:
        line, _ = self.cursor()
        self._begin()
        try:
            for target in range(line, min(self._line_count(), line + lines)):
                it = self._iter(target, 0)
                if dedent:
                    text = self._line(target)
                    remove = 0
                    while remove < 4 and remove < len(text) and text[remove] == " ":
                        remove += 1
                    if remove:
                        self.buffer.delete(it, self._iter(target, remove))
                else:
                    self.buffer.insert(it, "    ")
        finally:
            self._end()

    # -- 按键 -------------------------------------------------------
    def _handle_command_key(self, key: str, ctrl: bool, alt: bool) -> bool:
        if key == "Escape":
            self.mode = NORMAL
            self.command_text = ""
            self.command_prefix = ""
            self.command_cursor = 0
            self._status()
            return True
        if key == "Return":
            self._execute_command()
            return True
        if key == "Up":
            if self.command_history:
                if self.command_index == len(self.command_history):
                    self.command_draft = self.command_prefix + self.command_text
                self.command_index = max(0, self.command_index - 1)
                entry = self.command_history[self.command_index]
                self.command_prefix = entry[:1]
                self.command_text = entry[1:]
                self.command_cursor = len(self.command_text)
            self._status()
            return True
        if key == "Down":
            if self.command_history:
                self.command_index = min(len(self.command_history), self.command_index + 1)
                if self.command_index == len(self.command_history):
                    entry = getattr(self, "command_draft", self.command_prefix)
                    self.command_prefix, self.command_text = entry[:1], entry[1:]
                else:
                    entry = self.command_history[self.command_index]
                    self.command_prefix, self.command_text = entry[:1], entry[1:]
                self.command_cursor = len(self.command_text)
            self._status()
            return True
        if ctrl and key in ("a", "A"):
            self.command_cursor = 0
            return True
        if ctrl and key in ("e", "E"):
            self.command_cursor = len(self.command_text)
            return True
        if ctrl and key in ("u", "U"):
            self.command_text = self.command_text[self.command_cursor :]
            self.command_cursor = 0
            self._status()
            return True
        if ctrl and key in ("w", "W"):
            before = self.command_text[: self.command_cursor].rstrip()
            cut = len(before)
            while cut > 0 and not before[cut - 1].isspace():
                cut -= 1
            self.command_text = self.command_text[:cut] + self.command_text[self.command_cursor :]
            self.command_cursor = cut
            self._status()
            return True
        if key == "Left":
            self.command_cursor = max(0, self.command_cursor - 1)
            return True
        if key == "Right":
            self.command_cursor = min(len(self.command_text), self.command_cursor + 1)
            return True
        if key == "Home":
            self.command_cursor = 0
            return True
        if key == "End":
            self.command_cursor = len(self.command_text)
            return True
        if key == "BackSpace":
            if self.command_cursor > 0:
                self.command_text = self.command_text[: self.command_cursor - 1] + self.command_text[self.command_cursor :]
                self.command_cursor -= 1
            self._status()
            return True
        if key == "Delete":
            self.command_text = self.command_text[: self.command_cursor] + self.command_text[self.command_cursor + 1 :]
            self._status()
            return True
        if len(key) == 1 and not ctrl and not alt:
            self.command_text = self.command_text[: self.command_cursor] + key + self.command_text[self.command_cursor :]
            self.command_cursor += 1
            self._status()
            return True
        return True

    def handle_key(self, key: str, ctrl: bool = False, alt: bool = False) -> bool:  # noqa: C901
        if self.mode == INSERT:
            if key == "Escape":
                self._enter_normal(move_left=True)
                return True
            if self.replace_mode and len(key) == 1 and not ctrl and not alt:
                line, col = self.cursor()
                text = self._line(line)
                if col < len(text):
                    self.buffer.delete(self._iter(line, col), self._iter(line, col + 1))
                self._internal_insert = True
                try:
                    self.buffer.insert(self.buffer.get_iter_at_mark(self.buffer.get_insert()), key)
                finally:
                    self._internal_insert = False
                self._set_cursor(line, col + 1)
                self._status()
                return True
            if self.replace_mode and key == "BackSpace":
                line, col = self.cursor()
                if col > 0:
                    self.buffer.delete(self._iter(line, col - 1), self._iter(line, col))
                    self._set_cursor(line, col - 1)
                return True
            return False
        if self.mode == COMMAND:
            return self._handle_command_key(key, ctrl, alt)
        if ctrl:
            if key == "r":
                self.buffer.redo()
                self._status()
                return True
            if key in ("d", "u", "f", "b"):
                top, bottom = self._visible_span()
                span = max(1, bottom - top)
                delta = {"d": span // 2, "u": -span // 2, "f": span, "b": -span}[key]
                self._page_move(delta)
                self._status()
                return True
            return False
        if alt:
            return True
        if self.mode in (VISUAL, VLINE):
            return self._handle_visual(key)
        return self._handle_normal(key)

    def _handle_normal(self, key: str) -> bool:  # noqa: C901
        if self.pending_find is not None:
            spec = self.pending_find
            self.pending_find = None
            if spec.get("op"):
                self._find_operator(spec["op"], spec["kind"], key, spec.get("count", 1))
            else:
                saved = self.cursor()
                if not self._find_char(key, spec["kind"] in ("f", "t"), spec["kind"] in ("t", "T"), spec.get("count", 1)):
                    self._status(f"找不到：{key}")
                else:
                    self._status()
                self._set_cursor(*self.cursor())
                del saved
            return True
        if self.pending_textobj is not None and self.pending_op is not None:
            obj = key
            inner = self.pending_textobj
            op = self.pending_op
            count = int(self.count or "1") * (self.pending_op_count or 1)
            self.pending_textobj = None
            self.pending_op = None
            self.pending_op_count = None
            self.count = ""
            self._apply_operator(op, "textobj", count, textobj=(inner, obj))
            return True
        if self.pending_op is not None:
            op = self.pending_op
            if key in ("i", "a"):
                self.pending_textobj = key
                return True
            if key == "g":
                self.pending_op = None
                self.pending_g = True
                self.pending_g_op = op
                self.count = str(self.pending_op_count or "")
                self.pending_op_count = None
                return True
            if key in ("f", "F", "t", "T"):
                op_count = self.pending_op_count or 1
                self.pending_op = None
                self.pending_op_count = None
                self.pending_find = {"op": op, "kind": key, "count": op_count * int(self.count or "1")}
                self.count = ""
                return True
            if key.isdigit() and key != "0":
                self.count += key
                return True
            count = int(self.count or "1") * (self.pending_op_count or 1)
            self.count = ""
            self.pending_op = None
            self.pending_op_count = None
            if key == op:
                line, _ = self.cursor()
                if op == "y":
                    self._yank_line(line, count)
                elif op == "c":
                    start, end, _ = self._linewise_range(line, line + count - 1)
                    first_line = start.get_line()
                    self._begin()
                    try:
                        self.buffer.delete(start, end)
                        if start.get_offset() < self.buffer.get_char_count():
                            self.buffer.insert(start, "\n")
                    finally:
                        self._end()
                    self._set_cursor(first_line, 0)
                    self._enter_insert("c", pending={"kind": "change", "op": "c", "motion": "line", "count": count, "force": True})
                else:
                    self._delete_line(line, count)
                    self.last_change = {"kind": "delete_line", "count": count} if not self.replaying else self.last_change
                self._status()
                return True
            if key in self._motion_keys():
                self._apply_operator(op, key, count)
                return True
            self._status("未实现的操作符动作")
            return True
        if self.pending_g:
            self.pending_g = False
            count_text = self.count
            self.count = ""
            if self.pending_g_op is not None:
                op = self.pending_g_op
                self.pending_g_op = None
                if key == "g":
                    line, _ = self.cursor()
                    if op == "d":
                        self._delete_line(0, 1) if line == 0 else self._apply_operator("d", "gg", 1)
                        self.last_change = {"kind": "operator", "op": "d", "motion": "gg", "count": 1} if not self.replaying else self.last_change
                    elif op == "y":
                        start, end, _ = self._linewise_range(0, self._line_count() - 1)
                        self._yank(start, end, linewise=True)
                    else:
                        self._apply_operator(op, "gg", 1)
                    self._status()
                    return True
            if key == "g":
                self._goto_line(int(count_text) - 1 if count_text else 0)
            elif key in ("*", "#"):
                word = self._word_at_cursor()
                if word:
                    self._run_search(re.escape(word), forward=key != "#")
            elif key == "v":
                self._restore_visual()
            else:
                self._status(f"未实现：g{key}")
            self._status()
            return True
        if self.pending_replace is not None:
            self.pending_replace = None
            self._replace_chars(key, int(self.count or "1"))
            self.count = ""
            return True
        if key.isdigit() and (key != "0" or self.count):
            self.count += key
            self._status()
            return True
        raw_count = self.count
        count = int(raw_count or "1")
        self.count = ""
        if key == "g":
            self.pending_g = True
            self.count = raw_count
            return True
        if key == "G":
            target = count - 1 if raw_count else self._line_count() - 1
            self._goto_line(target)
            self._status()
            return True
        if key in self._motion_keys():
            if key in ("f", "F", "t", "T"):
                self.pending_find = {"op": None, "kind": key, "count": count}
                return True
            self._motion(key, count)
            self._status()
            return True
        if key in (";", ","):
            if self.last_find is None:
                self._status("没有可重复的字符查找")
            else:
                char, forward, till = self.last_find
                if key == ",":
                    forward = not forward
                self._find_char(char, forward, till, count)
                self._status()
            return True
        if key in ("i", "I", "a", "A", "o", "O"):
            line, col = self.cursor()
            if key == "i":
                self._enter_insert("i")
            elif key == "a":
                self._set_cursor(line, min(self._line_len(line), col + 1))
                self._enter_insert("a")
            elif key == "I":
                self._set_cursor(line, self._first_nonblank(line))
                self._enter_insert("I")
            elif key == "A":
                self._set_cursor(line, self._line_len(line))
                self._enter_insert("A")
            elif key == "o":
                self._set_cursor(line, self._line_len(line))
                self.buffer.insert(self.buffer.get_iter_at_mark(self.buffer.get_insert()), "\n")
                self._set_cursor(line + 1, 0)
                self._enter_insert("o")
            else:
                self._set_cursor(line, 0)
                self.buffer.insert(self.buffer.get_iter_at_mark(self.buffer.get_insert()), "\n")
                self._set_cursor(line, 0)
                self._enter_insert("O")
            return True
        if key == "D":
            self._apply_operator("d", "$", count)
            return True
        if key == "C":
            self._apply_operator("c", "$", count)
            return True
        if key == "Y":
            line, _ = self.cursor()
            self._yank_line(line, count)
            self._status()
            return True
        if key == "x":
            self._delete_char(count)
            return True
        if key == "s":
            line, col = self.cursor()
            end_col = min(self._line_len(line), col + count)
            if end_col > col:
                self._delete(self._iter(line, col), self._iter(line, end_col), linewise=False)
            self._enter_insert("s", pending={"kind": "change", "op": "c", "motion": "l", "count": count, "force": True})
            return True
        if key == "J":
            line, _ = self.cursor()
            self._join_lines(line, min(self._line_count() - 1, line + count))
            return True
        if key in ("d", "y", "c"):
            self.pending_op = key
            self.pending_op_count = count if raw_count else None
            self.count = ""
            return True
        if key == "p":
            for _ in range(count):
                self._paste(before=False)
            if not self.replaying:
                self.last_change = {"kind": "paste", "before": False}
            self._status()
            return True
        if key == "P":
            for _ in range(count):
                self._paste(before=True)
            if not self.replaying:
                self.last_change = {"kind": "paste", "before": True}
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
        if key == "r":
            self.pending_replace = "normal"
            self.count = raw_count
            return True
        if key == "R":
            self.mode = INSERT
            self.replace_mode = True
            self._capture_insert = True
            self.insert_text = ""
            self.insert_record = {"kind": "insert", "where": "R"}
            self._status("-- REPLACE --")
            return True
        if key == ".":
            self._repeat_change(count)
            return True
        if key in ("/", "?", ":"):
            self.mode = COMMAND
            self.command_prefix = key
            self.command_text = ""
            self.command_cursor = 0
            self.command_index = len(self.command_history)
            self._status()
            return True
        if key == "n":
            if self.last_search:
                self._run_search(self.last_search, self.last_search_forward, remember=False)
            return True
        if key == "N":
            if self.last_search:
                self._run_search(self.last_search, not self.last_search_forward, remember=False)
            return True
        if key == "*":
            word = self._word_at_cursor()
            if word:
                self._run_search(r"\b" + re.escape(word) + r"\b", True)
            return True
        if key == "#":
            word = self._word_at_cursor()
            if word:
                self._run_search(r"\b" + re.escape(word) + r"\b", False)
            return True
        if key == "Escape":
            self._enter_normal()
            return True
        if len(key) == 1:
            self._status(f"未实现：{key}")
            return True
        return False

    def _motion_keys(self) -> set[str]:
        return {"h", "j", "k", "l", "w", "b", "e", "W", "B", "E", "0", "^", "$", "G", "%", "H", "M", "L", "{", "}", "(", ")", "f", "F", "t", "T"}

    def _restore_visual(self) -> None:
        if not self.last_visual:
            self._status("没有上次选区")
            return
        mode, anchor, cursor = self.last_visual
        self.mode = mode
        self.visual_anchor = anchor
        self.visual_cursor = cursor
        self._set_cursor(*cursor)
        self._select_visual()
        self._status()

    def _handle_visual(self, key: str) -> bool:
        if self.pending_replace == "visual":
            self.pending_replace = None
            count = int(self.count or "1")
            self.count = ""
            self._replace_chars(key, count)
            return True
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
        if key.isdigit() and (key != "0" or self.count):
            self.count += key
            return True
        count = int(self.count or "1")
        self.count = ""
        if key in self._motion_keys():
            self._motion(key, count)
            self._select_visual()
            self._status()
            return True
        if key == "o":
            if self.visual_anchor and self.visual_cursor:
                self.visual_anchor, self.visual_cursor = self.visual_cursor, self.visual_anchor
                self._select_visual()
            return True
        if key in ("d", "y", "c", "s"):
            start, end = self._visual_delete_bounds()
            if key == "y":
                self._yank(start, end, linewise=self.mode == VLINE)
                self._enter_normal()
                return True
            self._delete(start, end, linewise=self.mode == VLINE)
            if key in ("c", "s"):
                self._enter_insert("c", pending={"kind": "change", "op": "c", "motion": "v", "force": True})
            else:
                self._enter_normal()
            return True
        if key in (">", "<"):
            self._indent_selection(dedent=key == "<")
            return True
        if key == "J":
            start, end = self._visual_bounds()
            first = start.get_line()
            last = end.get_line()
            if last > first:
                self._join_lines(first, last - 1 if end.get_line_offset() == 0 else last)
            self._enter_normal()
            return True
        if key == "~":
            self._toggle_selection()
            return True
        if key == "r":
            self.pending_replace = "visual"
            self.count = str(count) if count > 1 else ""
            return True
        if key == "R":
            start, end = self._visual_delete_bounds()
            self._delete(start, end, linewise=self.mode == VLINE)
            self._enter_insert("R", pending={"kind": "insert", "where": "R", "force": True})
            return True
        return True
    def status_text(self) -> str:
        if self.mode == COMMAND:
            return self.command_prefix + self.command_text
        if self.mode == INSERT:
            return "-- REPLACE --" if self.replace_mode else "-- INSERT --"
        if self.mode == VLINE:
            return "-- VISUAL LINE --"
        if self.mode == VISUAL:
            return "-- VISUAL --"
        return self.message or "-- NORMAL --"
