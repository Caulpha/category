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
gi.require_version("WebKit", "6.0")
from gi.repository import Gdk, Gio, GLib, Gtk, WebKit  # noqa: E402

from category_app.app import App  # noqa: E402
from category_app.plugin_api import PageSpec  # noqa: E402
from category_app.multae_tree_view import _BlockEditor  # noqa: E402
from category_app.page_side import PageSide  # noqa: E402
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
    tree_save_file = root / "tree-save.multae"
    write_v1_document(tree_save_file, "# Original\n\nbody\n", [])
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

            check(window.add_button.get_visible(),
                  "the add menu stays visible in the directory page")
            add_menu_labels = [
                widget.get_label()
                for widget in _descendants(window.add_button.get_popover())
                if isinstance(widget, Gtk.Button) and widget.get_label()
            ]
            check("加入文件…" in add_menu_labels,
                  "the add menu offers joining a file")
            check("导入…" in add_menu_labels,
                  "the add menu offers importing a PDF")
            window._switch_left("search")
            check(window.add_button.get_visible(),
                  "the add menu stays visible in the search page")
            saved_search_nodes = window.search.nodes
            window.search.nodes = [
                {"id": "harness-tree", "query": "harness tree", "children": []}
            ]
            window._render_search_tree()
            window._enter_tree_batch_mode()
            check(window.tree_select_all.get_sensitive(),
                  "tree select-all is sensitive after entering batch mode")
            check(window.tree_batch.order == ["harness-tree"],
                  "tree batch order is rebuilt before enabling select-all")
            window._exit_tree_batch_mode(message=None)
            window.search.nodes = saved_search_nodes
            window._render_search_tree()
            window._switch_left("dir")

            window._plugin_manager.pages.add(
                PageSpec(
                    "harness.page",
                    "harness",
                    "插件探针",
                    lambda _ctx: Gtk.Label(label="plugin probe"),
                )
            )
            window.refresh_plugin_pages()
            plugin_labels = [
                widget.get_text()
                for widget in _descendants(window.plugin_page_list)
                if isinstance(widget, Gtk.Label)
            ]
            check("插件探针" in plugin_labels,
                  "the plugin page lists installed plugin pages")
            check(
                any(
                    isinstance(widget, Gtk.Button) and widget.get_label() == "打开"
                    for widget in _descendants(window.plugin_page_list)
                ),
                "the plugin page offers an open button",
            )
            window.btn_plugin.set_active(True)
            check(window.left_stack.get_visible_child_name() == "plugin",
                  "the plugin icon switches to the plugin page")
            check("已安装" in window.plugin_page_status.get_text(),
                  "the plugin page reports installed pages")
            window._switch_left("dir")
            window.btn_dir.set_active(True)

            graph_calls: list[dict] = []
            old_graph_activate = window.graph_view._on_activate
            old_graph_data = dict(window.graph_view._node_data)
            window.graph_view._on_activate = graph_calls.append
            window.graph_view._node_data = {
                "probe": {"kind": "file", "file_id": 7, "label": "probe"}
            }

            class _GraphValue:
                def to_string(self):
                    return '{"key": "probe"}'

            window.graph_view._on_node_message(None, _GraphValue())
            check(graph_calls == [{"kind": "file", "file_id": 7, "label": "probe"}],
                  "graph node messages activate the node")
            window.graph_view._node_data = {}
            window.graph_view._on_node_message(None, _GraphValue())
            check(len(graph_calls) == 1,
                  "unknown graph nodes are ignored")
            window.graph_view._on_activate = old_graph_activate
            window.graph_view._node_data = old_graph_data

            def _icon_names(widget):
                names = []
                for child in _descendants(widget):
                    if isinstance(child, Gtk.Image):
                        name = child.get_icon_name()
                        if name:
                            names.append(name)
                return names

            graph_root_entry = {
                "name": "root-tag",
                "path": "",
                "is_dir": True,
                "kind": "gtag",
                "tag_id": 1,
                "path_key": "g1",
                "has_children": True,
                "registered": False,
                "file_id": None,
                "mime": None,
                "tag_count": 0,
            }
            graph_root_icons = _icon_names(window._row(graph_root_entry, 0, False))
            check("network-workgroup-symbolic" in graph_root_icons,
                  "the graph root uses the relation-hub icon")
            check("pan-end-symbolic" in graph_root_icons,
                  "the collapsed graph root has an expander")

            graph_node_entry = {
                "name": "node",
                "path": "/tmp/node",
                "is_dir": True,
                "kind": "gdir",
                "tag_id": 1,
                "file_id": 2,
                "path_key": "g1:2",
                "has_children": True,
                "registered": True,
                "mime": "text/plain",
                "tag_count": 0,
            }
            graph_node_icons = _icon_names(window._row(graph_node_entry, 1, True))
            check("media-record-symbolic" in graph_node_icons,
                  "graph file nodes use the dot icon")
            check("pan-down-symbolic" in graph_node_icons,
                  "the expanded graph node has an expander")

            graph_leaf_entry = dict(graph_node_entry)
            graph_leaf_entry.update(
                file_id=3,
                path_key="g1:3",
                has_children=False,
            )
            graph_leaf_icons = _icon_names(window._row(graph_leaf_entry, 1, False))
            check("media-record-symbolic" in graph_leaf_icons,
                  "graph leaves keep the dot icon")
            check("pan-end-symbolic" not in graph_leaf_icons
                  and "pan-down-symbolic" not in graph_leaf_icons,
                  "graph leaves have no expander")

            graph_repeat_entry = dict(graph_node_entry)
            graph_repeat_entry.update(repeat=True)
            graph_repeat_icons = _icon_names(window._row(graph_repeat_entry, 1, False))
            check(graph_repeat_icons.count("media-record-symbolic") == 2,
                  "repeat graph nodes use two offset dots")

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
            check(any(
                isinstance(widget, Gtk.Button)
                and widget.get_label() == "创建"
                for widget in _descendants(detail_probe)
            ), "the detail pane can create a tag from the input")

            window._import_dialog()
            check(window._import_window is not None, "the import dialog opens")
            check(window._import_template.get_model().get_n_items() == 2,
                  "the import dialog offers PDF templates")
            window._import_source.set_text("/tmp/import-sample.pdf")
            check(window._import_output.get_text() == "import-sample.multae",
                  "the import dialog derives the output name")
            window._import_window.close()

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
            old_file_page_side = window._file_page_side
            old_error = window._error
            errors: list[str] = []
            detail_side = PageSide("file:101", lambda: Gtk.Label(label="detail"))
            window._file_page_side = lambda _file_id: detail_side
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
                check(self_multae_tab.get("side") is detail_side,
                      "Multae tabs carry the registered file's detail side")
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
                window._file_page_side = old_file_page_side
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
            check(view._preview_button is not None
                  and view._preview_button.get_label() == "收起预览",
                  "preview collapse button starts visible")
            check(view._save_button is not None and view._save_button.get_visible(),
                  "save button stays in toolbar")
            check(window._on_app_shortcut(
                None, Gdk.KEY_q, 0, Gdk.ModifierType.CONTROL_MASK
            ), "Ctrl+Q handles the current multae preview")
            check(not view._preview_panel.get_visible(),
                  "Ctrl+Q collapses the multae preview")
            check(view._editor_panel.get_visible(),
                  "Ctrl+Q keeps the multae editor available")
            check(window._on_app_shortcut(
                None, Gdk.KEY_q, 0, Gdk.ModifierType.CONTROL_MASK
            ), "Ctrl+Q restores the current multae preview")
            check(view._preview_panel.get_visible(),
                  "Ctrl+Q expands the multae preview again")
            view._expand_button.emit("clicked")
            check(not view._editor_panel.get_visible(),
                  "Ctrl+Q check leaves the multae editor collapsed")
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
            check(not view._outline_panel.get_visible(),
                  "Tree hides the outline sidebar")
            check(not view._outline_button.get_active(),
                  "Tree deactivates the plain outline tree")
            check(view._tree_button.get_active(),
                  "Tree button is active")
            check(view._tree_view is not None
                  and view._tree_view._list.get_visible(),
                  "Tree shows the block list")
            check(not view._expand_button.get_sensitive(),
                  "Tree disables the editor expand button")
            check(not view._preview_button.get_sensitive(),
                  "Tree disables the preview collapse button")
            view._outline_button.set_active(True)
            check(view._view_stack.get_visible_child_name() == "document",
                  "outline mode restores the document view")
            check(view._outline_panel.get_visible(),
                  "outline mode restores the outline sidebar")
            check(not view._tree_button.get_active(),
                  "outline mode deactivates Tree")
            check(view._tree_view is not None
                  and view._tree_view._list.get_visible(),
                  "outline mode keeps the block list available")
            check(view._expand_button.get_sensitive(),
                  "outline mode enables the editor expand button")
            check(view._preview_button.get_sensitive(),
                  "outline mode enables the preview collapse button")
            view._expand_button.emit("clicked")
            check(view._editor_panel.get_visible(),
                  "editor expands beside preview")
            check(view._editor_expanded, "editor expand state recorded")
            check(view._preview_panel.get_visible(),
                  "preview remains visible while editing")
            check(view._expand_button.get_label() == "收起编辑",
                  "expand button switches label")
            view._preview_button.emit("clicked")
            check(not view._preview_panel.get_visible(),
                  "preview folds away")
            check(view._editor_panel.get_visible(),
                  "editor remains after collapsing preview")
            check(view._preview_button.get_label() == "展开预览",
                  "preview button switches label")
            view._preview_button.emit("clicked")
            check(view._preview_panel.get_visible(),
                  "preview expands again")
            check(view._editor_panel.get_visible(),
                  "editor remains beside restored preview")
            check(view._preview_button.get_label() == "收起预览",
                  "preview button restores label")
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
            check(not hasattr(view, "_outline_graph_button"),
                  "the outline graph button is gone")
            check(not hasattr(panel, "_graph"),
                  "the outline panel has no graph body")
            labels = [
                widget.get_label()
                for widget in _descendants(view)
                if isinstance(widget, Gtk.Button)
            ]
            check(not {"校验", "重新载入", "历史"} & set(labels),
                  "obsolete toolbar entries are gone")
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
            check(not view._outline_panel.get_visible(),
                  "tree mode hides the outline sidebar")
            check(not view._outline_button.get_active(),
                  "tree mode deactivates the outline tree")
            tree = view._tree_view
            check(tree is not None and tree._list.get_visible(),
                  "tree mode shows the block list")
            check(tree is not None, "tree view exists")
            check(tree is not None and not hasattr(tree._list, "_root_label"),
                  "block tree does not render a file root")
            check(tree is not None and len(tree._blocks()) >= 4,
                  "tree view derives blocks from headings")
            check(tree is not None and len(tree._compare_paths) == 1,
                  "tree view starts with one comparison column")
            if tree is not None:
                selected = tree.selected_block()
                card = tree._card_widgets.get(selected.path) if selected else None
                check(card is not None, "the selected comparison card exists")
                if selected is not None:
                    tree._select_card(selected)
                    check(tree._card_widgets.get(selected.path) is card,
                          "clicking a comparison card does not reload it")
            check(tree is not None and len(tree._blocks()) >= 4,
                  "tree view derives blocks from headings")
            check(tree is not None
                  and len(tree._list._create_buttons) == len(tree._blocks()),
                  "every tree block has a create button")
            check(tree is not None and len(tree._compare_paths) == 1,
                  "tree view keeps one comparison column")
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
            if tree is not None and len(tree._blocks()) >= 4:
                blocks = list(tree._blocks())
                first, second, third, fourth = blocks[:4]
                tree._select_tree(second)
                check(tree.selected_block() is second,
                      "tree view selects a block")
                card = tree._card_widgets[second.path]
                card_views = [
                    child for child in _descendants(card)
                    if isinstance(child, WebKit.WebView)
                ]
                check(bool(card_views) and
                      card_views[0].get_context() is view._web_context,
                      "tree cards share the preview media context")
                check(tuple(tree._compare_paths) == (second.path,),
                      "tree click replaces the current comparison column")
                tree.add_compare(third)
                check(tuple(tree._compare_paths) == (second.path, third.path),
                      "tree right-click add creates a second comparison column")
                check(isinstance(tree._cards.get_first_child(), Gtk.Paned),
                      "multiple comparison columns use resizable panes")
                tree._select_card(second)
                check(tree._browse_index == 0,
                      "clicking a card makes its column current")
                check(tree._title.get_text() == "2 个对比栏 · 当前 #1",
                      "the comparison header names the current column")
                tree._select_tree(fourth)
                check(tuple(tree._compare_paths) == (fourth.path, third.path),
                      "tree click replaces only the current comparison column")
                check(tree.selected_block() is fourth,
                      "the replaced block becomes the current browse block")
                check(tree._title.get_text() == "2 个对比栏 · 当前 #1",
                      "replacing a column keeps it current")
                before_existing = tree._card_widgets[third.path]
                tree._select_tree(third)
                check(tree._browse_index == 1,
                      "clicking a displayed block makes its column current")
                check(tree._title.get_text() == "2 个对比栏 · 当前 #2",
                      "clicking a displayed block moves the current marker")
                check(tuple(tree._compare_paths) == (fourth.path, third.path),
                      "clicking a displayed block does not duplicate a column")
                check(tree._card_widgets[third.path] is before_existing,
                      "clicking a displayed block does not reload its card")
                before_remove = view._source_buffer.get_text(
                    view._source_buffer.get_start_iter(),
                    view._source_buffer.get_end_iter(),
                    True,
                )
                tree.remove_compare(third)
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
            check(not view._outline_panel.get_visible(),
                  "tree mode keeps the outline sidebar hidden")
            check(view._tree_button.get_active(),
                  "tree mode keeps the Tree button active")
            check(not view._outline_button.get_active(),
                  "tree mode keeps the plain outline tree off")
            check(view._tree_view is not None
                  and view._tree_view._list.get_visible(),
                  "tree mode keeps the block list visible")
            view._tree_button.set_active(False)
            check(view._view_mode == "outline",
                  "turning Tree off returns to outline mode")
            check(not view._tree_button.get_active(),
                  "turning Tree off deactivates Tree")
            check(view._view_stack.get_visible_child_name() == "document",
                  "outline mode restores the document view")
            check(view._outline_panel.get_visible(),
                  "outline mode restores the outline tree")
            check(view._tree_view is not None
                  and view._tree_view._list.get_visible(),
                  "outline mode keeps the block list available")
            window._close_tab_now(window.tabs.index(tab))
            check(not window.tabs, "tab closed")

            window._open_multae(tree_save_file)
            tree_save_tab = next(
                t for t in window.tabs
                if t.get("multae_path") == str(tree_save_file.resolve())
            )
            tree_save_view = tree_save_tab["multae"]
            tree_save_view._tree_button.set_active(True)
            tree_save_tree = tree_save_view._tree_view
            check(tree_save_tree is not None,
                  "tree save fixture opens in tree mode")
            if tree_save_tree is not None:
                tree_save_block = tree_save_tree._blocks()[0]
                tree_save_tree._begin_edit(tree_save_block)
                tree_save_editor = tree_save_tree._editor
                check(isinstance(tree_save_editor, _BlockEditor),
                      "tree save fixture opens its block editor")
                if isinstance(tree_save_editor, _BlockEditor):
                    tree_save_editor._title.set_text("Saved from toolbar")
                    tree_save_editor._body.get_buffer().set_text("saved body\n")
                    before_save = tree_save_file.read_bytes()
                    tree_save_view._save_text()
                    check(tree_save_file.read_bytes() != before_save,
                          "save writes an unapplied tree block to disk")
                    check(tree_save_tree._editing_path == tree_save_block.path,
                          "save keeps the tree block editor open")
                    check(tree_save_tree._editor is tree_save_editor,
                          "save keeps the same tree editor instance")
                    with MultaeReader(tree_save_file) as reader:
                        saved_tree_text = reader._v1_text
                    check("# Saved from toolbar" in saved_tree_text
                          and "saved body" in saved_tree_text,
                          "saved tree block reaches the multae body")
                    before_invalid = tree_save_file.read_bytes()
                    tree_save_editor._body.get_buffer().set_text("## conflict\n")
                    tree_save_view._save_text()
                    check(tree_save_file.read_bytes() == before_invalid,
                          "invalid pending tree block cancels the save")
                    check(tree_save_editor._error.get_visible(),
                          "invalid pending tree block shows its error")
                    check(tree_save_tree._editing_path == tree_save_block.path,
                          "invalid save keeps the tree editor open")
            window._close_tab_now(window.tabs.index(tree_save_tab))
            check(not window.tabs, "tree save tab closed")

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
            for expander in expanders:
                expander.set_expanded(True)
            settings_labels = {
                child.get_text()
                for child in _descendants(settings)
                if isinstance(child, Gtk.Label)
            }
            check("收起/展开预览" in settings_labels,
                  "settings exposes the preview shortcut")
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
            check(carpe.preview_scroller.get_visible(), "carpe preview starts visible")
            check(carpe.preview_button.get_label() == "收起预览",
                  "carpe preview collapse button starts visible")
            check(window._on_app_shortcut(
                None, Gdk.KEY_q, 0, Gdk.ModifierType.CONTROL_MASK
            ), "Ctrl+Q handles the current carpe preview")
            check(not carpe.preview_scroller.get_visible(),
                  "Ctrl+Q collapses the carpe preview")
            check(carpe.source_scroller.get_visible(),
                  "Ctrl+Q keeps carpe source available")
            check(window._on_app_shortcut(
                None, Gdk.KEY_q, 0, Gdk.ModifierType.CONTROL_MASK
            ), "Ctrl+Q restores the current carpe preview")
            check(carpe.preview_scroller.get_visible(),
                  "Ctrl+Q expands the carpe preview again")
            carpe._toggle_preview()
            check(not carpe.preview_scroller.get_visible(), "carpe preview collapses")
            check(carpe.source_scroller.get_visible(),
                  "carpe source appears when preview is collapsed")
            check(carpe.preview_button.get_label() == "展开预览",
                  "carpe preview button switches label")
            carpe._toggle_source()
            check(not carpe.source_scroller.get_visible(),
                  "carpe source collapses back to reading")
            check(carpe.preview_scroller.get_visible(),
                  "carpe preview returns when source is collapsed")
            carpe._toggle_source()
            check(carpe.source_scroller.get_visible(), "carpe source expands")
            check(carpe.preview_scroller.get_visible(),
                  "carpe preview remains beside expanded source")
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

            # Detail edge rows expose an add button and a right-click menu.
            edge_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            window._append_edges(
                edge_box,
                "出边",
                [{"rel": 3, "rel_name": "demo", "other_id": 42,
                  "other_name": "other"}],
                "file",
                self_id=1,
                self_name="self",
                outgoing=True,
                on_add=lambda: None,
            )
            edge_widgets = list(_descendants(edge_box))
            add_buttons = [
                widget for widget in edge_widgets
                if isinstance(widget, Gtk.Button)
                and widget.get_icon_name() == "list-add-symbolic"
            ]
            check(bool(add_buttons), "detail edge sections expose an add button")
            edge_buttons = [
                widget for widget in edge_widgets
                if isinstance(widget, Gtk.Button)
                and isinstance(widget.get_child(), Gtk.Box)
            ]
            check(
                any(
                    any(
                        isinstance(controller, Gtk.GestureClick)
                        and controller.get_button() == 3
                        for controller in button.observe_controllers()
                    )
                    for button in edge_buttons
                ),
                "detail edge rows carry a right-click menu",
            )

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
