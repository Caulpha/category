"""应用自检 harness，从 ``app.py`` 拆出。

它驱动一个已启动的 :class:`~category_app.app.App` 窗口，覆盖主要交互和
数据库路径；运行方式仍是 ``category --selftest``。这里只放测试编排，
不承载应用启动或窗口职责。
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("GtkSource", "5")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from . import actions, config as cfg, db, search_results, service  # noqa: E402
from .command_palette import CommandPalette  # noqa: E402
from .commands import Command  # noqa: E402
from .plugin_api import PageSpec  # noqa: E402


class AppSelfTestMixin:
    """The ``--selftest`` entry point for :class:`App`."""

    def _selftest(self) -> bool:
        GLib.timeout_add(20000, self.quit)
        assert self.window is not None
        w = self.window
        w.refresh()
        try:
            w._pick_file(Gtk.Entry())
            raise AssertionError("空输入应拒绝")
        except actions.ActionError:
            pass
        dlg = w._add_dialog("relation", 1)
        assert dlg is not None
        dlg.close()
        with tempfile.TemporaryDirectory() as opener_tmp:
            test_config = cfg.Config(Path(opener_tmp) / "config.json")
            assert test_config.opener_for("text/markdown", ".md") is None
            test_config.set_opener("md", "code")
            assert (test_config.opener_for("text/markdown", ".md") or {}).get("command") == "code"
            test_config.remove_opener("md")
            test_config.add_opener("md", "true")
            test_config.add_opener("md", "false")
            assert [x["command"] for x in test_config.openers_for("text/markdown", ".md")] == ["true", "false"]
            test_config.move_opener(0, 1)
            assert [x["command"] for x in test_config.openers_for("text/markdown", ".md")] == ["false", "true"]
            indices = [i for i, x in enumerate(test_config.data["openers"]) if x["mime"] == "md"]
            assert w._reorder_opener_drop(test_config, "md", indices[1], indices[0], False)
            assert [x["command"] for x in test_config.openers_for("text/markdown", ".md")] == ["true", "false"]
            test_config.add_opener_group("empty-test")
            assert "empty-test" in test_config.opener_keys()
            test_config.remove_opener("md")
            assert "md" in test_config.opener_keys()
        try:
            cfg.normalize_opener_key("bad key")
            raise AssertionError("非法 opener 键应被拒绝")
        except ValueError:
            pass
        assert w.tb_left.get_visible(), "标题栏左段应显示"
        w._show_left(False)
        assert not w.tb_left.get_visible(), "标题栏左段应随左栏收起"
        w._show_left(True)
        assert w.tb_left.get_visible(), "标题栏左段应随左栏展开"
        merged_tags = search_results.merge_tag_entries(
            [{"tag_id": 1, "tag_name": "x"}],
            [{"tag_id": 1, "tag_name": "x"}],
            [{"id": 1, "score": 0.4}],
            [{"id": 1, "score": 0.6}],
            {1: "x"},
        )
        assert len(merged_tags) == 1, "同一标签应合并为一条结果"
        assert merged_tags[1]["badges"] == [
            "名称匹配", "备注匹配", "名称语义匹配 40.0%", "备注语义匹配 60.0%"
        ], merged_tags[1]["badges"]
        merged_files = search_results.merge_file_entries(
            [{"file_id": 2, "original_name": "a.md", "rel_path": "a.md"}],
            [{"id": 2, "text": "a.md", "score": 0.5}],
        )
        assert len(merged_files) == 1, "同一文件应合并为一条结果"
        assert merged_files[2]["badges"] == ["匹配", "语义匹配 50.0%"], merged_files[2]["badges"]
        sample_basic = {
            "files": [
                {"file_id": 1, "original_name": "a.md", "rel_path": "a.md"},
                {"file_id": 2, "original_name": "b.md", "rel_path": "b.md"},
            ],
            "tags_name": [],
            "tags_info": [],
        }
        def find_expanders(widget):
            found = []
            child = widget.get_first_child()
            while child is not None:
                if isinstance(child, Gtk.Expander):
                    found.append(child)
                found.extend(find_expanders(child))
                child = child.get_next_sibling()
            return found

        w._render_search_results(sample_basic, [], [], [])
        expanders = find_expanders(w.stack.get_visible_child())
        assert len(expanders) >= 2, "搜索结果应有可展分区"
        files_exp, tags_exp = expanders[0], expanders[1]
        assert files_exp.get_expanded(), "有结果的分区应默认展开"
        assert not tags_exp.get_expanded(), "空分区应默认收起"
        files_exp.set_expanded(False)
        w._render_search_results(sample_basic, [], [], [])
        expanders = find_expanders(w.stack.get_visible_child())
        assert not expanders[0].get_expanded(), "收起状态应在重绘后保留"
        def find_buttons(widget):
            found = []
            child = widget.get_first_child()
            while child is not None:
                if isinstance(child, Gtk.Button):
                    found.append(child)
                found.extend(find_buttons(child))
                child = child.get_next_sibling()
            return found

        assert w._batch_items["files"][0][0] == 1, "搜索结果应记录批量文件项"
        batch_labels = [
            button.get_label()
            for button in find_buttons(w.stack.get_visible_child())
            if button.get_label()
        ]
        assert w._result_batch_bar.toggle.get_label() == "批量删除", "搜索结果应提供批量删除入口"
        assert w._result_batch_bar.actions["relations"].get_label() == "删除关系", "搜索结果应提供批量删除关系"
        assert w._result_batch_bar.actions["files"].get_label() == "删除文件", "搜索结果应提供批量删除文件"
        assert w._result_batch_bar.actions["tags"].get_label() == "删除标签", "搜索结果应提供批量删除标签"
        assert w._result_batch_bar.toggle.get_visible(), "批量删除入口初始应显示"
        assert not w._result_batch_bar.actions["files"].get_visible(), "批量操作初始应隐藏"
        w._enter_result_batch_mode()
        assert w.result_batch.mode, "没有进入搜索结果批量删除模式"
        assert w._result_batch_bar.actions["files"].get_visible(), "进入后应显示批量操作"
        assert w._result_batch_bar.select_all.get_visible(), "批量模式应显示全选按钮"
        assert w._result_batch_bar.select_all.get_label() == "全选"
        w._result_batch_bar.select_all.emit("clicked")
        assert set(w.result_batch.order) == w.result_batch.selected, "全选没有选中全部结果"
        assert w._result_batch_bar.select_all.get_label() == "取消全选"
        assert w._result_batch_bar.actions["files"].get_sensitive()
        w._result_batch_bar.select_all.emit("clicked")
        assert not w.result_batch.selected, "取消全选没有清空选择"
        assert w._result_batch_bar.select_all.get_label() == "全选"
        assert not w._result_batch_bar.actions["files"].get_sensitive()
        file_key = next(iter(w._result_chip_buttons))
        file_button = w._result_chip_buttons[file_key]
        file_button.emit("clicked")
        assert file_key in w.result_batch.selected, "点击结果条目没有选中"
        assert file_button.has_css_class("batch-selected"), "选中的结果条目没有高亮"
        assert w._result_batch_bar.actions["files"].get_label() == "删除文件 (1)"
        assert w._result_batch_bar.actions["tags"].get_sensitive() is False
        assert len(w.result_batch.order) >= 2, "拖动范围需要至少两个结果"
        w._batch_drag_anchor = w.result_batch.order[0]
        w._batch_drag_base = set()
        w._apply_batch_range("result", w.result_batch.order[1])
        assert w.result_batch.order[0] in w.result_batch.selected
        assert w.result_batch.order[1] in w.result_batch.selected, "拖动范围没有选中相邻结果"
        assert w._on_app_shortcut(w._shortcut_controller, Gdk.KEY_Escape, 0, 0)
        assert not w.result_batch.mode, "Esc 没有退出搜索结果批量删除模式"
        assert not w.result_batch.selected, "退出后搜索结果选择未清空"
        assert not file_button.has_css_class("batch-selected"), "退出后高亮未清除"
        assert w._result_batch_bar.toggle.get_visible(), "退出后批量删除入口未恢复"

        old_lookup = w._search_file_entry
        w._search_file_entry = lambda file_id, name: {
            "file_id": int(file_id),
            "name": name,
            "path": "/tmp/a.md",
            "registered": True,
        }
        menu_anchor = w.stack.get_visible_child()
        try:
            w._show_result_menu(menu_anchor, "file", 1, "a.md")
            pop = w._search_result_popover
            assert pop is not None
            menu_labels = [
                button.get_label()
                for button in find_buttons(pop.get_child())
                if button.get_label()
            ]
            for label in ("复制 ID", "复制路径", "重命名…", "删除文件…", "查看内容页"):
                assert label in menu_labels, f"文件右键菜单缺少：{label}"
        finally:
            if w._search_result_popover is not None:
                w._forget_search_result_popover(w._search_result_popover)
            w._search_file_entry = old_lookup
        assert service.MANAGED_ROOT.resolve() not in w._visible_root_paths(), "受管根不应出现在实目录栏"
        w._apply_positions([])
        assert w._selected_positions() == []
        w._activate_kinds(["file_tag"])
        assert w._selected_positions() == ["file_tag"], "点击 file 组件应选中 (file, tag)"
        assert w.position_buttons["file_tag:file"].get_active()
        w.position_buttons["file_tag:file"].set_active(False)
        w.position_buttons["file_tag:tag"].set_active(False)
        assert w._selected_positions() == [], "两个组件都取消后应回到未选"
        w._apply_positions(["file_file_tag"])
        assert w._selected_positions() == ["file_file_tag"]
        assert w.position_buttons["file_file_tag:rel"].get_active()
        assert w.position_buttons["file_file_tag:src"].get_label() == "source file"
        assert w.position_buttons["tag_tag_tag:dst"].get_label() == "destination tag"
        w._apply_positions([])
        field = w._candidate_entry("tag")
        assert field._scroller is not None and field._entry is not None
        assert field._expand_btn is not None, "候选字段应有展开按钮"
        try:
            w._pick_tag(field)
            raise AssertionError("未选择时不应通过")
        except actions.ActionError:
            pass
        w._select_candidate(field, 7, "候选")
        assert w._pick_tag(field) == 7
        assert not field._scroller.get_visible(), "选中后候选列表应收起"
        tip_basic = dict(sample_basic)
        tip_basic["tags_name"] = [{"tag_id": 1, "tag_name": "t", "tag_info": "备注"}]
        w._render_search_results(tip_basic, [], [], [])
        tips = [
            b.get_tooltip_text()
            for b in find_buttons(w.stack.get_visible_child())
            if b.get_tooltip_text()
        ]
        assert any("备注：" in tip for tip in tips), "标签搜索结果应有名称与备注提示"
        live_trees = w.config.data.get("search_trees", [])
        dirty = [{"id": "n1", "query": "x", "children": [{"id": "n2", "query": "y", "children": []}]}]
        dirty[0]["children"][0]["parent_node"] = dirty[0]
        w.config.data["search_trees"] = dirty
        w.config.save()
        assert "parent_node" not in w.config.path.read_text(), "保存配置不应写入循环引用"
        w.config.data["search_trees"] = live_trees
        w.config.save()
        with db.connect() as conn:
            assert set(service.rename_impact(conn, "file", 1)) == {"file_tag", "file_rel_out", "file_rel_in"}
            assert set(service.rename_impact(conn, "tag", 1)) == {
                "file_tag", "tag_rel_out", "tag_rel_in", "tag_rel_rel", "file_rel_rel"
            }
        assert w.crumb.get_text()
        file_row = next(
            (r for r in w.workspace.rows if getattr(r, "entry", None) and not r.entry["is_dir"]),
            None,
        )
        if file_row is not None:
            w.open_entry(file_row.entry, new_tab=True)
            assert w.tabs, "标签页没有建立"
            while w.tabs:
                w._close_tab(0)
            assert w.current_tab == -1
            assert w.stack.get_visible_child_name() == "blank"
        w.btn_search.set_active(True)
        w.search_entry.set_text("x")
        w._do_search()
        assert w.left_stack.get_visible_child_name() == "search"
        assert w.search.nodes, "搜索树没有节点"
        search_tabs = [t for t in w.tabs if t.get("search")]
        assert len(search_tabs) == 1, "搜索结果应占用一个标签页"
        w.search_entry.set_text("y")
        w._do_search()
        assert len([t for t in w.tabs if t.get("search")]) == 1, "重复搜索应复用结果标签页"
        assert w.tabs[w.current_tab]["title"].endswith("y")
        assert callable(w.tabs[w.current_tab]["on_refresh"]), "搜索页应注册刷新回调"
        w._refresh_current_tab()
        assert w.tabs[w.current_tab]["key"] == "search", "搜索页刷新后不应丢失"
        assert len([t for t in w.tabs if t.get("search")]) == 1, "刷新搜索页不应重复开标签"
        node = w.search.nodes[0]
        w._add_child_node(node)
        assert node["children"]
        w._fork_node(node)
        assert len(w.search.nodes) >= 2
        child = node["children"][0]
        child["_results"] = {"basic": [], "related": []}
        w._invalidate_search_cache()
        assert "_results" not in child
        w.search.assemble()
        w._save_search_tree()
        assert "parent_node" not in Path(w.config.path).read_text(), "搜索树不应写入 UI 父引用"
        w._load_node(child)
        w.search_entry.set_text("y")
        w._do_search()
        assert w.search.current is child
        assert child.get("parent_node") is node
        assert child.get("_results") is not None
        assert w.config.data["search_trees"], "搜索树没有写入配置"
        w.btn_dir.set_active(True)
        assert w._similar_tags("不存在的名字") == []
        w.btn_plugin.set_active(True)
        assert w.left_stack.get_visible_child_name() == "plugin"
        w.btn_dir.set_active(True)
        w._open_tag(1)
        assert not w.tabs[w.current_tab].get("search"), "从搜索页跳到实体后应清除搜索标记"
        w._open_tag(2)
        assert w.btn_refresh.get_sensitive(), "刷新按钮应可用"
        assert callable(w.tabs[w.current_tab].get("on_refresh")), "实体页应注册刷新回调"
        from .page_side import PageSide
        w._refresh_current_tab()
        assert w.btn_refresh.get_sensitive(), "刷新后刷新按钮应仍可用"
        assert w.tabs[w.current_tab]["key"].startswith("tag:"), "实体页刷新后身份应保持"
        first_chip = w.tabbar.get_first_child()
        assert first_chip is not None and first_chip.has_css_class("tab-chip")
        updated_details = []
        old_side = PageSide(
            "selftest",
            lambda: Gtk.Box(),
            lambda widget: updated_details.append(widget),
        )
        w.tabs[w.current_tab]["side"] = old_side
        w._set_right_mode("detail")
        first_detail = w.right_detail.get_first_child()
        assert first_detail is not None, "标签页详情为空"
        updated_details.clear()
        w._refresh_tabbar()
        assert w.right_detail.get_first_child() is first_detail, "同一详情被重复重建"
        assert updated_details == [first_detail], "同一详情应原地更新"
        replacement = PageSide("selftest", lambda: Gtk.Box(), lambda widget: None)
        assert w._reuse_side(replacement) is old_side, "同一实体刷新应复用旧详情对象"
        w.tabs[w.current_tab]["side"] = PageSide("selftest2", lambda: Gtk.Box())
        w._refresh_tabbar()
        refreshed_detail = w.right_detail.get_first_child()
        assert refreshed_detail is not None and refreshed_detail is not first_detail, "侧栏对象变化应重建详情"

        def find_self_ref(widget):
            if isinstance(widget, Gtk.Label) and widget.has_css_class("self-ref"):
                return True
            child = widget.get_first_child()
            while child is not None:
                if find_self_ref(child):
                    return True
                child = child.get_next_sibling()
            return False

        probe = Gtk.Box()
        w._append_edges(
            probe, "出边",
            [{"rel_name": "rel", "other_id": 1, "other_name": "other"}],
            "tag", self_id=9, self_name="self", outgoing=True,
        )
        assert find_self_ref(probe), "详情边应高亮本条实体"
        def find_jump_target(widget):
            if isinstance(widget, Gtk.Label) and widget.has_css_class("jump-target"):
                return True
            child = widget.get_first_child()
            while child is not None:
                if find_jump_target(child):
                    return True
                child = child.get_next_sibling()
            return False
        assert find_jump_target(probe), "详情边应加粗跳转目标"
        probe2 = Gtk.Box()
        w._relation_type_section(
            probe2, "作为关系",
            [{"src_id": 1, "src_name": "a", "dst_id": 2, "dst_name": "b"}],
            "tag", rel_name="self",
        )
        assert find_self_ref(probe2), "作为关系的三元组应高亮本条实体"
        w._set_right_mode("graph")
        w.graph_view.set_context("file", 1)
        assert w.graph_view._mode_grid.get_visible(), "文件 graph 应显示视图切换"
        assert w.graph_view._mode_buttons["out"].get_label() == "作为源"
        assert w.graph_view._mode_buttons["in"].get_label() == "作为靶"
        assert w.graph_view._mode_buttons["both"].get_label() == "混合"
        assert not w.graph_view._mode_buttons["relation"].get_visible(), (
            "文件 graph 不应显示关系实例视图"
        )
        assert w.graph_view._file_mode == "both"
        w.graph_view._mode_buttons["out"].set_active(True)
        assert w.graph_view._file_mode == "out", "文件 graph 没有切换到作为源"
        w.graph_view._mode_buttons["in"].set_active(True)
        assert w.graph_view._file_mode == "in", "文件 graph 没有切换到作为靶"
        w.graph_view._mode_buttons["both"].set_active(True)
        doomed = w.search.new_node("selftest-doom")
        w.search.nodes.append(doomed)
        w._delete_search_node(doomed)
        assert doomed not in w.search.nodes, "搜索节点未删除"
        parent = w.search.new_node("selftest-parent")
        child = w.search.new_node("selftest-child")
        parent["children"] = [child]
        sibling = w.search.new_node("selftest-sibling")
        w.search.nodes.extend([parent, sibling])
        w.search.assemble()
        assert w.tree_bulk_button.get_sensitive(), "搜索树批量删除按钮应可用"
        w._enter_tree_batch_mode()
        assert w.tree_batch.mode, "没有进入搜索树批量删除模式"
        assert w.tree_batch_exit.get_visible(), "批量删除退出按钮没有显示"
        assert w.tree_select_all.get_visible(), "搜索树批量模式应显示全选按钮"
        assert w.tree_select_all.get_label() == "全选"
        w.tree_select_all.emit("clicked")
        assert set(w.tree_batch.order) == w.tree_batch.selected, "搜索树全选没有选中全部节点"
        assert w.tree_select_all.get_label() == "取消全选"
        assert w.tree_bulk_button.get_label() == f"删除所选 ({len(w.tree_batch.order)})"
        w.tree_select_all.emit("clicked")
        assert not w.tree_batch.selected, "搜索树取消全选没有清空选择"
        assert w.tree_select_all.get_label() == "全选"
        assert not w.tree_bulk_button.get_sensitive()
        first_row = w.tree_box.get_first_child()
        assert first_row is not None, "批量模式没有渲染节点行"
        first_toggle = first_row.get_first_child()
        assert isinstance(first_toggle, Gtk.ToggleButton), "批量模式节点应可点击"
        first_toggle.set_active(True)
        assert len(w.tree_batch.selected) == 1, "点击节点没有选中"
        w._set_tree_batch_selected(child, True)
        w._set_tree_batch_selected(sibling, True)
        assert len(w.tree_batch.selected) == 3, "批量删除选择状态不正确"
        assert w.tree_bulk_button.get_label() == "删除所选 (3)", "批量删除按钮没有显示选择数"
        assert len(w.tree_batch.order) >= 2, "拖动范围需要至少两个搜索节点"
        w._batch_drag_anchor = w.tree_batch.order[-2]
        w._batch_drag_base = set()
        w._apply_batch_range("tree", w.tree_batch.order[-1])
        assert w.tree_batch.order[-2] in w.tree_batch.selected
        assert w.tree_batch.order[-1] in w.tree_batch.selected, "拖动范围没有选中相邻搜索节点"
        assert w._on_app_shortcut(w._shortcut_controller, Gdk.KEY_Escape, 0, 0)
        assert not w.tree_batch.mode, "Esc 没有退出搜索树批量删除模式"
        assert not w.tree_batch.selected, "退出批量删除后选择未清空"
        assert not w.tree_batch_exit.get_visible(), "退出后批量删除退出按钮仍显示"
        removed = w._delete_search_nodes([parent, child, sibling])
        assert removed == 3, "搜索树批量删除数量不正确"
        assert parent not in w.search.nodes and sibling not in w.search.nodes, "搜索树批量删除失败"
        assert not any(node is child for node in w.search.walk(w.search.nodes)), "子节点未随父节点删除"
        assert w.btn_back.get_sensitive(), "后退按钮应可用"
        w._go_history(-1)
        assert w.tabs[w.current_tab]["hindex"] == 0
        w._go_history(1)
        assert w.tabs[w.current_tab]["hindex"] == 1
        for n in range(20):
            w._open_tag(100 + n)
        assert len(w.tabs) <= 15, "标签页超过上限"
        # Keep this assertion independent of whether a local semantic model
        # happens to be cached on the machine running the self-test.
        w.config.data.setdefault("semantic", {})["enabled"] = False
        w._refresh_semantic_state()
        assert not w.semantic_star.get_sensitive()
        assert "不可用" in (w.semantic_star.get_tooltip_text() or "")
        w.config.data.setdefault("semantic", {})["enabled"] = True
        w.semantic_state.last_error = "语义搜索不可用：本地语义模型未缓存"
        w._refresh_semantic_state()
        assert not w.semantic_star.get_sensitive(), "语义模型加载失败后星标应置灰"
        assert "不可用" in (w.semantic_star.get_tooltip_text() or "")
        w.semantic_state.last_error = ""
        if len(w.tabs) >= 15:
            w._close_tab(len(w.tabs) - 1)
        w._settings()
        assert any(tab["key"] == "settings" for tab in w.tabs), "设置标签页没有打开"
        assert w.tabs[w.current_tab]["key"] == "settings", "设置标签页没有切换"
        w._refresh_current_tab()
        assert w.tabs[w.current_tab]["key"] == "settings", "设置页刷新后不应丢失"
        w._settings()
        assert sum(tab["key"] == "settings" for tab in w.tabs) == 1, "设置标签页重复"
        from . import markdown_render, vim

        body = markdown_render.render_body("**粗体** $a^2$\n\n```cpp\nint main() {}\n```")
        assert "<strong>" in body and 'data-tex="a^2"' in body, "Markdown 渲染不完整"
        assert 'class="code-block"' in body and 'class="kt"' in body, "代码块没有语法高亮"
        inline = markdown_render.render_body(
            "before {{multae:7}} after", {7: ("image/png", b"\x89PNG")}
        )
        assert 'class="multae-embed-image"' in inline, "内联图片没有渲染"
        sized = markdown_render.render_body(
            "{{multae:7|w=320|align=center}}", {7: ("image/png", b"\x89PNG")}
        )
        assert "align-center" in sized and "width:320px" in sized, "内联图片元数据没有渲染"
        assert "multae-resize-handle" in sized, "内联图片没有缩放手柄"
        video = markdown_render.render_body(
            "{{multae:8}}", {8: ("video/mp4", b"fake")}
        )
        assert '<video class="multae-embed-video"' in video, "内联视频没有渲染"
        assert 'data-multae-b64="ZmFrZQ=="' in video, "内联视频没有使用 Blob 数据"
        assert "multae-video-poster" in video, "内联视频没有封面遮罩"
        view = Gtk.TextView()
        engine = vim.VimEngine(view)
        view.get_buffer().set_text("one\ntwo\n")
        view.get_buffer().place_cursor(view.get_buffer().get_start_iter())
        engine.handle_key("d")
        engine.handle_key("d")
        assert view.get_buffer().get_text(
            view.get_buffer().get_start_iter(), view.get_buffer().get_end_iter(), False
        ) == "two\n", "Vim dd 失败"
        view.get_buffer().set_text("one two three")
        view.get_buffer().place_cursor(view.get_buffer().get_start_iter())
        for key in ("d", "2", "w"):
            engine.handle_key(key)
        assert view.get_buffer().get_text(
            view.get_buffer().get_start_iter(), view.get_buffer().get_end_iter(), False
        ) == "three", "Vim d2w 失败"
        view.get_buffer().set_text("one two")
        view.get_buffer().place_cursor(view.get_buffer().get_start_iter())
        for key in ("c", "i", "w"):
            engine.handle_key(key)
        view.get_buffer().insert(view.get_buffer().get_iter_at_mark(view.get_buffer().get_insert()), "X")
        for key in ("Escape", "w", "."):
            engine.handle_key(key)
        assert view.get_buffer().get_text(
            view.get_buffer().get_start_iter(), view.get_buffer().get_end_iter(), False
        ) == "X X", "Vim ciw/重复失败"
        settings_page = w._settings_page()
        settings_expanders = find_expanders(settings_page)
        assert len(settings_expanders) >= 5, "设置页应按功能分组为可展栏"
        assert any(
            (expander.get_label() or "") == "快捷键" for expander in settings_expanders
        ), "设置页应有快捷键分组"
        assert w._normalize_shortcut_input("Ctrl+E") == "<Control>e"
        assert w._normalize_shortcut_input("Ctrl+Shift+R") == "<Shift><Control>r"
        assert w._normalize_shortcut_input("E") is None, "无修饰键的字母不应作为全局快捷键"
        assert 1 <= w.config.multae_history_versions <= 20
        assert 1 <= w.config.multae_history_days <= 90
        assert w.config.new_file_format == "md"
        assert w.config.font_size >= 8
        old_font = w.config.font_size
        w.config.font_size = cfg.FONT_SIZE_DEFAULT
        w._apply_font_size()
        w._adjust_font_size(1)
        assert w.config.font_size == cfg.FONT_SIZE_DEFAULT + 1
        w._adjust_font_size(-1)
        assert w.config.font_size == cfg.FONT_SIZE_DEFAULT
        w.config.font_size = cfg.FONT_SIZE_DEFAULT
        w._apply_font_size()
        assert w._on_app_shortcut(
            None, Gdk.KEY_plus, 0, Gdk.ModifierType.CONTROL_MASK
        ), "Ctrl++ 应调整字体"
        assert w.config.font_size == cfg.FONT_SIZE_DEFAULT + 1
        assert w._on_app_shortcut(
            None, Gdk.KEY_minus, 0, Gdk.ModifierType.CONTROL_MASK
        ), "Ctrl+- 应调整字体"
        assert w.config.font_size == cfg.FONT_SIZE_DEFAULT
        w.config.font_size = old_font
        w._apply_font_size()
        assert w._can_convert_to_multae(Path("note.md"), "text/markdown")
        assert not w._can_convert_to_multae(Path("photo.png"), "image/png")
        assert w._shortcut_matches(
            "toggle_editor", Gdk.KEY_e, Gdk.ModifierType.CONTROL_MASK
        ), "默认 Ctrl+E 应匹配展开编辑器"
        assert w._shortcut_matches(
            "toggle_preview", Gdk.KEY_q, Gdk.ModifierType.CONTROL_MASK
        ), "默认 Ctrl+Q 应匹配收起预览"
        assert w._shortcut_matches(
            "refresh_page", Gdk.KEY_r, Gdk.ModifierType.CONTROL_MASK
        ), "默认 Ctrl+R 应匹配刷新"
        assert w._shortcut_matches(
            "command_palette", Gdk.KEY_k, Gdk.ModifierType.CONTROL_MASK
        ), "默认 Ctrl+K 应匹配命令面板"
        assert {
            "command_palette",
            "refresh_page",
            "toggle_editor",
            "toggle_preview",
        } <= set(w._commands.ids())
        assert w.btn_commands is not None, "标题栏应有命令面板按钮"
        called = []
        probe_palette = CommandPalette(
            w,
            [Command("probe_command", "探针命令", lambda: called.append(True))],
            {},
        )
        probe_palette._refresh()
        assert len(probe_palette._rows) == 1
        probe_palette._run_first()
        assert called == [True], "命令面板没有执行命令"
        # _replace_current must not keep a stale editor/multae path, otherwise
        # opening the same file from a content page finds the wrong tab.
        w._new_tab("probe", "file", Gtk.Label(label="probe"))
        probe_tab = w.tabs[w.current_tab]
        probe_tab["editor"] = object()
        probe_tab["editor_path"] = "/tmp/stale.md"
        probe_tab["multae"] = object()
        probe_tab["multae_path"] = "/tmp/stale.multae"
        w._replace_current("probe2", "file", Gtk.Label(label="probe2"))
        probe_tab = w.tabs[w.current_tab]
        assert all(
            key not in probe_tab
            for key in ("editor", "editor_path", "multae", "multae_path")
        ), "替换标签页时应清除旧编辑器引用"
        w._close_tab(w.current_tab)

        # Plugin pages use the same tab lifecycle as built-in pages.  Refresh
        # must rebuild in place and keep the page identity so the command
        # palette cannot accumulate duplicate tabs.
        w._plugin_manager.pages.add(
            PageSpec(
                "selftest.page",
                "selftest",
                "插件探针",
                lambda _ctx: Gtk.Label(label="plugin probe"),
            )
        )
        assert w._open_plugin_page("selftest.page"), "插件页面没有打开"
        plugin_tab = w.tabs[w.current_tab]
        assert plugin_tab["plugin_page"] == "selftest.page"
        assert callable(plugin_tab["on_refresh"]), "插件页面应注册刷新回调"
        assert w._refresh_current_tab() is None
        assert w.tabs[w.current_tab]["plugin_page"] == "selftest.page"
        assert w._refresh_plugin_page("selftest.page"), "插件页面刷新失败"
        assert w.tabs[w.current_tab]["plugin_page"] == "selftest.page"
        w._close_tab_now(w.current_tab)
        print("selftest ok")
        self.quit()
        return False
