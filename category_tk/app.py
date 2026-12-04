"""A small Tkinter frontend for Windows.

It intentionally implements the safe core workflow first: browse managed and
real roots, open a UTF-8 text file, edit it, and save atomically.  Tags,
relations, search and rendered preview remain in the GTK application until
they are ported behind a platform-neutral service boundary.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row

from category_app import config as config_module
from category_app import db, migrate, service
from category_app.paths import SOURCE_ROOT

from .model import (
    PreviewError,
    atomic_write_text,
    decode_text,
    format_size,
    root_paths,
    scan_dir,
)


tk = None
ttk = None
filedialog = None
messagebox = None
simpledialog = None


def _load_tk() -> None:
    """Import Tk only when this frontend is actually launched."""
    global tk, ttk, filedialog, messagebox, simpledialog
    import tkinter as tk_module
    from tkinter import filedialog as filedialog_module
    from tkinter import messagebox as messagebox_module
    from tkinter import simpledialog as simpledialog_module
    from tkinter import ttk as ttk_module

    tk = tk_module
    ttk = ttk_module
    filedialog = filedialog_module
    messagebox = messagebox_module
    simpledialog = simpledialog_module


class TkApp:
    def __init__(self, root: tk.Tk, *, offline: bool = False) -> None:
        self.root = root
        self.root.title("Category")
        self.root.geometry("1200x800")
        self.root.minsize(900, 560)
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        try:
            self.config = config_module.Config()
        except config_module.ConfigError as exc:
            messagebox.showerror("配置错误", str(exc), parent=self.root)
            raise SystemExit(1) from exc
        service.ensure_managed_dirs()
        self.managed_root = Path(service.MANAGED_ROOT).resolve()
        self.default_dir = Path(service.DEFAULT_DIR).resolve()
        self.roots = root_paths(self.managed_root, self.config.data.get("real_roots", []))
        self.conn: psycopg.Connection[Any] | None = None
        self.current_path: Path | None = None
        self.dirty = False
        if not offline:
            self._connect()
        self._build()
        self.refresh()
        self._update_title()

    # -- connection ---------------------------------------------------
    def _connect(self) -> None:
        dsn = db.dsn()
        try:
            self.conn = psycopg.connect(dsn, row_factory=dict_row)
            migrate.apply_migrations(self.conn)
        except Exception as exc:
            self.conn = None
            retry = messagebox.askyesno(
                "数据库不可用",
                f"无法连接 PostgreSQL：\n{exc}\n\n是否以离线模式继续？\n"
                "离线模式只能浏览和保存文本，标签/关系/搜索不可用。",
                parent=self.root,
            )
            if not retry:
                self.root.destroy()
                raise SystemExit(1)
            self._set_status("离线模式：数据库不可用", error=True)

    def _set_dsn(self) -> None:
        current = self.config.database_dsn() or db.dsn()
        value = simpledialog.askstring(
            "数据库连接",
            "PostgreSQL DSN（例如 postgresql://postgres:密码@127.0.0.1:5432/category）",
            initialvalue=current,
            parent=self.root,
        )
        if not value:
            return
        try:
            conn = psycopg.connect(value, row_factory=dict_row)
        except Exception as exc:
            messagebox.showerror("连接失败", str(exc), parent=self.root)
            return
        if self.conn is not None:
            self.conn.close()
        self.conn = conn
        self.config.data.setdefault("database", {})["dsn"] = value
        try:
            self.config.save()
        except Exception as exc:
            self.conn.close()
            self.conn = None
            messagebox.showerror("保存配置失败", str(exc), parent=self.root)
            return
        self._set_status("已连接数据库")
        self.refresh()

    # -- widgets ------------------------------------------------------
    def _build(self) -> None:
        menu = tk.Menu(self.root)
        file_menu = tk.Menu(menu, tearoff=False)
        file_menu.add_command(label="新建文件…", command=self._new_file, accelerator="Ctrl+N")
        file_menu.add_command(label="保存", command=self.save, accelerator="Ctrl+S")
        file_menu.add_separator()
        file_menu.add_command(label="刷新目录", command=self.refresh, accelerator="F5")
        file_menu.add_separator()
        file_menu.add_command(label="退出", command=self._close)
        menu.add_cascade(label="文件", menu=file_menu)
        database_menu = tk.Menu(menu, tearoff=False)
        database_menu.add_command(label="设置数据库连接…", command=self._set_dsn)
        menu.add_cascade(label="数据库", menu=database_menu)
        self.root.config(menu=menu)

        toolbar = ttk.Frame(self.root, padding=(8, 6))
        toolbar.pack(fill="x")
        ttk.Button(toolbar, text="刷新", command=self.refresh).pack(side="left")
        ttk.Button(toolbar, text="保存", command=self.save).pack(side="left", padx=(6, 0))
        self.offline_label = ttk.Label(toolbar, text="")
        self.offline_label.pack(side="right")

        panes = ttk.Panedwindow(self.root, orient="horizontal")
        panes.pack(fill="both", expand=True)
        left = ttk.Frame(panes, width=320)
        right = ttk.Frame(panes)
        panes.add(left, weight=0)
        panes.add(right, weight=1)

        self.tree = ttk.Treeview(left, show="tree", selectmode="browse")
        yscroll = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=yscroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        yscroll.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewOpen>>", self._on_open)
        self.tree.bind("<Double-1>", self._on_double)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)

        self.path_label = ttk.Label(right, text="从左侧选择文件", padding=(8, 6))
        self.path_label.pack(fill="x")
        editor_frame = ttk.Frame(right)
        editor_frame.pack(fill="both", expand=True)
        self.text = tk.Text(editor_frame, wrap="word", undo=True, font="TkFixedFont")
        text_scroll = ttk.Scrollbar(editor_frame, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=text_scroll.set)
        self.text.pack(side="left", fill="both", expand=True)
        text_scroll.pack(side="right", fill="y")
        self.text.bind("<<Modified>>", self._on_modified)
        self.status = ttk.Label(self.root, text="", anchor="w", padding=(8, 4))
        self.status.pack(fill="x")
        self.root.bind("<Control-s>", lambda _event: self.save())
        self.root.bind("<Control-n>", lambda _event: self._new_file())
        self.root.bind("<F5>", lambda _event: self.refresh())

    # -- tree ---------------------------------------------------------
    def refresh(self) -> None:
        self.tree.delete(*self.tree.get_children(""))
        for path in self.roots:
            if not path.is_dir():
                continue
            label = "受管文件" if path == self.managed_root else path.name
            iid = str(path)
            self.tree.insert("", "end", iid=iid, text=f"📁 {label}", open=False)
            self.tree.insert(iid, "end", iid=f"{iid}::__loading__", text="加载…")
        managed = str(self.managed_root)
        if self.tree.exists(managed):
            self.tree.item(managed, open=True)
            self._populate(managed)

    def _entries(self, path: Path) -> list[dict[str, Any]]:
        if self.conn is None:
            return scan_dir(path, managed_root=self.managed_root)
        result = service.list_dir(self.conn, path, roots=self.roots)
        if result.get("error"):
            raise PreviewError(result["error"])
        return result["entries"]

    def _populate(self, iid: str) -> None:
        path = Path(iid)
        if not path.is_dir():
            return
        children = self.tree.get_children(iid)
        if children and any(child.endswith("::__loading__") for child in children):
            self.tree.delete(*children)
        elif children:
            return
        try:
            entries = self._entries(path)
        except Exception as exc:
            self._set_status(f"读取目录失败：{exc}", error=True)
            return
        for entry in entries:
            child = str(entry["path"])
            if self.tree.exists(child):
                continue
            if entry["is_dir"]:
                self.tree.insert(iid, "end", iid=child, text=f"📁 {entry['name']}", open=False)
                self.tree.insert(child, "end", iid=f"{child}::__loading__", text="加载…")
            else:
                tags = f"  [{entry['tag_count']} 标签]" if entry.get("tag_count") else ""
                size = format_size(entry.get("size"))
                suffix = f"  {size}" if size else ""
                self.tree.insert(iid, "end", iid=child, text=f"📄 {entry['name']}{tags}{suffix}")

    def _on_open(self, _event=None) -> None:
        iid = self.tree.focus()
        if iid and not iid.endswith("::__loading__"):
            self.root.after_idle(lambda: self._populate(iid))

    def _on_double(self, _event=None) -> None:
        iid = self.tree.focus()
        if not iid or iid.endswith("::__loading__"):
            return
        path = Path(iid)
        if path.is_dir():
            is_open = self.tree.item(iid, "open")
            self.tree.item(iid, open=not is_open)
            if not is_open:
                self._populate(iid)
            return
        self.open_file(path)

    def _on_select(self, _event=None) -> None:
        iid = self.tree.focus()
        if not iid or iid.endswith("::__loading__"):
            return
        path = Path(iid)
        if path.is_dir():
            self.path_label.configure(text=str(path))
        else:
            self.path_label.configure(text=str(path))

    # -- editor -------------------------------------------------------
    def open_file(self, path: Path) -> None:
        if not self._confirm_discard():
            return
        try:
            text = decode_text(path.read_bytes())
        except (OSError, PreviewError) as exc:
            messagebox.showerror("打开失败", str(exc), parent=self.root)
            return
        self.text.delete("1.0", "end")
        self.text.insert("1.0", text)
        self.text.edit_modified(False)
        self.text.edit_reset()
        self.dirty = False
        self.current_path = path
        self.path_label.configure(text=str(path))
        self._update_title()
        self._set_status(f"已打开 {path.name}")

    def save(self) -> bool:
        if self.current_path is None:
            return self._new_file()
        try:
            atomic_write_text(self.current_path, self.text.get("1.0", "end-1c"))
        except OSError as exc:
            messagebox.showerror("保存失败", str(exc), parent=self.root)
            self._set_status(f"保存失败：{exc}", error=True)
            return False
        self.dirty = False
        self.text.edit_modified(False)
        self._update_title()
        self._set_status(f"已保存 {self.current_path.name}")
        return True

    def _new_file(self) -> bool:
        if not self._confirm_discard():
            return False
        path = filedialog.asksaveasfilename(
            parent=self.root,
            initialdir=str(self.managed_root),
            title="新建文本文件",
            defaultextension=".md",
            filetypes=[("Markdown", "*.md"), ("文本", "*.txt"), ("所有文件", "*.*")],
        )
        if not path:
            return False
        target = Path(path)
        try:
            atomic_write_text(target, "")
        except OSError as exc:
            messagebox.showerror("新建失败", str(exc), parent=self.root)
            return False
        self.refresh()
        self.open_file(target)
        return True

    def _confirm_discard(self) -> bool:
        if not self.dirty:
            return True
        answer = messagebox.askyesnocancel(
            "未保存的修改",
            "当前文件有未保存的修改，是否先保存？",
            parent=self.root,
        )
        if answer is None:
            return False
        if answer:
            return self.save()
        return True

    def _on_modified(self, _event=None) -> None:
        if self.text.edit_modified():
            self.dirty = True
            self._update_title()

    def _update_title(self) -> None:
        name = self.current_path.name if self.current_path else "未打开文件"
        mark = " *" if self.dirty else ""
        mode = "离线" if self.conn is None else "已连接"
        self.root.title(f"{name}{mark} — Category（{mode}）")
        self.offline_label.configure(text="离线模式" if self.conn is None else "")

    def _set_status(self, message: str, *, error: bool = False) -> None:
        self.status.configure(text=message)
        self.status.configure(foreground="#b00020" if error else "")

    def _close(self) -> None:
        if not self._confirm_discard():
            return
        if self.conn is not None:
            self.conn.close()
            self.conn = None
        self.root.destroy()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="category-tk", description="Category Tkinter frontend")
    parser.add_argument("--dsn", help="PostgreSQL DSN")
    parser.add_argument("--offline", action="store_true", help="不连接数据库，只浏览和编辑文件")
    parser.add_argument("--doctor", action="store_true", help="检查 Windows 运行环境")
    args = parser.parse_args(argv)
    if args.doctor:
        from category_app import doctor

        return doctor.main()
    if args.dsn:
        os.environ["CATEGORY_DSN"] = args.dsn
    try:
        _load_tk()
    except ModuleNotFoundError:
        print("Tkinter 不可用；Windows 官方 Python 默认包含 Tkinter。", file=sys.stderr)
        return 1
    root = tk.Tk()
    try:
        TkApp(root, offline=args.offline)
    except SystemExit as exc:
        return int(exc.code or 0)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
