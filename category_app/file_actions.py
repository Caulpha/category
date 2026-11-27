"""File and directory actions invoked from menus, drop targets and dialogs.

These operations change the library on disk and in SQLite.  They stay together
so the window module only has to decide *when* an action runs, not how the
filesystem mutation is performed.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, Gtk  # noqa: E402

from . import actions, db, multae, openers, service  # noqa: E402


class FileActionsMixin:
    """Create, adopt, register, rename, move and open library entries."""

    def _copy(self, text: str) -> None:
        self.get_clipboard().set(text)
        self.status.set_text(f"已复制：{text}")

    def _target_dir(self) -> Path:
        row = self.list.get_selected_row()
        entry = getattr(row, "entry", None) if row is not None else None
        if entry:
            path = Path(entry["path"])
            return path if entry["is_dir"] else path.parent
        return service.MANAGED_ROOT.resolve()

    def _new_file(self, directory: Path | None = None) -> None:
        base = directory or self._target_dir()
        self._form("新建文件", [("文件名", "")], lambda values: self._create_file(base, values["文件名"]))

    def _create_file(self, base: Path, name: str) -> None:
        name = name.strip()
        if not name:
            return
        if not Path(name).suffix:
            suffix = self.config.new_file_format
            name = f"{name}.{suffix}"
        path = base / name
        if path.exists():
            self._error(f"已存在：{path}")
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.suffix.lower() == ".multae":
                multae.write_v1_document(path, "", [], allow_empty=True)
            else:
                path.touch()
        except Exception as exc:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            self._error(f"创建失败：{exc}")
            return
        root = self._root_for(path)
        rel = path.relative_to(root)
        self._run(
            lambda conn: actions.create_file_record(
                conn, root_key=root, rel_path=rel, original_name=name
            ),
            success=f"已创建并登记：{name}",
        )

    _TEXT_SUFFIXES = {
        ".md", ".markdown", ".txt", ".text", ".org", ".rst", ".json",
        ".yaml", ".yml", ".toml", ".csv", ".tsv", ".log", ".py", ".js",
        ".ts", ".html", ".htm", ".css", ".xml", ".ini", ".conf",
    }

    def _can_convert_to_multae(self, path: Path, mime: str | None = None) -> bool:
        if path.suffix.lower() == ".multae":
            return False
        if not path.suffix:
            return True
        if (mime or "").startswith("text/"):
            return True
        return path.suffix.lower() in self._TEXT_SUFFIXES

    def _multae_target(self, source: Path) -> Path:
        """Return the .multae target next to the source.

        Extensionless files get `.multae` appended; text files lose their
        known suffix first (`note.md` -> `note.multae`, not
        `note.md.multae`).
        """
        suffix = source.suffix.lower()
        if suffix and suffix != ".multae":
            return source.with_name(f"{source.stem}.multae")
        return source.with_name(f"{source.name}.multae")

    def _convert_to_multae(self, entry: dict[str, Any]) -> None:
        source = Path(entry["path"])
        target = self._multae_target(source)
        if target == source:
            self._error("该文件已经是 .multae")
            return
        if target.exists():
            self._error(f"目标已存在：{target}")
            return
        try:
            text = source.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            self._error("不是 UTF-8 文本，无法转换为 .multae")
            return
        except OSError as exc:
            self._error(f"读取失败：{exc}")
            return
        self._choose_multae_mode(entry, target, text)

    def _choose_multae_mode(
        self, entry: dict[str, Any], target: Path, text: str
    ) -> None:
        source = Path(entry["path"])
        win = Gtk.Window(transient_for=self, modal=True, title="转换为 .multae")
        win.set_default_size(460, -1)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(14)
        box.set_margin_bottom(14)
        box.set_margin_start(14)
        box.set_margin_end(14)
        message = Gtk.Label(
            label=(
                f"将读取「{source.name}」的 UTF-8 文本并生成：\n{target}\n\n"
                "默认替换原文件（删除源文件）；也可以保留原文件，两份都保留。"
            ),
            xalign=0,
            wrap=True,
        )
        box.append(message)

        choices = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        replacement = Gtk.CheckButton(label="替换原文件（删除源文件）")
        replacement.set_active(True)
        replacement.set_tooltip_text("生成 .multae 并删除源文件，不能撤销")
        keep = Gtk.CheckButton(label="保留原文件（两份都保留）")
        keep.set_group(replacement)
        keep.set_tooltip_text("生成 .multae，同时保留源文件")
        choices.append(replacement)
        choices.append(keep)
        box.append(choices)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label="取消")
        cancel.connect("clicked", lambda _b: win.close())
        convert = Gtk.Button(label="转换")
        convert.add_css_class("suggested-action")

        def choose() -> None:
            win.close()
            self._do_convert_to_multae(
                entry, target, text, keep_original=keep.get_active()
            )

        convert.connect("clicked", lambda _b: choose())
        buttons.append(cancel)
        buttons.append(convert)
        box.append(buttons)
        win.set_child(box)
        win.set_default_widget(convert)
        win.present()

    def _do_convert_to_multae(
        self,
        entry: dict[str, Any],
        target: Path,
        text: str,
        *,
        keep_original: bool,
    ) -> None:
        source = Path(entry["path"])
        old_id = int(entry["file_id"]) if entry.get("file_id") else None

        def work(conn):
            try:
                multae.write_v1_document(target, text, [], allow_empty=True)
                root = self._root_for(target)
                rel = target.relative_to(root)
                tag_ids: list[int] = []
                if old_id is not None:
                    old = service.file_page(conn, old_id)
                    if old:
                        tag_ids = [int(t["tag_id"]) for t in old["tags"]]
                new_id = actions.create_file_record(
                    conn,
                    root_key=root,
                    rel_path=rel,
                    original_name=target.name,
                    tag_ids=tag_ids,
                )
                if old_id is not None and not keep_original:
                    actions.copy_file_relations(conn, old_id, new_id)
                    actions.unregister_file(conn, old_id)
                    source.unlink()
            except Exception:
                target.unlink(missing_ok=True)
                raise

        mode = "原文件已删除" if not keep_original else "原文件保留"
        if self._run(work, success=f"已转换为：{target.name}（{mode}）"):
            if old_id is not None and not keep_original:
                self._forget_vectors(file_ids=[old_id])

    def _new_dir(self, directory: Path | None = None) -> None:
        base = directory or self._target_dir()
        self._form("新建目录", [("目录名", "")], lambda values: self._create_dir(base, values["目录名"]))

    def _create_dir(self, base: Path, name: str) -> None:
        name = name.strip()
        if not name:
            return
        try:
            (base / name).mkdir(parents=False, exist_ok=True)
        except OSError as exc:
            self._error(f"创建失败：{exc}")
            return
        self.refresh()

    def _add_dir(self) -> None:
        self._form("添加目录", [("路径", "")], lambda values: self._do_add_dir(values["路径"]))

    def _new_managed_dir(self) -> None:
        self._form("新建目录", [("目录名", "")], lambda values: self._create_managed_dir(values["目录名"]))

    def _create_managed_dir(self, raw_name: str) -> None:
        name = raw_name.strip()
        if not name:
            return
        if name in {".", "..", "default", "file"} or "/" in name or "\\" in name:
            self._error("目录名不合法")
            return
        target = service.MANAGED_ROOT / name
        if target.exists():
            self._error(f"目录已存在：{target}")
            return
        try:
            target.mkdir()
        except OSError as exc:
            self._error(f"创建失败：{exc}")
            return
        self.section_open["real"] = True
        self.expanded.add(str(target.resolve()))
        self.refresh()
        self.status.set_text(f"已新建目录：{target}")

    def _existing_root_parent(self, path: Path) -> Path | None:
        roots = [Path(item).expanduser().resolve() for item in self.config.data.get("real_roots", [])]
        for root in roots:
            if path != root and root in path.parents:
                return root
        return None

    def _register_real_root(self, path: Path) -> None:
        if not self._run(lambda conn: actions.register_tree(conn, path), success=f"已扫描登记：{path}"):
            return
        self.config.add_real_root(path)
        try:
            self.config.save()
        except Exception as exc:
            self._error(f"配置保存失败：{exc}")
        self.expanded.add(str(path.resolve()))
        self.refresh()

    def _do_add_dir(self, raw: str) -> None:
        raw = raw.strip()
        if not raw:
            return
        path = Path(raw).expanduser()
        resolved = path.resolve()
        managed = service.MANAGED_ROOT.resolve()
        default = service.DEFAULT_DIR.resolve()
        if resolved == managed or resolved == default or managed in resolved.parents:
            self._error("不能添加受管目录 file 或 default 及其子目录")
            return
        roots = [Path(item).expanduser().resolve() for item in self.config.data.get("real_roots", [])]
        if resolved in roots:
            self._error("该目录已在实目录列表中")
            return
        if path.is_file():
            if managed in resolved.parents:
                self._error("该文件已在受管目录内，无需再添加")
                return
            self._confirm(
                "添加文件",
                f"这是文件路径，要复制到受管目录并登记吗？\n{path}",
                lambda: self._adopt_file(path),
            )
            return

        def after_nested() -> None:
            if not path.exists():
                self._confirm(
                    "创建目录",
                    f"目录不存在，要递归创建后添加吗？\n{path}",
                    lambda: self._create_and_add_dir(path),
                )
                return
            self._register_real_root(path)

        parent = self._existing_root_parent(resolved)
        if parent is not None:
            self._confirm(
                "添加子目录",
                f"该目录是已添加目录「{parent}」的子目录，仍要单独添加吗？\n{resolved}",
                after_nested,
                yes="仍然添加",
            )
            return
        after_nested()

    def _create_and_add_dir(self, path: Path) -> None:
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._error(f"创建失败：{exc}")
            return
        self._register_real_root(path)

    def _adopt_file(self, source: Path) -> None:
        service.ensure_managed_dirs()
        dest = service.DEFAULT_DIR / source.name
        if dest.exists():
            self._error(f"受管目录里已有同名文件：{dest}")
            return
        try:
            shutil.copy2(source, dest)
        except OSError as exc:
            self._error(f"复制失败：{exc}")
            return

        def work(conn):
            actions.create_file_record(
                conn,
                root_key=service.MANAGED_ROOT,
                rel_path=Path("default") / source.name,
                original_name=source.name,
            )

        self._run(work, success=f"已复制并登记：{dest}")

    def _register(self, entry: dict[str, Any]) -> None:
        default = entry["name"]
        self._form(
            "登记文件",
            [("文件名", default), ("标签（逗号分隔，可空）", "")],
            lambda values: self._do_register(entry, values),
        )

    def _do_register(self, entry: dict[str, Any], values: dict[str, str]) -> None:
        name = values["文件名"].strip() or entry["name"]
        tags = [x.strip() for x in values["标签（逗号分隔，可空）"].split(",") if x.strip()]
        root = self._root_for(entry["path"])
        rel = Path(entry["path"]).relative_to(root)

        for tag_name in tags:
            with db.connect() as conn:
                tag = actions.find_tag_by_name(conn, tag_name)
            if tag is not None:
                continue
            candidates = self._similar_tags(tag_name)
            if candidates and not self._confirm_similar(tag_name, candidates):
                return

        def work(conn):
            ids = []
            for tag_name in tags:
                tag = actions.find_tag_by_name(conn, tag_name)
                ids.append(int(tag["tag_id"]) if tag else actions.create_tag(conn, tag_name))
            actions.create_file_record(
                conn,
                root_key=root,
                rel_path=rel,
                original_name=name,
                mime=entry.get("mime") or actions.guess_mime(name),
                tag_ids=ids,
            )

        self._run(work, success=f"已登记：{name}")

    def _unregister(self, entry: dict[str, Any]) -> None:
        file_id = int(entry["file_id"])

        def apply():
            if self._run(
                lambda conn: actions.unregister_file(conn, file_id),
                success=f"已注销：{entry['name']}",
            ):
                self._forget_vectors(file_ids=[file_id])

        self._confirm(
            "注销文件",
            f"{entry['name']} 将从数据库中移除，磁盘文件保留。",
            apply,
        )

    def _delete(self, entry: dict[str, Any]) -> None:
        def really():
            file_id = int(entry.get("file_id") or 0)
            registered = bool(entry.get("registered"))

            def work(conn):
                if registered:
                    actions.unregister_file(conn, file_id)

            if not self._run(work):
                return
            if registered and file_id:
                self._forget_vectors(file_ids=[file_id])
            try:
                Path(entry["path"]).unlink()
            except OSError as exc:
                self._error(f"删除磁盘文件失败：{exc}")
                return
            self.refresh()

        self._confirm(
            "删除文件",
            f"{entry['name']} 会同时从数据库与磁盘删除，不能撤销。",
            really,
        )

    def _rename(self, entry: dict[str, Any]) -> None:
        self._form(
            "重命名",
            [("新文件名", entry["name"])],
            lambda values: self._do_rename(entry, values["新文件名"]),
        )

    def _do_rename(self, entry: dict[str, Any], new_name: str) -> None:
        new_name = new_name.strip()
        if not new_name or new_name == entry["name"]:
            return
        old = Path(entry["path"])
        new = old.with_name(new_name)
        if new.exists():
            self._error(f"已存在：{new}")
            return
        try:
            old.rename(new)
        except OSError as exc:
            self._error(f"重命名失败：{exc}")
            return
        root = self._root_for(new)
        rel = new.relative_to(root)

        def work(conn):
            actions.rename_file_record(conn, entry["file_id"], new_name)
            actions.update_file_path(conn, entry["file_id"], root_key=root, rel_path=rel)

        if self._run(work, success=f"已重命名：{new_name}"):
            if entry.get("from_search") and self._search_tab_current():
                self._do_search()

    def _move(self, entry: dict[str, Any]) -> None:
        self._form(
            "移动文件",
            [("目标目录（绝对路径）", str(Path(entry["path"]).parent)), ("新文件名（留空不改）", "")],
            lambda values: self._do_move(entry, values["目标目录（绝对路径）"], values["新文件名（留空不改）"]),
        )

    def _do_move(self, entry: dict[str, Any], raw_dir: str, raw_name: str) -> None:
        target_dir = Path(raw_dir).expanduser()
        if not target_dir.is_dir():
            self._error(f"目标目录不存在：{target_dir}")
            return
        name = raw_name.strip() or entry["name"]
        old = Path(entry["path"])
        new = target_dir.resolve() / name
        if new.exists():
            self._error(f"已存在：{new}")
            return
        if self._root_for_opt(new) is None:
            self._error("目标目录不在已配置的根目录下，请先把它添加为外部目录")
            return
        try:
            shutil.move(str(old), str(new))
        except OSError as exc:
            self._error(f"移动失败：{exc}")
            return
        root = self._root_for(new)
        rel = new.relative_to(root)

        def work(conn):
            if name != entry["name"]:
                actions.rename_file_record(conn, entry["file_id"], name)
            actions.update_file_path(conn, entry["file_id"], root_key=root, rel_path=rel)

        self._run(work, success=f"已移动：{new}")
        self._schedule_semantic_refresh()

    def _add_to_virtual(self, entry: dict[str, Any]) -> None:
        roots = [int(x) for x in self.config.data.get("virtual_roots", [])]
        if not roots:
            self._error("还没有虚根目录")
            return
        with db.connect() as conn:
            names = []
            for tag_id in roots:
                tag = service.get_tag(conn, tag_id)
                if tag:
                    names.append(tag["tag_name"])
        self._form(
            "添加到虚目录",
            [("虚目录 tag 名", names[0] if names else "")],
            lambda values: self._do_add_to_virtual(entry, values["虚目录 tag 名"]),
        )

    def _do_add_to_virtual(self, entry: dict[str, Any], raw: str) -> None:
        text = raw.strip()
        if not text:
            return
        with db.connect() as conn:
            tag = actions.find_tag_by_name(conn, text)
        if tag is None:
            self._error(f"找不到虚目录：{text}")
            return
        tag_id = int(tag["tag_id"])

        def work(conn):
            actions.add_tag_to_file(conn, entry["file_id"], tag_id)

        self._run(work, success=f"已添加到虚目录 {text}")
        self._schedule_semantic_refresh()

    def _open_entry_file(self, entry: dict[str, Any]) -> None:
        self._open_external(Path(entry["path"]), entry.get("mime"))

    def _open_external(self, path: Path, mime: str | None) -> None:
        if not self.config.openers_for(mime, path.suffix):
            self._choose_app_dialog(path, mime)
            return
        try:
            result = openers.open_path(path, mime, self.config)
        except openers.OpenError as exc:
            self._open_failed_dialog(path, exc)
            return
        self.status.set_text(f"已用 {result.label} 打开")

    def _choose_app_dialog(self, path: Path, mime: str | None) -> None:
        content_type = (mime or "").strip()
        if not content_type:
            try:
                content_type = Gio.content_type_guess(str(path), None)[0]
            except Exception:
                content_type = ""
        content_type = content_type or "application/octet-stream"
        win = Gtk.Window(transient_for=self, modal=True, title=f"打开方式：{path.name}")
        win.set_titlebar(Gtk.HeaderBar())
        win.set_default_size(520, 480)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(12); box.set_margin_bottom(12)
        box.set_margin_start(12); box.set_margin_end(12)
        chooser = Gtk.AppChooserWidget.new(content_type)
        chooser.set_show_other(True)
        chooser.set_show_fallback(True)
        chooser.set_vexpand(True)
        chooser.set_hexpand(True)
        box.append(chooser)
        remember = Gtk.CheckButton(label=f"始终用所选应用打开 {content_type}")
        box.append(remember)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label="取消")
        cancel.connect("clicked", lambda _b: win.close())
        open_btn = Gtk.Button(label="打开")
        open_btn.add_css_class("suggested-action")

        def choose(_b=None) -> None:
            info = chooser.get_app_info()
            if info is None:
                self._error("请先选择一个应用")
                return
            label = info.get_display_name() or info.get_name() or content_type
            try:
                info.launch(
                    [Gio.File.new_for_path(str(path))],
                    Gio.AppLaunchContext(),
                )
            except Exception as exc:
                self._error(f"打开失败：{exc}")
                return
            self.status.set_text(f"已用 {label} 打开")
            win.close()
            app_id = info.get_id()
            if remember.get_active() and app_id:
                self.config.add_opener(
                    content_type, None, label=label, app_id=app_id, front=True
                )
                try:
                    self.config.save()
                except Exception as exc:
                    self._error(f"配置保存失败：{exc}")

        open_btn.connect("clicked", choose)
        buttons.append(cancel); buttons.append(open_btn)
        box.append(buttons)
        win.set_child(box)
        win.present()

    def _open_failed_dialog(self, path: Path, exc: openers.OpenError) -> None:
        win = Gtk.Window(transient_for=self, modal=True, title="打开失败")
        win.set_titlebar(Gtk.HeaderBar())
        win.set_default_size(440, 220)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(12); box.set_margin_bottom(12)
        box.set_margin_start(12); box.set_margin_end(12)
        message = Gtk.Label(label=f"无法使用登记的 opener 打开：{path.name}", xalign=0)
        message.set_wrap(True)
        box.append(message)
        detail = Gtk.Expander(label="错误详情")
        view = Gtk.TextView(editable=False, monospace=True)
        view.get_buffer().set_text(
            f"命令：{exc.command or '（无）'}\n错误：{exc}"
        )
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_child(view)
        scrolled.set_size_request(-1, 110)
        detail.set_child(scrolled)
        box.append(detail)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label="取消")
        choose = Gtk.Button(label="选择其他应用…")
        choose.add_css_class("suggested-action")
        fallback = Gtk.Button(label="用系统默认打开")
        cancel.connect("clicked", lambda _b: win.close())
        def use_system(_b):
            win.close()
            self._system_open(path)
        def choose_app(_b):
            win.close()
            self._choose_app_dialog(path, None)
        fallback.connect("clicked", use_system)
        choose.connect("clicked", choose_app)
        buttons.append(cancel); buttons.append(fallback); buttons.append(choose)
        box.append(buttons)
        win.set_child(box)
        win.present()

    def _system_open(self, path: Path) -> None:
        try:
            openers.system_open(path)
            self.status.set_text("已用系统默认程序打开")
        except openers.OpenError as exc:
            self._error(str(exc))


    # -- 对话框 -------------------------------------------------------
