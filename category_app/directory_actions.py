"""Mutations of registered directory roots.

Moving or deleting a whole root has to keep three things aligned: the files on
disk, the file records in SQLite and the in-memory expanded set.  That is
enough state to deserve its own module.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from . import actions, db, service


class DirectoryActionsMixin:
    """Move, rename, unregister and delete registered directories."""

    def _move_dir(self, entry: dict[str, Any]) -> None:
        self._form(
            "移动目录",
            [("目标目录（绝对路径）", str(Path(entry["path"]).parent))],
            lambda values: self._do_move_dir(entry, values["目标目录（绝对路径）"]),
        )

    def _do_move_dir(self, entry: dict[str, Any], raw: str) -> None:
        old = Path(entry["path"]).resolve()
        if old == service.MANAGED_ROOT.resolve():
            self._error("受管根目录不能移动")
            return
        target = Path(raw).expanduser().resolve()
        if not target.is_dir():
            self._error(f"目标目录不存在：{target}")
            return
        if target == old or old in target.parents:
            self._error("不能移动到自身或自己的子目录")
            return
        new = target / old.name
        if new.exists():
            self._error(f"已存在：{new}")
            return
        if self._root_for_opt(new) is None:
            self._error("目标目录不在已配置的根目录下，请先把它添加为外部目录")
            return
        old_root = self._root_for(old)
        old_rel = old.relative_to(old_root).as_posix()
        try:
            shutil.move(str(old), str(new))
        except OSError as exc:
            self._error(f"移动失败：{exc}")
            return
        new_root = self._root_for(new)
        new_rel = new.relative_to(new_root).as_posix()

        def work(conn):
            rows = db.rows(
                conn,
                "select file_id, rel_path from category.file where root_key = %s",
                (str(old_root),),
            )
            for row in rows:
                rel = row["rel_path"]
                if rel != old_rel and not rel.startswith(old_rel + "/"):
                    continue
                suffix = rel[len(old_rel):].lstrip("/")
                moved = new_rel + ("/" + suffix if suffix else "")
                db.rows(
                    conn,
                    "update category.file set root_key = %s, rel_path = %s where file_id = %s",
                    (str(new_root), moved, row["file_id"]),
                )

        self._run(work, success=f"已移动目录：{new}")
        self._schedule_semantic_refresh()

    def _rename_dir(self, entry: dict[str, Any]) -> None:
        self._form(
            "重命名目录",
            [("新目录名", entry["name"])],
            lambda values: self._do_rename_dir(entry, values["新目录名"]),
        )

    def _do_rename_dir(self, entry: dict[str, Any], new_name: str) -> None:
        new_name = new_name.strip()
        if not new_name or new_name == entry["name"]:
            return
        old = Path(entry["path"])
        if old == service.MANAGED_ROOT.resolve():
            self._error("受管根目录不能重命名")
            return
        new = old.with_name(new_name)
        if new.exists():
            self._error(f"已存在：{new}")
            return
        root = self._root_for(old)
        old_rel = old.relative_to(root)
        new_rel = new.relative_to(root)
        try:
            old.rename(new)
        except OSError as exc:
            self._error(f"重命名失败：{exc}")
            return
        def work(conn):
            actions.move_tree_records(conn, root, old_rel, new_rel)
        self._run(work, success=f"已重命名目录：{new_name}")

    def _unregister_dir(self, entry: dict[str, Any]) -> None:
        path = Path(entry["path"]).resolve()
        if path == service.MANAGED_ROOT.resolve():
            self._error("受管根目录不能注销")
            return
        targets: list[tuple[Path, str, int]] = []
        try:
            with db.connect() as conn:
                for root, rel in self._registration_targets(path):
                    n = actions.count_tree_records(conn, root, rel)
                    if n:
                        targets.append((root, rel, n))
        except Exception as exc:
            self._error(f"统计登记文件失败：{exc}")
            return
        count = sum(item[2] for item in targets)
        if count == 0:
            self.status.set_text("该目录下没有已登记文件")
            return
        removed: list[int] = []

        def work(conn):
            for root, rel, _n in targets:
                removed.extend(actions.unregister_tree_records(conn, root, rel))

        def apply():
            if self._run(work):
                self._forget_vectors(file_ids=removed)
                self.status.set_text(f"已注销 {len(removed)} 个文件：{entry['name']}")

        self._confirm(
            "注销目录",
            f"将注销「{entry['name']}」及其子目录中的 {count} 个已登记文件。\n"
            "磁盘文件与目录都会保留，可随时重新登记。",
            apply,
        )

    def _delete_dir(self, entry: dict[str, Any]) -> None:
        path = Path(entry["path"])
        if path == service.MANAGED_ROOT.resolve():
            self._error("受管根目录不能删除")
            return
        def really():
            import shutil
            targets = self._registration_targets(path)
            removed: list[int] = []

            def work(conn):
                for root, rel in targets:
                    removed.extend(actions.delete_tree_records(conn, root, rel))

            if not self._run(work):
                return
            self._forget_vectors(file_ids=removed)
            try:
                shutil.rmtree(path)
            except OSError as exc:
                self._error(f"删除目录失败：{exc}")
                return
            self.refresh()
        self._confirm(
            "删除目录",
            f"{path} 及其中的所有文件、子目录都会被删除并注销，不能撤销。",
            really,
        )

    def _remove_root(self, path: str) -> None:
        self.config.remove_real_root(path)
        try:
            self.config.save()
        except Exception as exc:
            self._error(f"配置保存失败：{exc}")
            return
        self.expanded.discard(str(Path(path).resolve()))
        self.refresh()

