#!/usr/bin/env python3
"""GUI smoke test for the built-in .multae tab.

Run under a display (or ``xvfb-run -a``):

    xvfb-run -a .venv/bin/python tools/test_multae_view.py
"""

from __future__ import annotations

import base64
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path

import gi

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault(
    "GI_TYPELIB_PATH", str(ROOT / "category_app" / "vendor" / "girepository-1.0")
)

gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib  # noqa: E402

from category_app.app import App  # noqa: E402
from category_app.multae import (  # noqa: E402
    MediaItem,
    MultaeReader,
    NewPacket,
    token_for_index,
    write_multae,
    write_v1_document,
)

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def main() -> int:
    tmp = tempfile.TemporaryDirectory(prefix="multae-view-test-")
    root = Path(tmp.name)
    path = root / "book.multae"
    empty = root / "empty.multae"
    empty.write_bytes(b"")
    v0_cleanup = root / "v0-cleanup.multae"
    write_multae(
        v0_cleanup,
        [
            NewPacket(
                data=b"# cleanup\n\n{{multae:2}}\n",
                format="text/markdown",
                role="body",
                packet_id=1,
            ),
            NewPacket(data=PNG, format="image/png", role="cover", packet_id=2),
        ],
    )
    v1_path = root / "v1.multae"
    write_v1_document(
        v1_path,
        "# V1\n\n" + token_for_index(0) + "\n",
        [MediaItem(data=PNG, mime="image/png", title="v1 image", role="cover")],
    )
    write_multae(
        path,
        [
            NewPacket(data=b"# Title\n\nbody\n", format="text/markdown", role="body", packet_id=1),
            NewPacket(data=b"plain\n", format="text/plain", role="caption", packet_id=2),
            NewPacket(data=PNG, format="image/png", role="cover", packet_id=3),
        ],
    )
    os.environ["CATEGORY_CONFIG"] = str(root / "config.json")
    os.environ["CATEGORY_HISTORY_DIR"] = str(root / "history")
    os.environ["CATEGORY_GUI_APP_ID"] = f"local.category.multaeview.t{os.getpid():x}"

    app = App()
    failures: list[str] = []

    def check(condition: bool, message: str) -> None:
        if not condition:
            failures.append(message)
            print("FAIL", message)

    def run() -> bool:
        try:
            window = app.window
            assert window is not None
            window.config.data.setdefault("editor", {})["vim_mode"] = True
            window._open_multae(empty)
            empty_tab = next(
                (t for t in window.tabs if t.get("multae_path") == str(empty.resolve())),
                None,
            )
            check(empty_tab is not None, "empty multae opened")
            if empty_tab is not None:
                empty_view = empty_tab["multae"]
                check(len(empty_view.reader.packets) == 0, "empty packet count")
                with MultaeReader(empty) as reader:
                    check(len(reader.packets) == 0, "empty container valid")
                empty_view._add_text_packet()
                check(len(empty_view.reader.packets) == 1, "add text packet")
                with MultaeReader(empty) as reader:
                    check(
                        reader.formats[reader.packets[0].format_id] == "text/markdown",
                        "new text format",
                    )
                    check(reader.roles[reader.packets[0].role_id] == "body", "new text role")
                window._close_tab_now(window.tabs.index(empty_tab))

            window._open_multae(v0_cleanup)
            cleanup_tab = next(
                (
                    t
                    for t in window.tabs
                    if t.get("multae_path") == str(v0_cleanup.resolve())
                ),
                None,
            )
            check(cleanup_tab is not None, "v0 cleanup tab opened")
            if cleanup_tab is not None:
                cleanup_view = cleanup_tab["multae"]
                cleanup_view._select_packet(1)
                cleanup_buffer = cleanup_view._text_editors[1][0]
                check(
                    "{{multae:2}}" in cleanup_buffer.get_text(
                        cleanup_buffer.get_start_iter(),
                        cleanup_buffer.get_end_iter(),
                        True,
                    ),
                    "v0 token present",
                )
                check(
                    cleanup_view._source_chip_content(2) is not None,
                    "source chip provider",
                )
                cleanup_view._remove_embed(2)
                cleanup_text = cleanup_view._text_editors[1][0].get_text(
                    cleanup_view._text_editors[1][0].get_start_iter(),
                    cleanup_view._text_editors[1][0].get_end_iter(),
                    True,
                )
                check("{{multae:2}}" not in cleanup_text, "v0 token removed")
                check(
                    [p.packet_id for p in cleanup_view.reader.packets] == [1],
                    "v0 media packet removed",
                )
                window._close_tab_now(window.tabs.index(cleanup_tab))
            window._open_multae(path)
            tab = next(
                (t for t in window.tabs if t.get("multae_path") == str(path.resolve())),
                None,
            )
            check(tab is not None, "tab opened")
            if tab is None:
                return False
            view = tab["multae"]
            check(not hasattr(view, "listbox"), "packet list removed")
            check(len(view.reader.packets) == 3, "packet count")
            check(3 not in view._blocks, "media packet gets no block")
            check(set(view._blocks) == {1, 2}, "only text packets get blocks")
            check(not view._apply_buttons, "no media action blocks")
            view._select_packet(1)
            check(view._source_buffer is not None, "text buffer")
            buffer = view._source_buffer
            initial_text = buffer.get_text(
                buffer.get_start_iter(), buffer.get_end_iter(), True
            )
            check("{{multae:3}}" in initial_text, "legacy media embedded inline")
            check(view.dirty, "legacy media migration marks draft")
            buffer.set_text("# Changed\n")
            check(view.dirty, "dirty after edit")
            check(view.tab_title().endswith("●"), "dirty title marker")
            view._save_text()
            check(not view.dirty, "clean after save")
            with MultaeReader(path) as reader:
                check(reader.read_packet(1) == b"# Changed\n", "text saved to file")

            opened: list[tuple[str, str]] = []
            window._open_external = lambda p, m: opened.append((str(p), m))
            view._select_packet(1)
            view._source_buffer.set_text("# draft\n")
            view._open_external_selected()
            check(bool(opened), "external export")
            if opened:
                external = Path(opened[0][0])
                external.write_text("# external\n", encoding="utf-8")
                view._apply_external()
                with MultaeReader(path) as reader:
                    check(reader.read_packet(1) == b"# external\n", "external apply")

            picture = root / "inserted.png"
            picture.write_bytes(PNG)
            view._select_packet(1)
            buffer = view._source_buffer
            buffer.place_cursor(buffer.get_iter_at_offset(0))
            view._active_text_pid = 1
            before = len(view.reader.packets)
            view._append_gio_file(Gio.File.new_for_path(str(picture)))
            check(len(view.reader.packets) == before + 1, "append image packet")
            image_packet = view.reader.packets[-1]
            buffer = view._text_editors[1][0]
            inserted = buffer.get_text(
                buffer.get_start_iter(), buffer.get_end_iter(), True
            )
            check(
                inserted.startswith(f"{{{{multae:{image_packet.packet_id}}}}}"),
                "image inserted at cursor",
            )
            check("multae-embed-image" in view._render_text(inserted), "image rendered inline")
            check(image_packet.packet_id not in view._blocks, "image does not create a block")
            view._open_packet_external(image_packet)
            check(bool(opened), "image external export")

            before = len(view.reader.packets)
            buffer.place_cursor(buffer.get_iter_at_offset(0))
            dropped = Gdk.FileList.new_from_list([Gio.File.new_for_path(str(picture))])
            check(view._on_drop_files(None, dropped, 0, 0), "image drop handled")
            check(len(view.reader.packets) == before + 1, "drop appends image packet")
            dropped_id = view.reader.packets[-1].packet_id
            buffer = view._text_editors[1][0]
            dropped_text = buffer.get_text(
                buffer.get_start_iter(), buffer.get_end_iter(), True
            )
            check(f"{{{{multae:{view.reader.packets[-1].packet_id}}}}}" in dropped_text,
                  "dropped image inserted inline")
            check(view.reader.packets[-1].packet_id not in view._blocks, "drop does not create a block")

            before = len(view.reader.packets)
            attachment = b"opaque"
            buffer.place_cursor(buffer.get_iter_at_offset(0))
            view._append_media(attachment, "application/x-demo")
            check(len(view.reader.packets) == before + 1, "append attachment packet")
            last = view.reader.packets[-1]
            buffer = view._text_editors[1][0]
            attachment_text = buffer.get_text(
                buffer.get_start_iter(), buffer.get_end_iter(), True
            )
            check(f"{{{{multae:{last.packet_id}}}}}" in attachment_text,
                  "attachment inserted inline")
            view._open_packet_external(last)
            check(bool(opened), "attachment opens externally")
            opened.clear()
            view._open_embed_uri(f"multae-external:{last.packet_id}")
            check(bool(opened), "inline file link opens externally")

            before = len(view.reader.packets)
            buffer.place_cursor(buffer.get_iter_at_offset(0))
            clipboard = Gdk.Display.get_default().get_clipboard()
            texture = Gdk.Texture.new_from_bytes(GLib.Bytes.new(PNG))
            clipboard.set_content(Gdk.ContentProvider.new_for_value(texture))
            clipboard.read_texture_async(None, view._on_paste_texture)
            deadline = time.time() + 5
            while len(view.reader.packets) == before and time.time() < deadline:
                while GLib.MainContext.default().iteration(False):
                    pass
                time.sleep(0.02)
            check(len(view.reader.packets) == before + 1, "paste image packet")
            buffer = view._text_editors[1][0]
            pasted = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)
            check(f"{{{{multae:{view.reader.packets[-1].packet_id}}}}}" in pasted,
                  "pasted image inserted inline")

            # Copying text with a media reference duplicates the media;
            # pasting must allocate a fresh reference rather than share it.
            before = len(view.reader.packets)
            copy_text = f"copy {{{{multae:{image_packet.packet_id}}}}}\n"

            class _FakeClipboard:
                def read_text_finish(self, _result):
                    return copy_text

            view._on_paste_text(_FakeClipboard(), None)
            check(len(view.reader.packets) == before + 1, "paste token copies media")
            buffer = view._text_editors[1][0]
            pasted_text = buffer.get_text(
                buffer.get_start_iter(), buffer.get_end_iter(), True
            )
            check(f"{{{{multae:{image_packet.packet_id}}}}}" in pasted_text,
                  "original media reference remains")
            check(f"{{{{multae:{view.reader.packets[-1].packet_id}}}}}" in pasted_text,
                  "pasted reference uses copied media")
            view._select_packet(1)
            view._sync_source_chips(1)
            check(bool(view._source_chips.get(1)), "source media chips")
            check(1 in view._line_number_renderers, "media-aware line numbers")
            check(view._vim_statuses.get(1) is not None, "vim status bar")
            if view._vim is not None:
                for key in (":", "2", ",", "3", "d"):
                    view._vim.handle_key(key)
                check(
                    ":2,3d" in view._vim_statuses[1].get_text(),
                    "vim command shown at bottom",
                )
                view._vim.handle_key("Escape")

            def current_text() -> str:
                buf, _ = view._text_editors[1]
                return buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True)

            view._update_embed_metadata(image_packet.packet_id, width=240, align="center")
            metadata_text = current_text()
            check(
                f"{{{{multae:{image_packet.packet_id}|w=240|align=center}}}}"
                in metadata_text,
                "image metadata written",
            )
            check(
                "multae-resize-handle" in view._render_text(metadata_text),
                "image resize handle rendered",
            )
            view._reorder_embed_tokens(dropped_id, image_packet.packet_id)
            reordered = current_text()
            check(
                reordered.index(f"{{{{multae:{dropped_id}") <
                reordered.index(f"{{{{multae:{image_packet.packet_id}"),
                "media order changed",
            )
            view._on_source_chip_drop(1, dropped_id, image_packet.packet_id)
            reordered = current_text()
            check(
                reordered.index(f"{{{{multae:{image_packet.packet_id}") <
                reordered.index(f"{{{{multae:{dropped_id}"),
                "source chip drop reorders media",
            )
            view._delete_embed_any(last.packet_id)
            check(f"{{{{multae:{last.packet_id}}}}}" not in current_text(), "media token deleted")
            check(
                last.packet_id not in {p.packet_id for p in view.reader.packets},
                "media packet deleted",
            )

            check(view._vim is not None, "vim engine")
            view._source_buffer.set_text("# dirty\n")
            for char in ":q!":
                view._vim.handle_key(char)
            view._vim.handle_key("Return")
            check(not any(t.get("multae_path") == str(path.resolve()) for t in window.tabs), "vim q! closes")
            if window.tabs:
                window._close_tab_now(window.tabs.index(tab))

            window._open_multae(v1_path)
            v1_tab = next(
                (t for t in window.tabs if t.get("multae_path") == str(v1_path.resolve())),
                None,
            )
            check(v1_tab is not None, "v1 tab opened")
            if v1_tab is not None:
                v1_view = v1_tab["multae"]
                check(v1_view.reader.version == 2, "v1 reader version")
                check(len(v1_view.reader.packets) == 2, "v1 packet count")
                check(not v1_view.dirty, "v1 opens clean")
                check(set(v1_view._blocks) == {1}, "v1 text block")
                v1_text = v1_view._original_text(v1_view.reader.packets[0])
                check("{{multae:2}}" in v1_text, "v1 anchor presentation")
                check("multae-embed-image" in v1_view._render_text(v1_text), "v1 image inline")
                missing = v1_view._render_text("{{multae:999}}nihao")
                check(
                    "multae-embed-missing" in missing and "{{multae:999}}" not in missing,
                    "missing embed gets a placeholder",
                )
                v1_buffer = v1_view._text_editors[1][0]
                v1_buffer.set_text("# V1 edited\n\n{{multae:2|w=260}}\n")
                v1_view._save_text()
                with MultaeReader(v1_path) as reader:
                    check(reader.version == 2, "v1 remains version 2")
                    check(reader.read_packet(1).decode().startswith("# V1 edited"), "v1 text saved")
                    check(reader._v1_media[0].meta == "w=260", "v1 media meta saved")
                time.sleep(0.02)
                write_v1_document(v1_path, "# external reload\n\n", [])
                window._open_multae(v1_path)
                check(v1_tab["multae"] is v1_view, "v1 tab reused")
                reloaded = v1_view._text_editors[1][0].get_text(
                    v1_view._text_editors[1][0].get_start_iter(),
                    v1_view._text_editors[1][0].get_end_iter(),
                    True,
                )
                check(reloaded.startswith("# external reload"), "v1 tab reloads external change")
                v1_view._select_packet(1)
                v1_view._active_text_pid = 1
                v1_before = len(v1_view.reader.packets)
                v1_view._append_media(b"extra", "application/x-demo")
                check(len(v1_view.reader.packets) == v1_before + 1, "v1 append media")
                v1_last = v1_view.reader.packets[-1].packet_id
                v1_buffer = v1_view._text_editors[1][0]
                v1_current = v1_buffer.get_text(
                    v1_buffer.get_start_iter(), v1_buffer.get_end_iter(), True
                )
                check(f"{{{{multae:{v1_last}}}}}" in v1_current, "v1 media token inserted")
                v1_view._delete_embed_any(v1_last)
                check(v1_last not in {p.packet_id for p in v1_view.reader.packets}, "v1 media deleted")
                check(v1_view.auto_preview_btn.get_active() is False, "manual preview default")
                v1_view._select_packet(1)
                v1_buffer = v1_view._text_editors[1][0]
                v1_buffer.set_text("# manual preview\n")
                check(1 in v1_view._preview_stale, "manual preview marked stale")
                check(v1_view.refresh_preview_btn.get_sensitive(), "refresh button enabled")
                v1_view._refresh_all_previews()
                check(1 not in v1_view._preview_stale, "manual refresh clears stale")
                v1_view.auto_preview_btn.set_active(True)
                check(v1_view._auto_preview, "auto preview enabled")
                v1_buffer.set_text("# auto preview\n")
                check(1 not in v1_view._preview_stale, "auto preview does not go stale")
                v1_view._flush_preview(1)
                v1_view.auto_preview_btn.set_active(False)
                window._close_tab_now(window.tabs.index(v1_tab))
            check(not window.tabs, "tab closed")
        except Exception:
            traceback.print_exc()
            failures.append("exception")
        finally:
            app.quit()
        return False

    GLib.timeout_add(700, run)
    app.run([sys.argv[0]])
    tmp.cleanup()
    if failures:
        print(f"multae view FAILED ({len(failures)})")
        return 1
    print("multae view ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
