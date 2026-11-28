#!/usr/bin/env python3
"""GUI smoke test for the single-body .multae editor.

Run under a display (or ``xvfb-run -a``):

    xvfb-run -a .venv/bin/python tools/test_multae_view.py
"""

from __future__ import annotations

import base64
import os
import sys
import tempfile
import time
from pathlib import Path

import gi

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault(
    "GI_TYPELIB_PATH", str(ROOT / "category_app" / "vendor" / "girepository-1.0")
)
# App reads the application id at import time.  Set it before importing App,
# otherwise Gtk.Application forwards activation to the running desktop
# instance, app.run() returns immediately, and the test silently verifies
# nothing.
os.environ["CATEGORY_GUI_APP_ID"] = f"local.category.multaeview.t{os.getpid():x}"

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

from category_app.app import App  # noqa: E402
from category_app.multae_tree_view import _BlockEditor  # noqa: E402
def _descendants(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        yield from _descendants(child)
        child = child.get_next_sibling()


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


def _raise(exc: Exception):
    raise exc


def main() -> int:
    tmp = tempfile.TemporaryDirectory(prefix="multae-view-test-")
    root = Path(tmp.name)
    (root / "config.json").write_text(
        '{"multae": {"recent_highlight_count": 2, "recent_highlight_mode": "persistent"}}',
        encoding="utf-8",
    )
    empty = root / "empty.multae"
    empty.write_bytes(b"")
    v0 = root / "v0.multae"
    write_multae(
        v0,
        [
            NewPacket(
                data=b"# old\n\n{{multae:2}}\n\nbad {{multae:999}}\n",
                format="text/markdown",
                role="body",
                packet_id=1,
            ),
            NewPacket(data=PNG, format="image/png", role="cover", packet_id=2),
        ],
    )
    v1 = root / "v1.multae"
    write_v1_document(
        v1,
        "# V1\n\n" + token_for_index(0) + "\n\n" + token_for_index(1) + "\n",
        [
            MediaItem(data=PNG, mime="image/png", title="v1 image", role="cover"),
            MediaItem(data=b"note-body", mime="text/plain", title="note", role="attachment"),
        ],
    )
    pool_file = root / "pool.multae"
    write_v1_document(
        pool_file,
        token_for_index(0) + token_for_index(1),
        [
            MediaItem(data=PNG, mime="image/png", title="pool one", role="cover"),
            MediaItem(data=b"note-two", mime="text/plain", title="pool two", role="attachment"),
        ],
    )
    category_ref_file = root / "category-ref.multae"
    write_v1_document(category_ref_file, "see {{category:101}}\n", [])
    category_carpe_file = root / "category-ref.md"
    category_carpe_file.write_text("see {{category:101}}\n", encoding="utf-8")
    os.environ["CATEGORY_CONFIG"] = str(root / "config.json")
    os.environ["CATEGORY_HISTORY_DIR"] = str(root / "history")

    app = App()
    failures: list[str] = []

    def check(condition: bool, message: str) -> None:
        if not condition:
            failures.append(message)
            print("FAIL", message)

    def pump_until(predicate, timeout: float = 8.0) -> bool:
        loop = GLib.MainLoop()
        def poll() -> bool:
            if predicate():
                loop.quit()
                return False
            return True
        poll_id = GLib.timeout_add(20, poll)
        timeout_id = GLib.timeout_add(int(timeout * 1000), loop.quit)
        loop.run()
        return predicate()

    def run() -> bool:
        try:
            window = app.window
            assert window is not None
            window.config.data.setdefault("editor", {})["vim_mode"] = True

            detail_probe = Gtk.Box()
            window._append_file_tags(
                detail_probe,
                {
                    "file": {"file_id": 101},
                    "tags": [{"tag_id": 201, "tag_name": "detail-tag"}],
                },
            )
            detail_labels = [
                widget.get_label()
                for widget in _descendants(detail_probe)
                if isinstance(widget, Gtk.Label)
            ]
            check("标签（1）" in detail_labels,
                  "file tags render in the right-hand detail pane")
            check("detail-tag" in detail_labels,
                  "the detail pane lists the file's tags")
            check(any(
                isinstance(widget, Gtk.Button)
                and widget.get_icon_name() == "list-add-symbolic"
                for widget in _descendants(detail_probe)
            ), "the detail pane can add a tag")

            window._open_multae(empty)
            tab = next(t for t in window.tabs if t.get("multae_path") == str(empty.resolve()))
            view = tab["multae"]
            check(len(view.reader.packets) == 0, "empty container")
            check(view._auto_preview is False, "manual preview default")
            check(view._auto_check is not None and not view._auto_check.get_active(), "manual check")
            check(view._recent_count == 2, "recent highlight count from config")
            check(view._recent_persistent, "recent highlight mode from config")
            check(view._pool_toggle is not None
                  and not view._pool_toggle.get_active(),
                  "resource pool starts collapsed")
            check(view._pool_body is not None and not view._pool_body.get_visible(),
                  "collapsed pool body hidden")
            view._set_pool_expanded(True)
            check(view._pool_toggle.get_active() and view._pool_body.get_visible(),
                  "resource pool expands")
            check(all(button.get_visible() for button in view._pool_add_buttons),
                  "pool add buttons visible when expanded")
            view._set_pool_expanded(False)
            check(not view._pool_toggle.get_active()
                  and not view._pool_body.get_visible(),
                  "resource pool collapses to one row")
            media_id = view._add_media_from_bytes(PNG, "image/png", "shot")
            check(media_id == 1, "new resource id")
            check("{{multae:1}}" in view._source_buffer.get_text(
                view._source_buffer.get_start_iter(), view._source_buffer.get_end_iter(), True
            ), "visible token inserted")
            check(view._vim is not None, "vim engine built")
            check(view._pool_box.get_first_child() is not None, "pool card built")
            check("1 项" in view._pool_toggle.get_label(), "collapsed header shows count")
            end = view._source_buffer.get_end_iter()
            for ch in "abc":
                view._source_buffer.insert(end, ch)
                end = view._source_buffer.get_end_iter()
            check(len(view._recent_marks) <= 2, "recent highlight queue bounded")
            view._save_text()
            with MultaeReader(empty) as reader:
                check(reader.version == 2, "empty save is v1")
                check(len(reader.packets) == 2, "empty save text+media")
                check("{{multae:2}}" in reader.read_packet(1).decode(), "saved anchor")

            check(view._title_entry is not None, "title entry built")
            check(view._title_entry.get_text() == "empty", "title entry starts with file stem")
            renamed = empty.with_name("empty-renamed.multae")
            view._title_entry.set_text("empty-renamed")
            view._title_entry.emit("activate")
            check(view.path == renamed, "title renames the .multae path")
            check(not empty.exists() and renamed.exists(), "title rename moves the file")
            check(tab.get("multae_path") == str(renamed.resolve()), "tab path follows title")
            check(tab.get("title") == renamed.name, "tab title follows title")
            view._title_entry.set_text("")
            view._title_entry.emit("activate")
            check(renamed.exists() and view._title_entry.get_text() == "empty-renamed",
                  "empty title is rejected")
            window._close_tab_now(window.tabs.index(tab))

            window._open_multae(v0)
            tab = next(t for t in window.tabs if t.get("multae_path") == str(v0.resolve()))
            view = tab["multae"]
            text = view._source_buffer.get_text(
                view._source_buffer.get_start_iter(), view._source_buffer.get_end_iter(), True
            )
            check("{{multae:1}}" in text, "v0 token normalized")
            check("{{multae:999}}" in text, "invalid token kept")
            check(view._pool[1].data == PNG, "v0 media loaded")
            view._save_text()
            with MultaeReader(v0) as reader:
                check(reader.version == 2, "v0 rewritten as v1")
                saved = reader.read_packet(1).decode()
                check("{{multae:999}}" in saved, "invalid token saved as text")
                check("{{multae:2}}" in saved, "valid media saved")
            window._close_tab_now(window.tabs.index(tab))

            window._open_multae(pool_file)
            pool_tab = next(
                t for t in window.tabs if t.get("multae_path") == str(pool_file.resolve())
            )
            pool_view = pool_tab["multae"]
            pool_view._move_media_to_backup(2)
            check(not pool_view._pool[2].backup,
                  "referenced media cannot move to backup")
            pool_view._source_buffer.set_text("{{multae:1}}")
            check(2 in pool_view._pool and not pool_view._pool[2].backup,
                  "unreferenced media stays in main pool")
            pool_view._move_media_to_backup(2)
            check(pool_view._pool[2].backup, "media moved to backup pool")
            check(pool_view._backup_box is not None
                  and pool_view._backup_box.get_first_child() is not None,
                  "backup card visible after manual move")
            pool_view._save_text()
            with MultaeReader(pool_file) as reader:
                check(len(reader.packets) == 2, "save writes only referenced media")
            check(2 in pool_view._pool and pool_view._pool[2].backup,
                  "manual backup survives save")
            check(not pool_view.dirty, "backup does not keep document dirty")
            pool_view._insert_media_token(2)
            check(not pool_view._pool[2].backup, "inserting backup returns it to main pool")
            pool_view._save_text()
            with MultaeReader(pool_file) as reader:
                check(len(reader.packets) == 3, "restored backup is written")
            pool_view._source_buffer.set_text("{{multae:1}}")
            pool_view._save_text()
            check(2 not in pool_view._pool,
                  "unreferenced main media is dropped after save")
            window._close_tab_now(window.tabs.index(pool_tab))

            old_file_refs = window.file_refs_for_text
            old_category_refs = window.category_refs_for_text

            def fake_file_refs(_text, *, exclude_file_id=None):
                if exclude_file_id == 101:
                    return {}
                return {101: ("note.md", "text/markdown", 1234)}

            window.file_refs_for_text = fake_file_refs
            window.category_refs_for_text = fake_file_refs
            try:
                window._open_multae(category_ref_file)
                cat_tab = next(
                    t for t in window.tabs
                    if t.get("multae_path") == str(category_ref_file.resolve())
                )
                cat_view = cat_tab["multae"]
                check(101 in cat_view._category_pool, "category token enters pool")
                check(not cat_view._category_pool[101].backup,
                      "category reference starts in main pool")
                check("category-file-card" in cat_view._render_text(),
                      "category token renders as a file card")
                cat_view._move_category_to_backup(101)
                check(not cat_view._category_pool[101].backup,
                      "referenced category cannot move to backup")
                cat_view._source_buffer.set_text("see\n")
                check(101 in cat_view._category_pool
                      and not cat_view._category_pool[101].backup,
                      "unreferenced category stays in main pool")
                cat_view._move_category_to_backup(101)
                check(cat_view._category_pool[101].backup,
                      "category moved to backup pool")
                check(cat_view._backup_box is not None
                      and cat_view._backup_box.get_first_child() is not None,
                      "backup category card visible")
                cat_view._save_text()
                with MultaeReader(category_ref_file) as reader:
                    check(reader.version == 2, "category save is v1")
                    check(len(reader.packets) == 1,
                          "category refs do not add media packets")
                    check(reader.read_packet(1).decode() == "see\n",
                          "saved category token removed as text")
                check(101 in cat_view._category_pool
                      and cat_view._category_pool[101].backup,
                      "manual category backup survives save")
                check(not cat_view.dirty, "category backup does not dirty document")
                cat_view._insert_category_token(101)
                body = cat_view._source_buffer.get_text(
                    cat_view._source_buffer.get_start_iter(),
                    cat_view._source_buffer.get_end_iter(),
                    True,
                )
                check("{{category:101}}" in body,
                      "inserting category card writes the text token")
                check(not cat_view._category_pool[101].backup,
                      "inserting category restores it to main pool")
                cat_view._save_text()
                with MultaeReader(category_ref_file) as reader:
                    check(len(reader.packets) == 1,
                          "category reference still adds no media packet")
                    check("{{category:101}}" in reader.read_packet(1).decode(),
                          "category token is written back as text")
                cat_view._source_buffer.set_text("see\n")
                cat_view._save_text()
                check(101 not in cat_view._category_pool,
                      "unreferenced category is dropped after save")
                with MultaeReader(category_ref_file) as reader:
                    check(len(reader.packets) == 1,
                          "dropping category adds no packet")
                    check("category:101" not in reader.read_packet(1).decode(),
                          "dropped category token is gone from disk")
                window._close_tab_now(window.tabs.index(cat_tab))
            finally:
                window.file_refs_for_text = old_file_refs
                window.category_refs_for_text = old_category_refs

            window._open_editor(category_carpe_file)
            carpe_tab = next(
                t for t in window.tabs
                if t.get("editor_path") == str(category_carpe_file.resolve())
            )
            carpe = carpe_tab["editor"]
            opened: list[int] = []
            old_open_new_tab = window._open_file_new_tab
            window._open_file_new_tab = lambda file_id: opened.append(file_id)

            class _CarpeValue:
                def to_string(self):
                    return "42"

            try:
                carpe._on_open_file(None, _CarpeValue())
            finally:
                window._open_file_new_tab = old_open_new_tab
            check(opened == [42], "Carpe file reference opens in a new tab")
            window._close_tab_now(window.tabs.index(carpe_tab))

            # A file must not be able to reference itself: otherwise saving
            # would create a self-loop in the category graph.
            old_file_id_for_path = window.file_id_for_path
            old_error = window._error
            errors: list[str] = []
            category_carpe_file.write_text("{{category:101}}\n", encoding="utf-8")
            window.file_id_for_path = lambda p: (
                101 if Path(p).resolve() in {
                    category_carpe_file.resolve(),
                    category_ref_file.resolve(),
                } else None
            )
            window._error = lambda message: errors.append(str(message))
            try:
                window._open_editor(category_carpe_file)
                self_carpe_tab = next(
                    t for t in window.tabs
                    if t.get("editor_path") == str(category_carpe_file.resolve())
                )
                self_carpe = self_carpe_tab["editor"]
                check(self_carpe._file_id == 101, "Carpe resolves its own file id")
                before = category_carpe_file.read_bytes()
                check(self_carpe.save() is False, "Carpe refuses self reference")
                check(category_carpe_file.read_bytes() == before,
                      "Carpe self reference leaves file unchanged")
                window._close_tab_now(window.tabs.index(self_carpe_tab))

                write_v1_document(
                    category_ref_file,
                    "{{category:101}}\n",
                    [],
                )
                window._open_multae(category_ref_file)
                self_multae_tab = next(
                    t for t in window.tabs
                    if t.get("multae_path") == str(category_ref_file.resolve())
                )
                self_multae = self_multae_tab["multae"]
                check(self_multae.session.file_id == 101,
                      "Multae resolves its own file id")
                check(101 not in self_multae._category_pool,
                      "self reference is not added to the category pool")
                before = category_ref_file.read_bytes()
                self_multae._save_text()
                check(errors, "Multae reports the self reference")
                check(category_ref_file.read_bytes() == before,
                      "Multae self reference leaves file unchanged")
                window._close_tab_now(window.tabs.index(self_multae_tab))
            finally:
                window.file_id_for_path = old_file_id_for_path
                window._error = old_error

            window._open_multae(v1)
            tab = next(t for t in window.tabs if t.get("multae_path") == str(v1.resolve()))
            view = tab["multae"]
            check(view._pool[1].display_title == "v1 image", "v1 title loaded")
            check(view._pool[2].display_title == "note", "text attachment kept in pool")
            check(view._preview_panel is not None and view._preview_panel.get_visible(),
                  "preview starts visible")
            check(view._editor_panel is not None and not view._editor_panel.get_visible(),
                  "editor starts collapsed")
            check(view._expand_button is not None
                  and view._expand_button.get_label() == "展开编辑",
                  "editor expand button starts collapsed")
            check(view._save_button is not None and view._save_button.get_visible(),
                  "save button stays in toolbar")
            check(view._outline_button is not None
                  and view._outline_button.get_active(),
                  "outline button starts active")
            check(view._outline_panel is not None
                  and view._outline_panel.get_visible(),
                  "outline panel starts visible")
            view._outline_button.set_active(False)
            check(view._outline_button.get_active(),
                  "the active view mode cannot be blank")
            check(view._outline_panel.get_visible(),
                  "the active outline mode stays visible")
            view._tree_button.set_active(True)
            check(view._view_stack.get_visible_child_name() == "tree",
                  "Tree switches to the block view")
            check(view._outline_panel.get_visible(),
                  "Tree keeps the outline sidebar")
            check(view._outline_panel.graph_mode(),
                  "Tree shows the outline graph beside the cards")
            check(not view._outline_button.get_active(),
                  "Tree deactivates the plain outline tree")
            check(view._outline_graph_button.get_active(),
                  "Tree keeps the graph mode active")
            check(view._tree_view is not None
                  and not view._tree_view._list.get_visible(),
                  "Tree replaces the block list with the graph")
            check(not view._expand_button.get_sensitive(),
                  "Tree disables the editor expand button")
            view._outline_button.set_active(True)
            check(view._view_stack.get_visible_child_name() == "document",
                  "outline mode restores the document view")
            check(view._outline_panel.get_visible(),
                  "outline mode restores the outline sidebar")
            check(not view._outline_panel.graph_mode(),
                  "outline mode restores the outline tree")
            check(not view._tree_button.get_active(),
                  "outline mode deactivates Tree")
            check(not view._outline_graph_button.get_active(),
                  "outline mode deactivates the graph")
            check(view._tree_view is not None
                  and view._tree_view._list.get_visible(),
                  "outline mode restores the block list")
            check(view._expand_button.get_sensitive(),
                  "outline mode enables the editor expand button")
            view._expand_button.emit("clicked")
            check(view._editor_panel.get_visible(),
                  "editor expands beside preview")
            check(view._editor_expanded, "editor expand state recorded")
            check(view._preview_panel.get_visible(),
                  "preview remains visible while editing")
            check(view._expand_button.get_label() == "收起编辑",
                  "expand button switches label")
            view._expand_button.emit("clicked")
            check(not view._editor_panel.get_visible(),
                  "editor folds away")
            check(view._preview_panel.get_visible(),
                  "preview remains after collapsing editor")
            check(view._expand_button.get_label() == "展开编辑",
                  "expand button restores label")
            body_now = view._source_buffer.get_text(
                view._source_buffer.get_start_iter(), view._source_buffer.get_end_iter(), True
            )
            check("note-body" not in body_now, "text attachment not concatenated into body")
            buffer = view._source_buffer
            html = view._render_text()
            check("multae-embed-image" in html, "valid token rendered")
            check("{{multae:1}}" not in html, "token hidden in preview")
            check("multae-media://media/1" in html, "preview streams media by URI")
            check("data:image/png;base64" not in html, "preview avoids inline image payload")
            buffer.set_text("{{multae:1}} {{multae:9}}\n")
            valid_tag = buffer.get_tag_table().lookup("multae-token-valid")
            invalid_tag = buffer.get_tag_table().lookup("multae-token-invalid")
            check(
                valid_tag is not None and buffer.get_iter_at_offset(0).has_tag(valid_tag),
                "valid token highlighted",
            )
            check(
                invalid_tag is not None and buffer.get_iter_at_offset(14).has_tag(invalid_tag),
                "invalid token highlighted",
            )
            found_valid = view._token_at_offset(0)
            found_invalid = view._token_at_offset(14)
            check(found_valid is not None and found_valid[2], "valid token tooltip target")
            check(found_invalid is not None and not found_invalid[2], "invalid token tooltip target")
            buffer.set_text("a {{multae:1}} b {{multae:1}} c\n")
            view._save_text()
            with MultaeReader(v1) as reader:
                check(len(reader.packets) == 2, "duplicate media stored once")
                saved = reader.read_packet(1).decode()
                check(saved.count("{{multae:2}}") == 2, "duplicate anchors preserved")
            check(view._pool[1].media_id == 1, "duplicate keeps one pool item")
            check(2 not in view._pool, "unreferenced duplicate media dropped after save")

            buffer.set_text("only bad {{multae:99}}\n")
            view._save_text()
            with MultaeReader(v1) as reader:
                check(len(reader.packets) == 1, "invalid-only save is text")
                check("{{multae:99}}" in reader.read_packet(1).decode(), "invalid literal saved")
            check(not view._pool, "unreferenced main media dropped after save")
            check(view._backup_box is not None and view._backup_box.get_first_child() is not None,
                  "empty backup pool placeholder built")

            new_id = view._add_media_from_bytes(PNG, "image/png", "again")
            check(new_id == 1, "resource added with fresh id after cleanup")
            check(1 in view._pool, "resource re-added")
            check("{{multae:1}}" in view._source_buffer.get_text(
                view._source_buffer.get_start_iter(), view._source_buffer.get_end_iter(), True
            ), "resource token inserted")
            check(view._pool_box.get_first_child() is not None, "pool card visible")
            view._fork_media_from_pool(1)
            check(2 in view._pool, "fork added a second pool item")
            check(view._pool[1].data == view._pool[2].data, "fork keeps media bytes")
            check(view._pool[1] is not view._pool[2], "fork is an independent item")
            check(view._source_buffer.get_text(
                view._source_buffer.get_start_iter(), view._source_buffer.get_end_iter(), True
            ).count("{{multae:2}}") == 1, "fork token inserted")
            view._remove_media_from_pool(2)
            view._remove_media_from_pool(1)
            check(1 not in view._pool and 2 not in view._pool, "resource removed")
            check(view._source_buffer.get_text(
                view._source_buffer.get_start_iter(), view._source_buffer.get_end_iter(), True
            ).count("{{multae:1}}") == 1, "removed token remains invalid")

            buffer.set_text("# manual\n")
            check(view._preview_controller.stale, "edit marks preview stale")
            check(view._refresh_button is not None and view._refresh_button.get_sensitive(), "refresh enabled")
            view._refresh_all_previews()
            check(not view._preview_controller.stale, "manual refresh clears stale")
            view._auto_check.set_active(True)
            check(view._auto_preview, "auto preview enabled")
            buffer.set_text("# auto\n")
            check(view._preview_controller.stale, "auto edit schedules a preview refresh")
            view._save_text()
            view._auto_check.set_active(False)

            with MultaeReader(v1) as reader:
                before = len(reader.packets)
            write_v1_document(
                v1,
                "external\n\n" + token_for_index(0) + "\n",
                [MediaItem(data=PNG, mime="image/png", title="external")],
            )
            check(view.reload_if_changed(force=True), "force reload")
            check("external" in view._source_buffer.get_text(
                view._source_buffer.get_start_iter(), view._source_buffer.get_end_iter(), True
            ), "external text reloaded")
            check(before != len(view.reader.packets), "external packet count refreshed")

            buffer.set_text(
                "# 第一章\n\nintro\n\n## 第一节\n\nalpha\n\n### 细节\n\ndetail\n\n# 第二章\n\nomega\n"
            )
            view._refresh_outline_now()
            check(view._outline is not None, "outline parsed")
            check([node.title for node in view._outline.nodes] ==
                  ["第一章", "第一节", "细节", "第二章"],
                  "outline hierarchy parsed from headings")
            check(view._outline.nodes[1].level == 2, "outline level from hashes")
            panel = view._outline_panel
            check(panel is not None, "outline panel exists")
            check(set(panel._rows) == {node.path for node in view._outline.nodes},
                  "the outline tree omits the implicit document root")
            check(len(panel._create_buttons) == len(view._outline.nodes),
                  "every outline node has a create button")
            check(panel._create_top_button.get_sensitive(),
                  "the header can create a top-level heading")
            check(view._outline_graph_button is not None
                  and not view._outline_graph_button.get_active(),
                  "outline graph view starts off")
            view._outline_graph_button.set_active(True)
            check(panel.graph_mode(), "graph view switches the outline body")
            layout = panel._graph.layout
            check(layout is not None
                  and len(layout.edges) == sum(
                      len(node.children) for node in view._outline.nodes
                  ),
                  "graph view renders the same parent/child edges")
            check(layout is not None
                  and {item.node.path for item in layout.nodes} ==
                  {node.path for node in view._outline.nodes},
                  "graph view uses the same nodes as the tree, without a file root")
            svg = panel._graph._svg(layout) if layout is not None else ""
            check('<circle class="dot"' in svg and '<rect class="box"' not in svg,
                  "graph nodes are small balls, not boxes")
            check(panel._graph.activate_node(0), "a graph node is clickable")
            check(view._outline_pending_jump is not None
                  and view._outline_pending_jump[1] == "第一章",
                  "clicking a graph node jumps to its heading")
            check(panel._current_path == view._outline.nodes[0].path,
                  "clicking a graph node syncs the tree selection")
            labels = [
                widget.get_label()
                for widget in _descendants(view)
                if isinstance(widget, Gtk.Button)
            ]
            check(not {"校验", "重新载入", "历史"} & set(labels),
                  "obsolete toolbar entries are gone")
            view._outline_button.set_active(True)
            check(not panel.graph_mode(), "outline mode switches the graph back to the tree")
            check(not view._outline_graph_button.get_active(),
                  "outline mode deactivates the graph view")
            if view._editor_expanded:
                view._toggle_editor_expanded()
            check(not view._editor_panel.get_visible(), "editor is collapsed for outline test")
            first = view._outline.nodes[0]
            hidden_cursor = view._source_buffer.get_property("cursor-position")
            view._jump_to_outline_node(first)
            check(not view._editor_panel.get_visible(),
                  "outline jump keeps a collapsed editor closed")
            check(not view._editor_expanded,
                  "outline jump does not expand the hidden editor")
            check(view._source_buffer.get_property("cursor-position") == hidden_cursor,
                  "outline jump does not move the hidden editor cursor")
            view._toggle_editor_expanded()
            check(view._editor_panel.get_visible(), "editor can still be expanded")
            view._jump_to_outline_node(first)
            check(view._source_buffer.get_property("cursor-position") == first.title_offset,
                  "outline jump places the cursor when the editor is open")

            second = view._outline.nodes[-1]
            view._outline_panel.set_current(second)
            before_create = view._source_buffer.get_text(
                view._source_buffer.get_start_iter(),
                view._source_buffer.get_end_iter(),
                True,
            )
            view._create_outline_node("sibling", second)
            after_create = view._source_buffer.get_text(
                view._source_buffer.get_start_iter(),
                view._source_buffer.get_end_iter(),
                True,
            )
            check(after_create != before_create and "新节点" in after_create,
                  "outline create inserts a heading")
            check(view._source_buffer.get_has_selection(), "outline create selects the new title")
            check([node.title for node in view._outline.nodes].count("新节点") == 1,
                  "outline create refreshes the tree")
            view._toggle_editor_expanded()
            check(not view._editor_panel.get_visible(),
                  "outline create leaves a collapsible editor")
            before_hidden_create = view._source_buffer.get_text(
                view._source_buffer.get_start_iter(),
                view._source_buffer.get_end_iter(),
                True,
            )
            view._create_outline_node("sibling", second)
            after_hidden_create = view._source_buffer.get_text(
                view._source_buffer.get_start_iter(),
                view._source_buffer.get_end_iter(),
                True,
            )
            check(after_hidden_create == before_hidden_create,
                  "outline create is a no-op while the editor is collapsed")
            check(not view._editor_expanded,
                  "outline create does not expand the hidden editor")
            before_plus = view._source_buffer.get_text(
                view._source_buffer.get_start_iter(),
                view._source_buffer.get_end_iter(),
                True,
            )
            panel._create_buttons[first.path].emit("clicked")
            after_plus = view._source_buffer.get_text(
                view._source_buffer.get_start_iter(),
                view._source_buffer.get_end_iter(),
                True,
            )
            check(view._editor_expanded,
                  "a per-node + expands the editor")
            check(after_plus != before_plus and "新节点" in after_plus,
                  "a per-node + creates a child heading")
            view._source_buffer.undo()
            check(view._source_buffer.get_text(
                view._source_buffer.get_start_iter(),
                view._source_buffer.get_end_iter(),
                True,
            ) == before_plus, "a per-node + can be undone")
            view._toggle_editor_expanded()

            view._tree_button.set_active(True)
            check(view._view_stack.get_visible_child_name() == "tree",
                  "tree mode switches the view stack")
            check(view._outline_panel.get_visible()
                  and view._outline_panel.graph_mode(),
                  "tree mode shows the outline graph")
            check(view._outline_graph_button.get_active(),
                  "tree mode keeps the graph active")
            check(not view._outline_button.get_active(),
                  "tree mode hides the plain outline tree")
            tree = view._tree_view
            check(tree is not None and not tree._list.get_visible(),
                  "tree mode replaces the block list with the graph")
            check(tree is not None, "tree view exists")
            check(tree is not None and not hasattr(tree._list, "_root_label"),
                  "block tree does not render a file root")
            check(tree is not None and len(tree._blocks()) >= 4,
                  "tree view derives blocks from headings")
            check(tree is not None and len(tree._compare_paths) == 1,
                  "tree view starts with one comparison column")
            check(tree is not None and len(tree._blocks()) >= 4,
                  "tree view derives blocks from headings")
            check(tree is not None
                  and len(tree._list._create_buttons) == len(tree._blocks()),
                  "every tree block has a create button")
            if tree is not None and panel is not None:
                before_paths = tuple(tree._compare_paths)
                before_selected = tree.selected_block()
                before_text = view._source_buffer.get_text(
                    view._source_buffer.get_start_iter(),
                    view._source_buffer.get_end_iter(),
                    True,
                )
                target = next(
                    (block for block in tree._blocks()
                     if block.path not in tree._compare_paths),
                    None,
                )
                if target is not None:
                    layout = panel._graph.layout
                    node_index = next(
                        (index for index, item in enumerate(layout.nodes)
                         if item.node.path == target.path),
                        None,
                    ) if layout is not None else None
                    check(node_index is not None,
                          "the graph contains the target block")
                    view._outline_pending_jump = None
                    if node_index is not None:
                        check(panel._graph.activate_node(node_index),
                              "a graph node can replace the current card")
                        check(tree.selected_block() is target,
                              "graph click selects the matching block")
                        check(target.path in tree._compare_paths,
                              "graph click replaces a comparison column")
                        check(len(tree._compare_paths) == len(before_paths),
                              "graph click does not append a column")
                        check(view._outline_pending_jump is None,
                              "tree graph clicks do not jump the hidden editor")
                        check(view._source_buffer.get_text(
                            view._source_buffer.get_start_iter(),
                            view._source_buffer.get_end_iter(),
                            True,
                        ) == before_text, "graph click leaves the document intact")
                        graph_page = panel._graph._page("<svg></svg>")
                        check('data-action="add"' in graph_page
                              and 'data-action="remove"' in graph_page
                              and 'data-action="delete"' in graph_page,
                              "the graph has a compact symbol context menu")
                        check('title="添加到对比栏"' in graph_page
                              and 'title="从对比栏移除"' in graph_page
                              and 'title="删除块及其子块…"' in graph_page,
                              "graph menu symbols carry hover descriptions")
                    tree._compare_paths = list(before_paths)
                    tree._select(before_selected)
            check(tree is not None and tree._list._create_top_button is not None,
                  "the tree has a top-level create button")
            if tree is not None:
                before_child = view._source_buffer.get_text(
                    view._source_buffer.get_start_iter(),
                    view._source_buffer.get_end_iter(),
                    True,
                )
                before_count = len(tree._blocks())
                tree._list._create_child(tree._blocks()[0])
                after_child = view._source_buffer.get_text(
                    view._source_buffer.get_start_iter(),
                    view._source_buffer.get_end_iter(),
                    True,
                )
                check(after_child != before_child and "新块" in after_child
                      and len(tree._blocks()) == before_count + 1,
                      "a tree block + creates a child block")
                check(tree._editing_path is not None,
                      "a new tree block opens its editor")
                tree.undo()
                check(view._source_buffer.get_text(
                    view._source_buffer.get_start_iter(),
                    view._source_buffer.get_end_iter(),
                    True,
                ) == before_child, "tree add child undo restores the document")
                tree._list._create_top()
                after_top = view._source_buffer.get_text(
                    view._source_buffer.get_start_iter(),
                    view._source_buffer.get_end_iter(),
                    True,
                )
                check(after_top != before_child and "新块" in after_top,
                      "the tree top-level + creates a block")
                tree.undo()
                check(view._source_buffer.get_text(
                    view._source_buffer.get_start_iter(),
                    view._source_buffer.get_end_iter(),
                    True,
                ) == before_child, "tree add top undo restores the document")
            if tree is not None and len(tree._blocks()) >= 2:
                tree._select(tree._blocks()[1])
                check(tree.selected_block() is tree._blocks()[1],
                      "tree view selects a block")
                before_card = tree._cards.get_first_child()
                before_paths = tuple(tree._compare_paths)
                tree._select_tree(tree._blocks()[0])
                check(tree._cards.get_first_child() is before_card,
                      "tree click does not rebuild comparison columns")
                check(tuple(tree._compare_paths) == before_paths,
                      "tree click does not replace comparison columns")
                check(tree.selected_block() is tree._blocks()[0],
                      "tree click selects the row without switching columns")
                tree.add_compare(tree._blocks()[2])
                check(len(tree._compare_paths) == 2,
                      "tree right-click add creates a second comparison column")
                check(isinstance(tree._cards.get_first_child(), Gtk.Paned),
                      "multiple comparison columns use resizable panes")
                before_remove = view._source_buffer.get_text(
                    view._source_buffer.get_start_iter(),
                    view._source_buffer.get_end_iter(),
                    True,
                )
                tree.remove_compare(tree._blocks()[2])
                check(len(tree._compare_paths) == 1,
                      "tree close button removes a comparison column")
                check(view._source_buffer.get_text(
                    view._source_buffer.get_start_iter(),
                    view._source_buffer.get_end_iter(),
                    True,
                ) == before_remove, "removing a comparison column leaves the document intact")

                first_top = tree._blocks()[0]
                last_top = tree._blocks()[-1]
                before_move = view._source_buffer.get_text(
                    view._source_buffer.get_start_iter(),
                    view._source_buffer.get_end_iter(),
                    True,
                )
                moved_ok = tree._move_block_before(last_top, first_top)
                moved = view._source_buffer.get_text(
                    view._source_buffer.get_start_iter(),
                    view._source_buffer.get_end_iter(),
                    True,
                )
                check(moved_ok and moved != before_move,
                      "dragging a block changes the document")
                tree.undo()
                check(view._source_buffer.get_text(
                    view._source_buffer.get_start_iter(),
                    view._source_buffer.get_end_iter(),
                    True,
                ) == before_move, "tree undo restores a dragged block")

                first = tree._blocks()[0]
                tree.add_compare(first)
                tree._begin_edit(first)
                editor_card = next(
                    (w for w in _descendants(tree._cards)
                     if isinstance(w, _BlockEditor)),
                    None,
                )
                check(isinstance(editor_card, _BlockEditor),
                      "tree edit opens a block editor")
                errors = tree._apply_block(first, "Tree edit", "tree body\n")
                check(errors == [], "tree block edit validates")
                edited = view._source_buffer.get_text(
                    view._source_buffer.get_start_iter(),
                    view._source_buffer.get_end_iter(),
                    True,
                )
                check("# Tree edit" in edited and "tree body" in edited,
                      "tree block edit applies to the document")
                check(tree._undo_button.get_visible(),
                      "tree undo is available after applying")
                tree.undo()
                restored = view._source_buffer.get_text(
                    view._source_buffer.get_start_iter(),
                    view._source_buffer.get_end_iter(),
                    True,
                )
                check("# Tree edit" not in restored,
                      "tree undo restores the previous document")
                leaf = tree._blocks()[-1]
                leaf_title = leaf.title
                tree._delete_block(leaf)
                after_delete = view._source_buffer.get_text(
                    view._source_buffer.get_start_iter(),
                    view._source_buffer.get_end_iter(),
                    True,
                )
                check(leaf_title not in after_delete,
                      "tree right-click delete removes the selected block")
                tree.undo()
                check(leaf_title in view._source_buffer.get_text(
                    view._source_buffer.get_start_iter(),
                    view._source_buffer.get_end_iter(),
                    True,
                ), "tree undo restores a deleted block")
            check(view._outline_panel.get_visible()
                  and view._outline_panel.graph_mode(),
                  "tree mode keeps the outline graph visible")
            check(view._outline_graph_button.get_active(),
                  "tree mode keeps the graph button active")
            check(not view._outline_button.get_active(),
                  "tree mode keeps the plain outline tree off")
            view._outline_graph_button.set_active(False)
            check(view._view_mode == "outline",
                  "turning the graph off exits Tree to the outline")
            check(not view._tree_button.get_active(),
                  "turning the graph off deactivates Tree")
            check(view._view_stack.get_visible_child_name() == "document",
                  "outline mode restores the document view")
            check(view._outline_panel.get_visible()
                  and not view._outline_panel.graph_mode(),
                  "outline mode restores the outline tree")
            check(view._tree_view is not None
                  and view._tree_view._list.get_visible(),
                  "outline mode restores the block list")
            view._outline_graph_button.set_active(True)
            check(view._view_mode == "graph",
                  "graph mode can follow the outline")
            check(view._view_stack.get_visible_child_name() == "document",
                  "graph mode shows the document view")
            check(view._outline_panel.get_visible()
                  and view._outline_panel.graph_mode(),
                  "graph mode shows the graph body")
            view._tree_button.set_active(True)
            check(view._view_mode == "tree",
                  "Tree can be entered from graph mode")
            check(view._outline_panel.get_visible()
                  and view._outline_panel.graph_mode(),
                  "Tree keeps the graph beside the cards")
            check(not view._tree_view._list.get_visible(),
                  "Tree hides the block list")
            view._tree_button.set_active(False)
            check(view._view_mode == "graph",
                  "turning Tree off returns to graph mode")
            check(view._view_stack.get_visible_child_name() == "document",
                  "graph mode restores the document view")
            check(view._tree_view._list.get_visible(),
                  "turning Tree off restores the block list")
            check(view._outline_graph_button.get_active(),
                  "graph mode remains active after Tree")
            view._outline_button.set_active(True)
            check(view._view_mode == "outline",
                  "outline mode exits graph mode")
            check(view._view_stack.get_visible_child_name() == "document",
                  "outline mode restores the document view")
            check(view._outline_panel.get_visible()
                  and not view._outline_panel.graph_mode(),
                  "outline mode restores the outline tree")
            check(not view._tree_button.get_active(),
                  "outline mode deactivates Tree")
            window._close_tab_now(window.tabs.index(tab))
            check(not window.tabs, "tab closed")

            busy_path = root / "busy.multae"
            busy_path.write_bytes(b"")
            window._open_multae(busy_path)
            busy_tab = next(
                t for t in window.tabs if t.get("multae_path") == str(busy_path.resolve())
            )
            busy_view = busy_tab["multae"]
            busy_view._begin_busy("正在读取测试媒体…")
            check(busy_view._busy, "busy state starts")
            check(busy_view._busy_overlay is not None and busy_view._busy_overlay.get_visible(),
                  "busy overlay visible")
            check(not busy_view._content.get_sensitive(), "tab content blocked while busy")
            busy_view._end_busy()
            check(not busy_view._busy, "busy state ends")
            check(busy_view._content.get_sensitive(), "tab content restored")

            large = root / "large.bin"
            large.write_bytes(b"x" * (600 * 1024))
            busy_view._append_gio_file(Gio.File.new_for_path(str(large)))
            check(busy_view._busy, "large media add starts loading")
            check(not busy_view._content.get_sensitive(), "large media add blocks tab")
            loop = GLib.MainLoop()

            def poll_busy() -> bool:
                if not busy_view._busy:
                    loop.quit()
                    return False
                return True

            GLib.timeout_add(20, poll_busy)
            GLib.timeout_add(5000, lambda: (loop.quit(), False)[1])
            loop.run()
            check(not busy_view._busy, "large media add finishes")
            check(any(item.title == "large.bin" for item in busy_view._pool.values()),
                  "large media added after worker")
            window._close_tab_now(window.tabs.index(busy_tab))

            quick = window.config.quick_opener_for("text/markdown", ".md")
            check((quick or {}).get("builtin") == "carpe", "md quick opener defaults to Carpe")
            quick = window.config.quick_opener_for("application/x-multae", ".multae")
            check((quick or {}).get("builtin") == "multae", "multae quick opener defaults to Multae")
            sample = root / "sample.md"
            sample.write_text("# sample\n", encoding="utf-8")
            entry = {"is_dir": False, "registered": False, "path": str(sample),
                     "name": sample.name, "mime": "text/markdown"}
            check(window._quick_target_for_entry(entry) == "carpe", "quick target resolved")
            window.open_entry(entry, False)
            check(any(t.get("editor_path") == str(sample.resolve()) for t in window.tabs),
                  "plain click opens Carpe")
            for index, tab in list(enumerate(window.tabs)):
                if tab.get("editor_path") == str(sample.resolve()):
                    window._close_tab_now(index)
                    break
            settings = window._settings_page()
            check(settings is not None, "settings page builds with quick openers")
            expanders = [
                child for child in _descendants(settings) if isinstance(child, Gtk.Expander)
            ]
            check(len(expanders) >= 7, "settings page has all section expanders")
            check(
                all(not expander.get_expanded() for expander in expanders),
                "settings sections start collapsed",
            )
            check(
                getattr(window, "_backup_button", None) is not None
                and window._backup_button.get_label() == "立即备份…",
                "settings page exposes local backup",
            )
            check(
                getattr(window, "_restore_button", None) is not None
                and window._restore_button.get_label() == "恢复备份…",
                "settings page exposes restore backup",
            )
            check(
                getattr(window, "_clear_library_button", None) is not None
                and window._clear_library_button.get_label() == "清空当前知识库…",
                "settings page exposes clear library",
            )
            window._confirm_clear_library()
            time.sleep(0.2)
            dialogs = [
                item
                for item in Gtk.Window.list_toplevels()
                if isinstance(item, Gtk.Window)
                and item.get_title() == "清空当前知识库"
            ]
            check(bool(dialogs), "clear library asks for typed confirmation")
            dialog = dialogs[0]
            entry = next(
                child for child in _descendants(dialog) if isinstance(child, Gtk.Entry)
            )
            confirm = next(
                child
                for child in _descendants(dialog)
                if isinstance(child, Gtk.Button) and child.get_label() == "备份并清空"
            )
            check(not confirm.get_sensitive(), "clear confirmation starts disabled")
            entry.set_text("清空知识库")
            check(confirm.get_sensitive(), "clear confirmation accepts the phrase")
            dialog.destroy()

            from category_app.editor import CarpeEditor
            sample_carpe = root / "carpe.md"
            sample_carpe.write_text("# carpe\n", encoding="utf-8")
            window._open_editor(sample_carpe)
            carpe_tab = next(
                t for t in window.tabs if t.get("editor_path") == str(sample_carpe.resolve())
            )
            carpe = carpe_tab["editor"]
            check(isinstance(carpe, CarpeEditor), "carpe editor class")
            check(not carpe.source_scroller.get_visible(), "carpe source starts collapsed")
            carpe._toggle_source()
            check(carpe.source_scroller.get_visible(), "carpe source expands")
            for index, tab in list(enumerate(window.tabs)):
                if tab.get("editor_path") == str(sample_carpe.resolve()):
                    window._close_tab_now(index)
                    break

            from category_app.tag_note import TagNoteEditor
            note = TagNoteEditor("note", lambda: None)
            check(note.scroller.get_max_content_height() == 30, "tag note source is one line")
            check(note.scroller.get_min_content_height() == 30, "tag note source min is one line")
            check(note.preview.get_size_request().height == 120, "tag note preview starts small")
            note._toggle_expanded()
            check(note.scroller.get_max_content_height() == 520, "tag note expands")
            note._set_preview_height(640)
            check(note.preview.get_size_request().height == 640, "tag note preview grows in page")
            note._toggle_expanded()
            check(note.scroller.get_max_content_height() == 30, "tag note collapses to one line")

            from category_app.markdown_render import render_body
            html = render_body(
                "before {{file:7}} after",
                file_refs={7: ("note.md", "text/markdown", 2048)},
            )
            check('class="category-file-card"' in html, "file ref renders card")
            check("note.md" in html and "2.0 KB" in html, "file ref metadata")
            missing = render_body("{{file:999}}")
            check("category-file-missing" in missing and "{{file:999}}" not in missing,
                  "missing file ref is not raw")

            # Large/video media stays on disk and is served over a local HTTP
            # endpoint (progressive 200 + range 206) rather than being
            # embedded as base64.
            lazy = root / "lazy-video.multae"
            video_bytes = b"VIDEO-SLICE-" + bytes(range(256)) * 4096
            write_v1_document(
                lazy,
                "before " + token_for_index(0) + " after\n",
                [MediaItem(data=video_bytes, mime="video/mp4", title="clip", role="cover")],
            )
            window._open_multae(lazy)
            lazy_tab = next(t for t in window.tabs if t.get("multae_path") == str(lazy.resolve()))
            lazy_view = lazy_tab["multae"]
            lazy_item = lazy_view._pool.get(1)
            check(lazy_item is not None and lazy_item.data is None, "video is lazy")
            check(lazy_item is not None and lazy_item.source is not None, "video has source slice")
            check(lazy_item is not None and lazy_item.size == len(video_bytes), "lazy size")
            lazy_html = lazy_view._render_text()
            check('data-multae-b64="' not in lazy_html, "lazy video has no base64 payload")
            check('src="http://127.0.0.1:' in lazy_html, "lazy video uses HTTP source")
            import urllib.request
            url = lazy_view._preview_media_url(1, "video/mp4")
            with urllib.request.urlopen(url, timeout=5) as response:
                check(response.status == 200, "stream endpoint returns 200")
                check(response.headers.get("Content-Length") == str(len(video_bytes)),
                      "stream endpoint advertises full length")
                check(response.read(64) == video_bytes[:64], "stream endpoint starts at byte 0")
            request = urllib.request.Request(url, headers={"Range": "bytes=0-99"})
            with urllib.request.urlopen(request, timeout=5) as response:
                check(response.status == 206, "range endpoint returns 206")
                check(response.headers.get("Content-Range") == f"bytes 0-99/{len(video_bytes)}",
                      "range endpoint content-range")
                check(response.read() == video_bytes[:100], "range endpoint bytes")

            # A ready proxy is served from the sibling /proxy/ route.  This
            # avoids running ffmpeg in the smoke test while still covering
            # the URL switch and range serving used by real large videos.
            proxy = root / "clip-720p.mp4"
            proxy.write_bytes(b"PROXY-VIDEO-DATA")
            lazy_item.proxy_path = proxy
            proxy_url = lazy_view._preview_media_url(1, "video/mp4")
            check("/proxy/" in proxy_url, "proxy URL selected")
            with urllib.request.urlopen(proxy_url, timeout=5) as response:
                check(response.status == 200, "proxy endpoint returns 200")
                check(response.read() == b"PROXY-VIDEO-DATA", "proxy endpoint bytes")
            proxy_req = urllib.request.Request(
                proxy_url, headers={"Range": "bytes=0-4"}
            )
            with urllib.request.urlopen(proxy_req, timeout=5) as response:
                check(response.status == 206, "proxy range returns 206")
                check(response.read() == b"PROXY", "proxy range bytes")
            check(
                "hevc_cuvid" in lazy_view._proxy_command(proxy, hardware=True)
                and "h264_nvenc" in lazy_view._proxy_command(proxy, hardware=True),
                "proxy hardware command",
            )
            check(
                "libx264" in lazy_view._proxy_command(proxy, hardware=False),
                "proxy software fallback",
            )
            lazy_item.proxy_path = None
            lazy_view._save_text()
            pump_until(lambda: not lazy_view._saving and not lazy_view._save_worker_active)
            with MultaeReader(lazy) as reader:
                check(reader.version == 2, "lazy video save version")
                check(reader.read_packet(2) == video_bytes, "lazy video save preserves bytes")
            window._close_tab_now(window.tabs.index(lazy_tab))

            async_file = root / "async-save.multae"
            bulk = b"B" * (2 * 1024 * 1024)
            write_v1_document(
                async_file,
                "bulk " + token_for_index(0) + "\n",
                [MediaItem(data=bulk, mime="application/octet-stream", title="bulk", role="attachment")],
            )
            window._open_multae(async_file)
            async_tab = next(t for t in window.tabs if t.get("multae_path") == str(async_file.resolve()))
            async_view = async_tab["multae"]
            async_view._save_text()
            check(async_view._saving and async_view._busy,
                  "large save enters busy state")
            check(async_view._busy_overlay is not None and async_view._busy_overlay.get_visible(),
                  "large save shows tab overlay")
            check(not async_view._content.get_sensitive(),
                  "large save blocks tab content")
            check(pump_until(lambda: not async_view._saving and not async_view._save_worker_active),
                  "large save finishes")
            with MultaeReader(async_file) as reader:
                check(reader.version == 2, "async save version")
                check(reader.read_packet(2) == bulk, "async save preserves bytes")
            window._close_tab_now(window.tabs.index(async_tab))

            history_file = root / "history.multae"
            write_v1_document(
                history_file,
                "old " + token_for_index(0) + "\n",
                [MediaItem(data=PNG, mime="image/png", title="old", role="cover")],
            )
            window._open_multae(history_file)
            history_tab = next(
                t for t in window.tabs
                if t.get("multae_path") == str(history_file.resolve())
            )
            history_view = history_tab["multae"]
            history_view._save_text()
            history_view._source_buffer.set_text("new " + token_for_index(0) + "\n")
            history_view._save_text()
            history_versions = window.history.file_versions(history_file)
            check(bool(history_versions), "multae save creates history snapshot")
            check(not hasattr(history_view, "_history_button"),
                  "history entry is removed")
            check(not hasattr(history_view, "_history_popover"),
                  "history popover is removed")
            if history_versions:
                restored = None
                for item in history_versions:
                    try:
                        snap_path = window.history.file_snapshot_path(history_file, item["name"])
                        with MultaeReader(snap_path) as reader:
                            if b"old " in reader.read_packet(1):
                                restored = item
                                break
                    except Exception:
                        continue
                check(restored is not None, "history contains previous body")
                if restored is not None:
                    history_view._restore_history_version(restored)
                    text = history_view._source_buffer.get_text(
                        history_view._source_buffer.get_start_iter(),
                        history_view._source_buffer.get_end_iter(),
                        True,
                    )
                    check("old " in text, "restore brings back old body")
                    check(history_view.reader is not None and len(history_view.reader.packets) == 2,
                          "restore keeps media packet")
            window._close_tab_now(window.tabs.index(history_tab))

            fail_file = root / "snapshot-fail.multae"
            write_v1_document(
                fail_file,
                "before " + token_for_index(0) + "\n",
                [MediaItem(data=PNG, mime="image/png", title="before", role="cover")],
            )
            window._open_multae(fail_file)
            fail_tab = next(
                t for t in window.tabs
                if t.get("multae_path") == str(fail_file.resolve())
            )
            fail_view = fail_tab["multae"]
            original_snapshot = window.history.snapshot_file
            prompts = []
            old_confirm = window._confirm
            window.history.snapshot_file = lambda *_a, **_k: (_raise(OSError("no history")))
            window._confirm = lambda title, message, on_yes, yes="删除": prompts.append((title, message, on_yes, yes))
            try:
                fail_view._source_buffer.set_text("after " + token_for_index(0) + "\n")
                fail_view._save_text()
            finally:
                window.history.snapshot_file = original_snapshot
                window._confirm = old_confirm
            check(bool(prompts) and "快照" in prompts[0][0],
                  "snapshot failure asks before saving")
            with MultaeReader(fail_file) as reader:
                check(b"before " in reader.read_packet(1),
                      "cancelled snapshot warning leaves file intact")
            window._close_tab_now(window.tabs.index(fail_tab))

            guard_file = root / "guard-save.multae"
            write_v1_document(
                guard_file,
                "keep " + token_for_index(0) + "\n",
                [MediaItem(data=bulk, mime="application/octet-stream", title="keep", role="attachment")],
            )
            window._open_multae(guard_file)
            guard_tab = next(t for t in window.tabs if t.get("multae_path") == str(guard_file.resolve()))
            guard_view = guard_tab["multae"]
            prompts = []
            old_confirm = window._confirm
            window._confirm = lambda title, message, on_yes, yes="删除": prompts.append((title, message, on_yes, yes))
            try:
                guard_view._source_buffer.set_text("")
                guard_view._save_text()
            finally:
                window._confirm = old_confirm
            check(bool(prompts), "empty rewrite asks for confirmation")
            check(prompts and "MB" in prompts[0][1], "shrink prompt explains sizes")
            with MultaeReader(guard_file) as reader:
                check(reader.version == 2 and len(reader.packets) >= 2,
                      "cancelled empty rewrite leaves file intact")
            window._close_tab_now(window.tabs.index(guard_tab))

            # Search result chips carry a right-click menu.  Build both kinds
            # without clicking anything (the actions would mutate the DB).
            menu_host = Gtk.Window()
            menu_host.set_default_size(240, 120)
            menu_box = Gtk.Box()
            anchor = Gtk.Button(label="anchor")
            menu_box.append(anchor)
            menu_host.set_child(menu_box)
            menu_host.present()

            def menu_labels(popover) -> list[str]:
                found: list[str] = []

                def walk(widget) -> None:
                    if isinstance(widget, Gtk.Button):
                        found.append(widget.get_label() or "")
                    child = widget.get_first_child()
                    while child is not None:
                        walk(child)
                        child = child.get_next_sibling()

                child = popover.get_child()
                if child is not None:
                    walk(child)
                return found

            window._show_result_menu(anchor, "file", 1, "demo.txt")
            file_menu = window._search_result_popover
            check(file_menu is not None, "file result menu opens")
            file_labels = menu_labels(file_menu)
            check("添加到虚目录列表…" in file_labels, "file menu can add to virtual dir")
            check("移除标签…" in file_labels, "file menu can remove a tag")
            window._forget_search_result_popover(file_menu)

            window._show_result_menu(anchor, "tag", 1, "demo")
            tag_menu = window._search_result_popover
            check(tag_menu is not None, "tag result menu opens")
            tag_labels = menu_labels(tag_menu)
            check("添加到虚目录列表" in tag_labels, "tag menu can add virtual root")
            check("删除标签…" in tag_labels, "tag menu can delete tag")
            window._forget_search_result_popover(tag_menu)
            menu_host.destroy()
        except Exception:
            import traceback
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
