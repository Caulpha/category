"""Virtual directory (tag tree) operations.

The virtual tree is a config-backed tag hierarchy layered over the real
filesystem.  Keeping its actions here makes the window a composition of
cohesive pages instead of one module that knows every operation.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

from . import actions, db, semantic, service  # noqa: E402


class VirtualDirsMixin:
    """Build and mutate the virtual directory tree."""
    def _render_virtual(
        self,
        tag_id: int,
        depth: int,
        path_key: str,
        root_id: int,
        node_id: int | None,
        ancestors: frozenset[int] = frozenset(),
    ) -> None:
        try:
            with db.connect() as conn:
                data = (
                    service.virtual_root(conn, tag_id)
                    if node_id is None
                    else service.virtual_node(conn, root_id, tag_id)
                )
        except Exception as exc:
            self._section_row(f"{tag_id}（读取失败：{exc}）", depth)
            return
        if data is None:
            self._section_row(f"标签 {tag_id} 不存在", depth)
            return
        tag = data["tag"]
        entry = {
            "name": tag["tag_name"],
            "path": "",
            "is_dir": True,
            "kind": "vdir",
            "tag_id": tag_id,
            "root_id": root_id,
            "path_key": path_key,
            "registered": False,
            "file_id": None,
            "mime": None,
            "tag_count": 0,
        }
        entry["repeat"] = tag_id in ancestors
        row = self._row(entry, depth, dir_open=path_key in self.expanded)
        self.list.append(row)
        self.rows.append(row)
        if entry["repeat"] or path_key not in self.expanded:
            return
        for f in data["files"]:
            fentry = {
                "name": f["original_name"] or Path(f["rel_path"]).name,
                "path": str(Path(f["root_key"]) / f["rel_path"]),
                "is_dir": False,
                "kind": "vfile",
                "file_id": f["file_id"],
                "registered": True,
                "mime": f["mime"],
                "tag_count": None,
            }
            frow = self._row(fentry, depth + 1)
            self.list.append(frow)
            self.rows.append(frow)
        for child in data["children"]:
            self._render_virtual(
                child["tag_id"],
                depth + 1,
                f"{path_key}/{child['tag_id']}",
                root_id,
                child["tag_id"],
                ancestors | {tag_id},
            )

    def _similar_tags(self, name: str) -> list[dict[str, Any]]:
        found: dict[int, dict[str, Any]] = {}
        with db.connect() as conn:
            rows = db.rows(
                conn,
                "select tag_id, tag_name, tag_info from category.tag where tag_name ilike %s order by tag_id limit 10",
                (f"%{name}%",),
            )
        for row in rows:
            found[int(row["tag_id"])] = {
                "tag_id": int(row["tag_id"]),
                "tag_name": row["tag_name"],
                "tag_info": row["tag_info"],
                "why": "名称包含",
                "score": None,
            }
        state = semantic.status(self.config)
        if state["available"]:
            try:
                for hit in semantic.search(self.config, name, top_k=10):
                    if hit.get("kind") != "tag":
                        continue
                    tag_id = int(hit["id"])
                    if hit.get("score") is None or hit["score"] < 0.5:
                        continue
                    item = found.setdefault(
                        tag_id,
                        {
                            "tag_id": tag_id,
                            "tag_name": hit.get("name", ""),
                            "tag_info": None,
                            "why": "语义相似",
                            "score": hit["score"],
                        },
                    )
                    if item["score"] is None:
                        item["score"] = hit["score"]
                        item["why"] = "语义相似"
            except Exception:
                pass
        return sorted(found.values(), key=lambda item: (-(item["score"] or 0), item["tag_id"]))

    def _confirm_similar(
        self,
        name: str,
        candidates: list[dict[str, Any]],
        *,
        title: str = "标签重名提醒",
        intro: str | None = None,
        ok_label: str | None = None,
    ) -> bool:
        dialog = Gtk.Dialog(transient_for=self, modal=True, title=title)
        dialog.set_default_size(420, 300)
        bar = Gtk.HeaderBar()
        dialog.set_titlebar(bar)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(12); box.set_margin_bottom(12)
        box.set_margin_start(12); box.set_margin_end(12)
        exact = any(item["tag_name"] == name for item in candidates)
        if intro:
            text = intro
        elif exact:
            text = f"已存在同名标签「{name}」，继续会直接沿用它。"
        else:
            text = f"已有与「{name}」相近的标签，确认仍要新建吗？"
        label = Gtk.Label(label=text, xalign=0)
        label.set_wrap(True)
        box.append(label)
        listing = Gtk.ListBox()
        listing.add_css_class("boxed-list")
        for item in candidates[:10]:
            text = f"{item['tag_name']} · {item['why']}"
            if item["score"] is not None:
                text += f" · {item['score']:.3f}"
            row = Gtk.ListBoxRow()
            lbl = Gtk.Label(label=text, xalign=0)
            lbl.set_margin_top(4); lbl.set_margin_bottom(4)
            lbl.set_margin_start(6); lbl.set_margin_end(6)
            row.set_child(lbl)
            listing.append(row)
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_child(listing)
        scrolled.set_vexpand(True)
        box.append(scrolled)
        actions_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        actions_row.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label="取消")
        confirm = Gtk.Button(label=ok_label or ("继续" if exact else "仍然新建"))
        confirm.add_css_class("suggested-action")
        actions_row.append(cancel); actions_row.append(confirm)
        box.append(actions_row)
        dialog.set_child(box)

        loop = GLib.MainLoop()
        result = {"ok": False}
        def finish(ok: bool) -> None:
            result["ok"] = ok
            loop.quit()
        cancel.connect("clicked", lambda _b: finish(False))
        confirm.connect("clicked", lambda _b: finish(True))
        dialog.present()
        loop.run()
        dialog.destroy()
        return result["ok"]

    def _add_virtual_root(self) -> None:
        win = Gtk.Window(transient_for=self, modal=True, title="添加虚根目录")
        win.set_default_size(460, 300)
        header = Gtk.HeaderBar()
        win.set_titlebar(header)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)
        box.append(Gtk.Label(label="tag（输入后在候选中选择）", xalign=0))
        entry = self._candidate_entry("tag", "输入 tag 名…")
        box.append(entry)
        status = Gtk.Label(label="", xalign=0)
        status.add_css_class("dim-label")
        box.append(status)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        buttons.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label="取消")
        add = Gtk.Button(label="添加")
        add.add_css_class("suggested-action")
        buttons.append(cancel)
        buttons.append(add)
        box.append(buttons)
        win.set_child(box)

        def commit() -> None:
            try:
                tag_id = self._pick_tag(entry)
            except actions.ActionError as exc:
                status.set_text(str(exc))
                return
            if tag_id in self.config.data.get("virtual_roots", []):
                status.set_text("该标签已经是虚根目录")
                return
            try:
                with db.connect() as conn, conn.transaction():
                    actions.ensure_relation(conn, tag_id)
            except Exception as exc:
                status.set_text(f"添加失败：{exc}")
                return
            self.config.add_virtual_root(tag_id)
            try:
                self.config.save()
            except Exception as exc:
                status.set_text(f"配置保存失败：{exc}")
                return
            self.expanded.add(f"v{tag_id}")
            win.close()
            self.refresh()
            self._schedule_semantic_refresh()

        cancel.connect("clicked", lambda _b: win.close())
        add.connect("clicked", lambda _b: commit())
        entry._entry.connect("activate", lambda _e: commit())
        win.present()
        entry._entry.grab_focus()

    def _add_virtual_file(self, root_id: int, tag_id: int) -> None:
        self._form(
            "添加文件到虚目录",
            [("文件名", "")],
            lambda values: self._do_add_virtual_file(root_id, tag_id, values["文件名"]),
        )

    def _do_add_virtual_file(self, root_id: int, tag_id: int, raw: str) -> None:
        name = Path(raw.strip()).name
        if not name:
            return
        service.ensure_managed_dirs()
        path = service.DEFAULT_DIR / name
        if path.exists():
            self._error(f"文件已存在：{path}")
            return
        try:
            path.write_text("")
            with db.connect() as conn, conn.transaction():
                actions.create_file_record(
                    conn,
                    root_key=service.MANAGED_ROOT,
                    rel_path=Path("default") / name,
                    original_name=name,
                    tag_ids=[tag_id],
                )
        except Exception as exc:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            self._error(f"创建文件失败：{exc}")
            return
        self.refresh()
        self._schedule_semantic_refresh()

    def _rename_virtual(self, tag_id: int, current: str) -> None:
        self._form(
            "重命名标签",
            [("新名称", current)],
            lambda values: self._do_rename_virtual(tag_id, values["新名称"]),
        )

    def _do_rename_virtual(self, tag_id: int, raw: str) -> None:
        name = raw.strip()
        if not name:
            return
        candidates = [c for c in self._similar_tags(name) if int(c["tag_id"]) != tag_id]
        if candidates:
            exact = any(c["tag_name"] == name for c in candidates)
            intro = (
                f"已存在同名标签「{name}」，改名后会出现两个同名标签。"
                if exact
                else f"已有与「{name}」相近的标签，确认要重命名吗？"
            )
            if not self._confirm_similar(
                name, candidates, title="标签重命名提醒", intro=intro, ok_label="仍然重命名"
            ):
                return
        try:
            with db.connect() as conn, conn.transaction():
                db.rows(conn, "update category.tag set tag_name = %s where tag_id = %s", (name, tag_id))
        except Exception as exc:
            self._error(f"重命名失败：{exc}")
            return
        self._invalidate_search_cache()
        self.refresh()
        self._schedule_semantic_refresh()


    def _virtual_move_node(self, entry: dict[str, Any], copy: bool) -> None:
        self._form(
            "复制到虚目录" if copy else "移动到虚目录",
            [("目标虚目录 tag 名", "")],
            lambda values: self._do_virtual_move_node(entry, values["目标虚目录 tag 名"], copy),
        )

    def _do_virtual_move_node(self, entry: dict[str, Any], raw: str, copy: bool) -> None:
        name = raw.strip()
        if not name:
            return
        with db.connect() as conn:
            tag = actions.find_tag_by_name(conn, name)
        if tag is None:
            self._error(f"找不到标签：{name}")
            return
        parent = int(tag["tag_id"])
        root = int(entry["root_id"])
        node = int(entry["tag_id"])
        work = (
            lambda conn: actions.virtual_copy_node(conn, root, node, parent)
            if copy
            else actions.virtual_move_node(conn, root, node, parent)
        )
        self._run(work, success=("已复制" if copy else "已移动") + f"到：{name}")

    def _virtual_remove_file(self, entry: dict[str, Any]) -> None:
        self._confirm(
            "从虚目录移除",
            f"把 {entry['name']} 从当前虚目录移除（文件与标签都保留）。",
            lambda: self._run(
                lambda conn: actions.remove_tag_from_file(conn, entry["file_id"], entry["tag_id"]),
                success=f"已从虚目录移除：{entry['name']}",
            ),
        )

    def _virtual_transfer(self, entry: dict[str, Any], move: bool) -> None:
        names = []
        with db.connect() as conn:
            for root_id in [int(x) for x in self.config.data.get("virtual_roots", [])]:
                tag = service.get_tag(conn, root_id)
                if tag:
                    names.append(tag["tag_name"])
        self._form(
            "移动到虚目录" if move else "复制到虚目录",
            [("目标虚目录 tag 名", names[0] if names else "")],
            lambda values: self._do_virtual_transfer(entry, values["目标虚目录 tag 名"], move),
        )

    def _do_virtual_transfer(self, entry: dict[str, Any], raw: str, move: bool) -> None:
        name = raw.strip()
        if not name:
            return
        with db.connect() as conn:
            tag = actions.find_tag_by_name(conn, name)
        if tag is None:
            self._error(f"找不到标签：{name}")
            return
        target = int(tag["tag_id"])
        if target == int(entry["tag_id"]):
            self._error("目标就是当前虚目录")
            return

        def work(conn):
            if move:
                actions.remove_tag_from_file(conn, entry["file_id"], entry["tag_id"])
            actions.add_tag_to_file(conn, entry["file_id"], target)

        self._run(work, success=("已移动" if move else "已复制") + f"：{entry['name']} → {name}")
        self._schedule_semantic_refresh()

    def _highlight_tag(self, tag_id: int) -> None:
        hits = 0
        for row in self.rows:
            entry = getattr(row, "entry", None)
            if not entry:
                continue
            if entry.get("kind") == "vdir" and entry.get("tag_id") == tag_id:
                row.add_css_class("kb-tag-hit")
                hits += 1
            else:
                row.remove_css_class("kb-tag-hit")
        self.status.set_text(f"重复显示的虚目录「{tag_id}」：{hits} 处")

    def _highlight_file(self, file_id: int) -> None:
        hits = 0
        for row in self.rows:
            entry = getattr(row, "entry", None)
            if not entry:
                continue
            if entry.get("kind") == "vfile" and entry.get("file_id") == file_id:
                row.add_css_class("kb-tag-hit")
                hits += 1
            else:
                row.remove_css_class("kb-tag-hit")
        if hits > 1:
            self.status.set_text(f"同一文件出现在 {hits} 个虚目录位置")

    def _clear_highlights(self) -> None:
        for row in self.rows:
            row.remove_css_class("kb-tag-hit")

    def _unhook_virtual(self, entry: dict[str, Any]) -> None:
        self._confirm(
            "注销虚目录",
            f"只解除「{entry['name']}」与父目录的挂接；标签与文件都保留。",
            lambda: self._do_unhook_virtual(entry),
        )

    def _do_unhook_virtual(self, entry: dict[str, Any]) -> None:
        root = int(entry["root_id"])
        node = int(entry["tag_id"])
        try:
            with db.connect() as conn, conn.transaction():
                rows = db.rows(
                    conn,
                    "select src from category.tag_rel where dst = %s and rel = %s",
                    (node, root),
                )
                parents = {int(r["src"]) for r in rows}
                if len(parents) != 1:
                    raise actions.ActionError("该虚目录有多个父目录，不能直接注销")
                db.rows(
                    conn,
                    "delete from category.tag_rel where src = %s and dst = %s and rel = %s",
                    (next(iter(parents)), node, root),
                )
        except Exception as exc:
            self._error(f"注销失败：{exc}")
            return
        self._invalidate_search_cache()
        self.refresh()
        self.status.set_text(f"已解除挂接：{entry['name']}")

    def _delete_virtual_tag(self, entry: dict[str, Any]) -> None:
        self._confirm(
            "删除标签",
            f"会删除标签「{entry['name']}」及其所有挂接与关系边；磁盘文件保留。\n"
            "其他虚目录里使用这个标签的位置也会一起消失。",
            lambda: self._do_delete_virtual_tag(entry),
        )

    def _do_delete_virtual_tag(self, entry: dict[str, Any]) -> None:
        tag_id = int(entry["tag_id"])
        try:
            with db.connect() as conn, conn.transaction():
                db.rows(conn, "delete from category.tag where tag_id = %s", (tag_id,))
        except Exception as exc:
            self._error(f"删除失败：{exc}")
            return
        self._forget_vectors(tag_ids=[tag_id])
        if entry.get("root_id") == tag_id:
            roots = [int(x) for x in self.config.data.get("virtual_roots", []) if int(x) != tag_id]
            self.config.data["virtual_roots"] = roots
            try:
                self.config.save()
            except Exception:
                pass
        self._invalidate_search_cache()
        self.refresh()
        self.status.set_text(f"已删除标签：{entry['name']}")

    def _delete_virtual(self, entry: dict[str, Any]) -> None:
        self._confirm(
            "删除虚目录",
            f"「{entry['name']}」及其虚子树中的挂接与关系会被删除，磁盘文件保留。",
            lambda: self._do_delete_virtual(entry),
        )

    def _do_delete_virtual(self, entry: dict[str, Any]) -> None:
        try:
            with db.connect() as conn, conn.transaction():
                n = actions.virtual_delete(conn, entry["root_id"], entry["tag_id"])
        except Exception as exc:
            self._error(f"删除失败：{exc}")
            return
        self.refresh()
        self._schedule_semantic_refresh()
        self.status.set_text(f"已删除虚目录节点 {n} 个")

    def _extract_virtual(self, entry: dict[str, Any]) -> None:
        self._confirm(
            "抽出虚目录",
            f"「{entry['name']}」的文件与子目录会改挂到父目录，原 tag 保留为空。",
            lambda: self._do_extract_virtual(entry),
        )

    def _do_extract_virtual(self, entry: dict[str, Any]) -> None:
        try:
            with db.connect() as conn, conn.transaction():
                n = actions.virtual_extract(conn, entry["root_id"], entry["tag_id"])
        except Exception as exc:
            self._error(f"抽出失败：{exc}")
            return
        self.refresh()
        self._schedule_semantic_refresh()
        self.status.set_text(f"已抽出虚目录节点 {n} 个")

    def _remove_virtual_root(self, tag_id: int) -> None:
        self.config.remove_virtual_root(tag_id)
        try:
            self.config.save()
        except Exception as exc:
            self._error(f"配置保存失败：{exc}")
        self.expanded.discard(f"v{tag_id}")
        self.refresh()

    def _add_virtual_child(self, root_id: int, parent_id: int) -> None:
        self._form(
            "添加虚子目录",
            [("tag 名", "")],
            lambda values: self._do_add_virtual_child(root_id, parent_id, values["tag 名"]),
        )

    def _do_add_virtual_child(self, root_id: int, parent_id: int, raw: str) -> None:
        name = raw.strip()
        if not name:
            return
        candidates = self._similar_tags(name)
        if candidates and not self._confirm_similar(name, candidates):
            return
        try:
            with db.connect() as conn, conn.transaction():
                tag = actions.find_tag_by_name(conn, name)
                tag_id = tag["tag_id"] if tag else actions.create_tag(conn, name)
                actions.ensure_relation(conn, root_id)
                actions.add_tag_edge(conn, parent_id, tag_id, root_id)
        except Exception as exc:
            self._error(f"添加虚子目录失败：{exc}")
            return
        self.refresh()

