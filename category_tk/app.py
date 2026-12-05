"""A small Tkinter frontend for Windows.

It implements the safe core workflow first: browse managed and real roots,
open a UTF-8 text file, edit/save atomically, manage tags, file relations and
search registered files, render a lightweight Markdown preview, show the
current file's 1–3 hop relation graph, and open .multae containers read-only, and show their media as thumbnails or
system-opened files.  Rich container editing and plugin views are intentionally
out of scope for this frontend; the GTK application owns them.
"""

from __future__ import annotations

import argparse
import io
import mimetypes
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row

from category_app import actions, config as config_module
from category_app import backup, db, embedded_db, migrate, openers, service
from category_app.paths import SOURCE_ROOT

from .content_search import ContentHit, search_contents
from .editor_ops import replace_all
from .graph import edge_midpoint, graph_layout
from .library import file_path, path_identity, relation_view, validate_file_name
from .preview import preview_segments
from .model import (
    PreviewError,
    atomic_write_text,
    decode_text,
    format_size,
    import_file,
    root_paths,
    scan_dir,
)
from .multae_preview import MultaePreview, read_multae_media, read_multae_preview
from .trash import move_to_trash


tk = None
ttk = None
filedialog = None
messagebox = None
simpledialog = None
tkfont = None


def _load_tk() -> None:
    """Import Tk only when this frontend is actually launched."""
    global tk, ttk, filedialog, messagebox, simpledialog, tkfont
    import tkinter as tk_module
    from tkinter import filedialog as filedialog_module
    from tkinter import font as tkfont_module
    from tkinter import messagebox as messagebox_module
    from tkinter import simpledialog as simpledialog_module
    from tkinter import ttk as ttk_module

    tk = tk_module
    ttk = ttk_module
    filedialog = filedialog_module
    messagebox = messagebox_module
    simpledialog = simpledialog_module
    tkfont = tkfont_module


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
        self.current_file_id: int | None = None
        self.multae_preview: MultaePreview | None = None
        self.dirty = False
        self.restored_from: Path | None = None
        self.embedded: embedded_db.EmbeddedPostgres | None = None
        if not offline:
            if self._prepare_database():
                self._apply_pending_restore()
                self._connect()
        self._build()
        self.refresh()
        self._refresh_tags()
        self._update_title()
        if self.restored_from is not None:
            self._set_status(f"已从备份恢复：{self.restored_from}")

    # -- connection ---------------------------------------------------
    def _prepare_database(self) -> bool:
        """Start the bundled database or run the first-run setup.

        Returns True when the caller should try to connect; False means the
        user explicitly chose offline mode.
        """
        if os.environ.get("CATEGORY_DSN"):
            return True
        mode = self.config.database_mode()
        if mode == "embedded":
            if self._start_embedded_database():
                return True
            return self._first_run_setup(force_external=True)
        if self.config.database_dsn():
            return True
        return self._first_run_setup()

    def _start_embedded_database(self) -> bool:
        try:
            dsn, manager = embedded_db.start_embedded()
        except embedded_db.EmbeddedDatabaseError as exc:
            messagebox.showerror(
                "内置数据库不可用",
                f"无法启动内置 PostgreSQL：\n{exc}\n\n"
                "你可以在下一步连接已有的 PostgreSQL，或先用离线模式。",
                parent=self.root,
            )
            return False
        self.embedded = manager
        os.environ["CATEGORY_DSN"] = dsn
        self.config.set_database("embedded", dsn)
        try:
            self.config.save()
        except Exception as exc:
            messagebox.showerror("保存配置失败", str(exc), parent=self.root)
        return True

    def _first_run_setup(self, *, force_external: bool = False) -> bool:
        available = embedded_db.EmbeddedPostgres.is_available() and not force_external
        choice = self._setup_wizard(available)
        if choice == "exit":
            self.root.destroy()
            raise SystemExit(0)
        if choice == "embedded":
            if self._start_embedded_database():
                return True
            return self._first_run_setup(force_external=True)
        if choice == "external":
            return self._ask_external_database()
        return False

    def _setup_wizard(self, embedded_available: bool) -> str:
        """Modal first-run choice; returns embedded / external / offline / exit."""
        window = tk.Toplevel(self.root)
        window.title("欢迎使用 Category")
        window.transient(self.root)
        window.resizable(False, False)
        window.grab_set()
        choice = tk.StringVar(value="embedded" if embedded_available else "external")

        frame = ttk.Frame(window, padding=20)
        frame.pack(fill="both", expand=True)
        ttk.Label(
            frame,
            text="欢迎使用 Category",
            font=("TkDefaultFont", 15, "bold"),
        ).pack(anchor="w")
        ttk.Label(
            frame,
            text="这是第一次启动。请选择知识库的数据库：",
            padding=(0, 8, 0, 12),
        ).pack(anchor="w")

        embedded = ttk.Radiobutton(
            frame,
            text="使用内置数据库（推荐，无需安装 PostgreSQL）",
            variable=choice,
            value="embedded",
        )
        embedded.pack(anchor="w")
        if not embedded_available:
            embedded.state(["disabled"])
        ttk.Label(
            frame,
            text="    数据保存在本机用户目录，可随时备份。",
            foreground="#5b6472",
        ).pack(anchor="w", pady=(0, 10))

        external = ttk.Radiobutton(
            frame,
            text="连接已有的 PostgreSQL",
            variable=choice,
            value="external",
        )
        external.pack(anchor="w")
        ttk.Label(
            frame,
            text="    适合已经在运行 PostgreSQL 的用户。",
            foreground="#5b6472",
        ).pack(anchor="w", pady=(0, 16))

        ttk.Label(
            frame,
            text="也可以先选择“稍后设置”，用离线模式浏览文件。",
            foreground="#5b6472",
        ).pack(anchor="w", pady=(0, 12))

        buttons = ttk.Frame(frame)
        buttons.pack(fill="x")
        ttk.Button(buttons, text="稍后设置", command=lambda: (choice.set("offline"), window.destroy())).pack(side="left")
        ttk.Button(buttons, text="退出", command=lambda: (choice.set("exit"), window.destroy())).pack(side="right")
        ttk.Button(buttons, text="继续", command=window.destroy).pack(side="right", padx=(0, 8))
        window.wait_window()
        return choice.get()

    def _ask_external_database(self) -> bool:
        while True:
            value = simpledialog.askstring(
                "连接 PostgreSQL",
                "PostgreSQL DSN（例如 postgresql://postgres:密码@127.0.0.1:5432/category）",
                parent=self.root,
            )
            if not value:
                return False
            if self._try_external_database(value.strip()):
                return True

    def _try_external_database(self, dsn: str) -> bool:
        try:
            with psycopg.connect(dsn, row_factory=dict_row) as conn:
                migrate.apply_migrations(conn)
        except Exception as exc:
            messagebox.showerror("连接失败", str(exc), parent=self.root)
            return False
        os.environ["CATEGORY_DSN"] = dsn
        self.config.set_database("external", dsn)
        try:
            self.config.save()
        except Exception as exc:
            messagebox.showerror("保存配置失败", str(exc), parent=self.root)
            return False
        return True

    def _connect(self) -> None:
        dsn = os.environ.get("CATEGORY_DSN") or db.dsn()
        try:
            self.conn = psycopg.connect(dsn, row_factory=dict_row)
            migrate.apply_migrations(self.conn)
        except Exception as exc:
            if self.conn is not None:
                self.conn.close()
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

    def _apply_pending_restore(self) -> None:
        config_file = config_module.config_path()
        try:
            request = backup.read_restore_request(config_file)
        except Exception as exc:
            backup.clear_restore_request(config_file)
            messagebox.showerror("恢复请求无效", str(exc), parent=self.root)
            raise SystemExit(1) from exc
        if request is None:
            return
        self.root.title("Category — 正在恢复备份…")
        self.root.update_idletasks()
        try:
            backup.verify_backup(request)
            backup.create_backup(Path.home() / "category-backups")
            backup.restore_backup(request)
        except Exception as exc:
            backup.clear_restore_request(config_file)
            messagebox.showerror(
                "恢复备份失败",
                f"{exc}\n\n恢复请求已清除，当前库未替换。",
                parent=self.root,
            )
            raise SystemExit(1) from exc
        backup.clear_restore_request(config_file)
        self.restored_from = request

    def _restore_backup(self) -> None:
        default = Path.home() / "category-backups"
        selected = filedialog.askdirectory(
            parent=self.root,
            initialdir=str(default),
            title="选择要恢复的备份目录",
        )
        if not selected:
            return
        source = Path(selected)
        try:
            manifest = backup.verify_backup(source)
        except Exception as exc:
            messagebox.showerror("备份不可用", str(exc), parent=self.root)
            return
        contents = ", ".join(manifest.get("contents") or []) or "未知"
        if not messagebox.askyesno(
            "恢复备份",
            f"备份目录：\n{source}\n\n"
            f"包含：{contents}\n\n"
            "恢复会覆盖当前数据库和受管文件，并在恢复前自动备份当前库。\n"
            "应用将退出，下次启动时执行恢复。\n\n继续吗？",
            parent=self.root,
        ):
            return
        try:
            backup.write_restore_request(config_module.config_path(), source)
        except Exception as exc:
            messagebox.showerror("无法安排恢复", str(exc), parent=self.root)
            return
        if self.conn is not None:
            self.conn.close()
            self.conn = None
        self.root.destroy()

    def _backup_now(self) -> None:
        default = Path.home() / "category-backups"
        selected = filedialog.askdirectory(
            parent=self.root,
            initialdir=str(default),
            title="选择备份保存目录",
        )
        if not selected:
            return
        self._set_status("正在创建备份…")
        self.root.update_idletasks()
        try:
            result = backup.create_backup(Path(selected))
        except Exception as exc:
            self._set_status(f"备份失败：{exc}", error=True)
            messagebox.showerror("备份失败", str(exc), parent=self.root)
            return
        self._set_status(f"备份已完成：{result.path}")
        messagebox.showinfo(
            "备份完成",
            f"备份目录：\n{result.path}\n\n"
            f"数据库 dump：{result.dump_bytes:,} 字节\n"
            f"文件：{result.file_count} 个，历史：{result.history_count} 个，"
            f"向量：{result.vector_count} 个\n"
            f"总计：{result.total_bytes:,} 字节",
            parent=self.root,
        )

    def _open_backup_dir(self) -> None:
        target = Path.home() / "category-backups"
        if not target.is_dir():
            messagebox.showinfo("备份目录", f"还没有备份目录：\n{target}", parent=self.root)
            return
        try:
            openers.system_open(target)
        except Exception as exc:
            messagebox.showerror("打开备份目录失败", str(exc), parent=self.root)
            return
        self._set_status(f"已打开备份目录：{target}")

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
        conn = None
        try:
            conn = psycopg.connect(value, row_factory=dict_row)
            migrate.apply_migrations(conn)
        except Exception as exc:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            messagebox.showerror("连接失败", str(exc), parent=self.root)
            return
        if self.conn is not None:
            self.conn.close()
        self.conn = conn
        self.config.set_database("external", value)
        try:
            self.config.save()
        except Exception as exc:
            self.conn.close()
            self.conn = None
            messagebox.showerror("保存配置失败", str(exc), parent=self.root)
            return
        self._set_status("已连接数据库")
        self.refresh()
        self._refresh_relations()

    # -- widgets ------------------------------------------------------
    def _build(self) -> None:
        menu = tk.Menu(self.root)
        file_menu = tk.Menu(menu, tearoff=False)
        file_menu.add_command(label="新建文件…", command=self._new_file, accelerator="Ctrl+N")
        file_menu.add_command(label="导入文件…", command=self._import_files)
        file_menu.add_command(label="保存", command=self.save, accelerator="Ctrl+S")
        file_menu.add_command(label="重命名当前文件…", command=self._rename_current)
        file_menu.add_command(label="删除当前文件…", command=self._delete_current)
        file_menu.add_separator()
        file_menu.add_command(label="设置…", command=self._open_settings)
        file_menu.add_command(label="刷新目录", command=self.refresh, accelerator="F5")
        file_menu.add_separator()
        file_menu.add_command(label="退出", command=self._close)
        menu.add_cascade(label="文件", menu=file_menu)
        edit_menu = tk.Menu(menu, tearoff=False)
        edit_menu.add_command(label="撤销", command=self._undo, accelerator="Ctrl+Z")
        edit_menu.add_command(label="重做", command=self._redo, accelerator="Ctrl+Y")
        edit_menu.add_separator()
        edit_menu.add_command(label="查找…", command=self._find_dialog, accelerator="Ctrl+F")
        edit_menu.add_command(label="替换…", command=self._replace_dialog, accelerator="Ctrl+H")
        edit_menu.add_separator()
        self.wrap_var = tk.BooleanVar(value=True)
        edit_menu.add_checkbutton(
            label="自动换行",
            variable=self.wrap_var,
            command=self._toggle_wrap,
        )
        menu.add_cascade(label="编辑", menu=edit_menu)
        tag_menu = tk.Menu(menu, tearoff=False)
        tag_menu.add_command(label="给当前文件添加标签…", command=self._add_tag)
        tag_menu.add_command(label="移除当前文件的标签…", command=self._remove_tag)
        tag_menu.add_separator()
        tag_menu.add_command(label="管理标签…", command=self._manage_tags)
        menu.add_cascade(label="标签", menu=tag_menu)
        relation_menu = tk.Menu(menu, tearoff=False)
        relation_menu.add_command(label="添加文件关系…", command=self._add_relation)
        relation_menu.add_command(label="移除选中的关系…", command=self._remove_relation)
        relation_menu.add_separator()
        relation_menu.add_command(label="刷新关系", command=self._refresh_relations)
        menu.add_cascade(label="关系", menu=relation_menu)
        view_menu = tk.Menu(menu, tearoff=False)
        view_menu.add_command(label="文件关系图…", command=self._show_graph)
        view_menu.add_separator()
        view_menu.add_command(label="刷新 Markdown 预览", command=self._refresh_preview)
        menu.add_cascade(label="查看", menu=view_menu)
        database_menu = tk.Menu(menu, tearoff=False)
        database_menu.add_command(label="立即备份…", command=self._backup_now)
        database_menu.add_command(label="恢复备份…", command=self._restore_backup)
        database_menu.add_command(label="打开备份目录", command=self._open_backup_dir)
        database_menu.add_separator()
        database_menu.add_command(label="设置数据库连接…", command=self._set_dsn)
        menu.add_cascade(label="数据库", menu=database_menu)
        self.root.config(menu=menu)

        toolbar = ttk.Frame(self.root, padding=(8, 6))
        toolbar.pack(fill="x")
        ttk.Button(toolbar, text="刷新", command=self.refresh).pack(side="left")
        ttk.Button(toolbar, text="保存", command=self.save).pack(side="left", padx=(6, 0))
        ttk.Label(toolbar, text="搜索").pack(side="left", padx=(18, 4))
        self.search_var = tk.StringVar()
        search_entry = ttk.Entry(toolbar, textvariable=self.search_var, width=24)
        search_entry.pack(side="left")
        search_entry.bind("<Return>", lambda _event: self._search())
        ttk.Button(toolbar, text="搜索", command=self._search).pack(side="left", padx=(4, 0))
        self.offline_label = ttk.Label(toolbar, text="")
        self.offline_label.pack(side="right")

        panes = ttk.Panedwindow(self.root, orient="horizontal")
        panes.pack(fill="both", expand=True)
        left = ttk.Frame(panes, width=320)
        right = ttk.Frame(panes)
        panes.add(left, weight=0)
        panes.add(right, weight=1)

        split = ttk.Panedwindow(left, orient="vertical")
        split.pack(fill="both", expand=True)
        tree_frame = ttk.Frame(split)
        split.add(tree_frame, weight=4)
        self.tree = ttk.Treeview(tree_frame, show="tree", selectmode="browse")
        yscroll = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=yscroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        yscroll.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewOpen>>", self._on_open)
        self.tree.bind("<Double-1>", self._on_double)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)

        tag_frame = ttk.LabelFrame(split, text="标签", padding=4)
        split.add(tag_frame, weight=1)
        self.tag_list = tk.Listbox(tag_frame, height=6, exportselection=False)
        tag_scroll = ttk.Scrollbar(tag_frame, orient="vertical", command=self.tag_list.yview)
        self.tag_list.configure(yscrollcommand=tag_scroll.set)
        self.tag_list.pack(side="left", fill="both", expand=True)
        tag_scroll.pack(side="right", fill="y")
        tag_buttons = ttk.Frame(tag_frame)
        tag_buttons.pack(side="right", fill="y", padx=(4, 0))
        ttk.Button(tag_buttons, text="添加…", command=self._add_tag).pack(fill="x")
        ttk.Button(tag_buttons, text="移除", command=self._remove_tag).pack(fill="x", pady=(4, 0))
        self.tag_hint = ttk.Label(tag_frame, text="", wraplength=260)
        self.tag_hint.pack(side="bottom", fill="x", pady=(4, 0))
        self.tag_list.bind("<Double-1>", lambda _event: self._open_selected_tag())
        self._tag_ids: list[int] = []

        self.path_label = ttk.Label(right, text="从左侧选择文件", padding=(8, 6))
        self.path_label.pack(fill="x")
        self.current_tags = ttk.Label(right, text="", padding=(8, 0), foreground="#555")
        self.current_tags.pack(fill="x")
        editor_pane = ttk.Panedwindow(right, orient="vertical")
        editor_pane.pack(fill="both", expand=True)
        editor_frame = ttk.Frame(editor_pane)
        editor_pane.add(editor_frame, weight=4)
        self.editor_tabs = ttk.Notebook(editor_frame)
        self.editor_tabs.pack(fill="both", expand=True)

        edit_tab = ttk.Frame(self.editor_tabs)
        self.editor_tabs.add(edit_tab, text="编辑")
        self.text = tk.Text(edit_tab, wrap="word", undo=True, font="TkFixedFont")
        text_scroll = ttk.Scrollbar(edit_tab, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=text_scroll.set)
        self.text.pack(side="left", fill="both", expand=True)
        text_scroll.pack(side="right", fill="y")
        self.text.bind("<<Modified>>", self._on_modified)

        preview_tab = ttk.Frame(self.editor_tabs)
        self.editor_tabs.add(preview_tab, text="预览")
        preview_tab.grid_rowconfigure(0, weight=1)
        preview_tab.grid_columnconfigure(0, weight=1)
        preview_body = ttk.Frame(preview_tab)
        preview_body.grid(row=0, column=0, sticky="nsew")
        self.preview = tk.Text(
            preview_body, wrap="word", undo=False, state="disabled", padx=8, pady=6
        )
        preview_scroll = ttk.Scrollbar(
            preview_body, orient="vertical", command=self.preview.yview
        )
        self.preview.configure(yscrollcommand=preview_scroll.set)
        self.preview.pack(side="left", fill="both", expand=True)
        preview_scroll.pack(side="right", fill="y")
        self.media_frame = ttk.LabelFrame(preview_tab, text="媒体（只读）", padding=4)
        self.media_frame.grid(row=1, column=0, sticky="ew")
        self.media_frame.grid_remove()
        self._media_thumbs: list[Any] = []
        self._configure_preview_tags()
        self.editor_tabs.bind("<<NotebookTabChanged>>", self._on_tab_changed)

        relation_frame = ttk.LabelFrame(editor_pane, text="文件关系（出边 / 反向链接）", padding=4)
        editor_pane.add(relation_frame, weight=1)
        relation_toolbar = ttk.Frame(relation_frame)
        relation_toolbar.pack(fill="x")
        self.relation_hint = ttk.Label(
            relation_toolbar, text="打开文件后显示关系", foreground="#555"
        )
        self.relation_hint.pack(side="left", fill="x", expand=True)
        ttk.Button(relation_toolbar, text="添加…", command=self._add_relation).pack(side="right")
        ttk.Button(relation_toolbar, text="移除", command=self._remove_relation).pack(
            side="right", padx=(0, 4)
        )
        ttk.Button(relation_toolbar, text="刷新", command=self._refresh_relations).pack(
            side="right", padx=(0, 4)
        )
        relation_tree_frame = ttk.Frame(relation_frame)
        relation_tree_frame.pack(fill="both", expand=True)
        self.relation_tree = ttk.Treeview(
            relation_tree_frame,
            columns=("direction", "relation", "target"),
            show="headings",
            height=4,
            selectmode="browse",
        )
        self.relation_tree.heading("direction", text="方向")
        self.relation_tree.heading("relation", text="关系")
        self.relation_tree.heading("target", text="目标")
        self.relation_tree.column("direction", width=48, stretch=False, anchor="center")
        self.relation_tree.column("relation", width=110, stretch=False)
        self.relation_tree.column("target", width=320, stretch=True)
        relation_scroll = ttk.Scrollbar(
            relation_tree_frame, orient="vertical", command=self.relation_tree.yview
        )
        self.relation_tree.configure(yscrollcommand=relation_scroll.set)
        self.relation_tree.pack(side="left", fill="both", expand=True)
        relation_scroll.pack(side="right", fill="y")
        self.relation_tree.bind("<Double-1>", lambda _event: self._open_relation())
        self._relation_rows: dict[str, dict[str, Any]] = {}
        self._content_hits: list[ContentHit] = []
        self.status = ttk.Label(self.root, text="", anchor="w", padding=(8, 4))
        self.status.pack(fill="x")
        self.root.bind("<Control-s>", lambda _event: self.save())
        self.root.bind("<Control-n>", lambda _event: self._new_file())
        self.root.bind("<Control-z>", lambda _event: self._undo())
        self.root.bind("<Control-y>", lambda _event: self._redo())
        self.root.bind("<Control-f>", lambda _event: self._find_dialog())
        self.root.bind("<Control-h>", lambda _event: self._replace_dialog())
        self.root.bind("<F5>", lambda _event: self.refresh())

    def _open_settings(self) -> None:
        existing = getattr(self, "_settings_window", None)
        if existing is not None and existing.winfo_exists():
            existing.lift()
            existing.focus_set()
            return
        window = tk.Toplevel(self.root)
        self._settings_window = window
        window.title("设置")
        window.geometry("660x440")
        window.transient(self.root)
        frame = ttk.Frame(window, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text=f"受管目录：{self.managed_root}", wraplength=600).pack(
            anchor="w"
        )
        ttk.Label(frame, text=f"配置：{config_module.config_path()}", wraplength=600).pack(
            anchor="w", pady=(4, 10)
        )
        ttk.Label(frame, text="实目录（只读挂载，可浏览和搜索）").pack(anchor="w")
        list_frame = ttk.Frame(frame)
        list_frame.pack(fill="both", expand=True, pady=(4, 8))
        self._settings_list = tk.Listbox(list_frame, height=8, exportselection=False)
        scroll = ttk.Scrollbar(list_frame, orient="vertical", command=self._settings_list.yview)
        self._settings_list.configure(yscrollcommand=scroll.set)
        self._settings_list.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        for item in self.config.data.get("real_roots", []):
            self._settings_list.insert("end", str(item))
        buttons = ttk.Frame(frame)
        buttons.pack(fill="x")
        ttk.Button(buttons, text="添加实目录…", command=self._add_real_root).pack(side="left")
        ttk.Button(buttons, text="移除", command=self._remove_real_root).pack(
            side="left", padx=(6, 0)
        )
        ttk.Button(buttons, text="保存", command=self._save_settings).pack(side="right")
        ttk.Button(buttons, text="取消", command=window.destroy).pack(
            side="right", padx=(0, 6)
        )
        window.bind("<Escape>", lambda _event: window.destroy())

    def _add_real_root(self) -> None:
        directory = filedialog.askdirectory(
            parent=self._settings_window, title="选择要挂载的实目录"
        )
        if not directory:
            return
        path = str(Path(directory).expanduser().resolve())
        current = list(self._settings_list.get(0, "end"))
        if path in current:
            self._set_status("这个目录已经挂载")
            return
        self._settings_list.insert("end", path)

    def _remove_real_root(self) -> None:
        selection = self._settings_list.curselection()
        if not selection:
            messagebox.showinfo(
                "移除实目录", "请先选择要移除的目录。", parent=self._settings_window
            )
            return
        for index in reversed(selection):
            self._settings_list.delete(index)

    def _save_settings(self) -> None:
        roots = [str(item) for item in self._settings_list.get(0, "end")]
        self.config.data["real_roots"] = roots
        try:
            self.config.save()
        except Exception as exc:
            messagebox.showerror("保存设置失败", str(exc), parent=self._settings_window)
            return
        self.roots = root_paths(self.managed_root, roots)
        self.refresh()
        if self.current_path is not None:
            self._refresh_current_tags()
            self._refresh_relations()
        self._set_status(f"已保存设置（{len(roots)} 个实目录）")
        self._settings_window.destroy()
        self._settings_window = None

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
        if path.suffix.lower() == ".multae":
            self._open_multae(path)
            return
        try:
            text = decode_text(path.read_bytes())
        except (OSError, PreviewError) as exc:
            messagebox.showerror("打开失败", str(exc), parent=self.root)
            return
        self.multae_preview = None
        self._clear_multae_media()
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", text)
        self.text.edit_modified(False)
        self.text.edit_reset()
        self.dirty = False
        self.current_path = path
        self.current_file_id = self._lookup_file_id(path)
        self.path_label.configure(text=str(path))
        self._update_title()
        self.editor_tabs.select(0)
        self._refresh_current_tags()
        self._refresh_relations()
        self._refresh_preview()
        self._set_status(f"已打开 {path.name}")

    def _open_multae(self, path: Path) -> None:
        """Open a container as a read-only Markdown preview.

        Multae is a packet container, not a text file.  Rewriting it from the
        plain editor would discard its media and metadata, so this frontend
        deliberately never enables Save for it.
        """
        try:
            preview = read_multae_preview(path)
        except Exception as exc:
            messagebox.showerror("打开 .multae 失败", str(exc), parent=self.root)
            return
        self.multae_preview = preview
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", preview.text)
        self.text.edit_modified(False)
        self.text.edit_reset()
        self.text.configure(state="disabled")
        self.dirty = False
        self.current_path = path
        file_id = self._lookup_file_id(path)
        if file_id is None and self.conn is not None:
            file_id = self._ensure_registered(path)
        self.current_file_id = file_id
        self.path_label.configure(text=str(path))
        self._update_title()
        self.editor_tabs.select(1)
        self._refresh_current_tags()
        self._refresh_relations()
        self._refresh_preview()
        self._render_multae_media()
        self._set_status(
            f"只读预览 {path.name}（{len(preview.media)} 个媒体，不能保存）"
        )

    def save(self) -> bool:
        if self.multae_preview is not None:
            self._set_status(".multae 在当前前端仅支持只读预览，不能保存", error=True)
            return False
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
        registration_failed = False
        if self.conn is not None:
            self.current_file_id = self._ensure_registered(self.current_path)
            registration_failed = self.current_file_id is None
        self._update_title()
        self._refresh_current_tags()
        self._refresh_relations()
        self._refresh_tags()
        self._refresh_preview()
        if registration_failed:
            self._set_status(
                f"已保存 {self.current_path.name}，但未能登记到数据库",
                error=True,
            )
        else:
            self._set_status(f"已保存 {self.current_path.name}")
        return True

    def _import_files(self) -> None:
        """Copy external files into the managed root and open the first one."""
        if not self._confirm_discard():
            return
        paths = filedialog.askopenfilenames(
            parent=self.root,
            title="导入文件到受管目录",
        )
        if not paths:
            return
        imported: list[Path] = []
        failures: list[str] = []
        for raw in paths:
            try:
                target = import_file(Path(raw), self.managed_root)
            except Exception as exc:
                failures.append(f"{Path(raw).name}：{exc}")
                continue
            imported.append(target)
            if self.conn is not None and self._lookup_file_id(target) is None:
                self._ensure_registered(target)
        self.refresh()
        if imported:
            self.open_file(imported[0])
            self._set_status(f"已导入 {len(imported)} 个文件")
        if failures:
            messagebox.showwarning("部分文件未导入", "\n".join(failures), parent=self.root)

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

    def _configure_preview_tags(self) -> None:
        base = tkfont.nametofont("TkDefaultFont")
        family = base.actual("family")
        self.preview.configure(font=base)
        self.preview.tag_configure("body", font=base, spacing1=1, spacing3=1)
        for level, size in ((1, 20), (2, 16), (3, 14), (4, 13), (5, 12), (6, 12)):
            self.preview.tag_configure(
                f"h{level}", font=(family, size, "bold"), spacing1=8, spacing3=4
            )
        self.preview.tag_configure("strong", font=(family, base.actual("size"), "bold"))
        self.preview.tag_configure("em", font=(family, base.actual("size"), "italic"))
        self.preview.tag_configure(
            "code", font=("Consolas", max(9, base.actual("size") - 1)),
            background="#f2f2f2",
        )
        self.preview.tag_configure("quote", foreground="#555555", lmargin1=12, lmargin2=12)
        self.preview.tag_configure("bullet", foreground="#555555")
        self.preview.tag_configure("empty", foreground="#777777")

    def _on_tab_changed(self, _event=None) -> None:
        selected = self.editor_tabs.select()
        if selected and self.editor_tabs.index(selected) == 1:
            self._refresh_preview()

    def _refresh_preview(self) -> None:
        if not hasattr(self, "preview"):
            return
        source = self.text.get("1.0", "end-1c")
        self.preview.configure(state="normal")
        self.preview.delete("1.0", "end")
        try:
            segments = preview_segments(source)
        except Exception as exc:
            segments = [(("body",), f"预览失败：{exc}")]
        if not segments:
            segments = [(("empty",), "（空文档）")]
        for tags, text in segments:
            self.preview.insert("end", text, tags)
        self.preview.configure(state="disabled")

    def _clear_multae_media(self) -> None:
        if not hasattr(self, "media_frame"):
            return
        for child in self.media_frame.winfo_children():
            child.destroy()
        self.media_frame.grid_remove()
        self._media_thumbs.clear()

    def _media_thumbnail(self, media: Any) -> Any:
        if not str(media.mime).startswith("image/"):
            return None
        try:
            data = read_multae_media(self.current_path, media.packet_id)  # type: ignore[arg-type]
            from PIL import Image, ImageTk

            image = Image.open(io.BytesIO(data))
            image.thumbnail((180, 120))
            photo = ImageTk.PhotoImage(image)
            self._media_thumbs.append(photo)
            return photo
        except Exception:
            return None

    def _render_multae_media(self) -> None:
        if not hasattr(self, "media_frame"):
            return
        self._clear_multae_media()
        if self.multae_preview is None or not self.multae_preview.media:
            return
        for media in self.multae_preview.media[:8]:
            card = ttk.Frame(self.media_frame, padding=4, relief="groove")
            card.pack(side="left", padx=(0, 6), fill="y")
            photo = self._media_thumbnail(media)
            if photo is not None:
                ttk.Label(card, image=photo).pack(anchor="center")
            role = media.role or "media"
            ttk.Label(card, text=f"#{media.packet_id} {role}\n{media.mime}").pack(anchor="w")
            ttk.Button(
                card,
                text="打开",
                command=lambda item=media: self._open_multae_media(item),
            ).pack(fill="x", pady=(4, 0))
        if len(self.multae_preview.media) > 8:
            ttk.Label(
                self.media_frame,
                text=f"另有 {len(self.multae_preview.media) - 8} 个媒体未显示",
            ).pack(side="left", padx=4)
        self.media_frame.grid()

    def _open_multae_media(self, media: Any) -> None:
        if self.current_path is None or self.multae_preview is None:
            return
        try:
            data = read_multae_media(self.current_path, media.packet_id)
        except Exception as exc:
            messagebox.showerror("读取媒体失败", str(exc), parent=self.root)
            return
        suffix = mimetypes.guess_extension(str(media.mime)) or ".bin"
        try:
            handle, raw_path = tempfile.mkstemp(prefix="category-media-", suffix=suffix)
            with os.fdopen(handle, "wb") as stream:
                stream.write(data)
            openers.system_open(Path(raw_path))
        except Exception as exc:
            messagebox.showerror("打开媒体失败", str(exc), parent=self.root)

    def _on_modified(self, _event=None) -> None:
        if self.multae_preview is not None:
            return
        if self.text.edit_modified():
            self.dirty = True
            self._update_title()

    def _undo(self) -> None:
        if self.multae_preview is not None:
            return
        try:
            self.text.edit_undo()
        except tk.TclError:
            self._set_status("没有可撤销的操作")

    def _redo(self) -> None:
        if self.multae_preview is not None:
            return
        try:
            self.text.edit_redo()
        except tk.TclError:
            self._set_status("没有可重做的操作")

    def _find_dialog(self) -> None:
        window = getattr(self, "_find_window", None)
        if window is not None and window.winfo_exists():
            window.lift()
            window.focus_set()
            return
        window = tk.Toplevel(self.root)
        self._find_window = window
        window.title("查找")
        window.transient(self.root)
        window.resizable(False, False)
        body = ttk.Frame(window, padding=10)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="查找内容：").grid(row=0, column=0, sticky="w")
        self.find_var = tk.StringVar(value=getattr(self, "last_find", ""))
        entry = ttk.Entry(body, textvariable=self.find_var, width=32)
        entry.grid(row=0, column=1, sticky="ew", padx=(4, 0))
        self.find_case_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(body, text="区分大小写", variable=self.find_case_var).grid(
            row=1, column=1, sticky="w", pady=(4, 0)
        )
        buttons = ttk.Frame(body)
        buttons.grid(row=2, column=0, columnspan=2, sticky="e", pady=(8, 0))
        ttk.Button(buttons, text="查找下一个", command=self._find_next).pack(side="left")
        ttk.Button(buttons, text="关闭", command=window.destroy).pack(side="left", padx=(6, 0))
        entry.bind("<Return>", lambda _event: self._find_next())
        window.bind("<Escape>", lambda _event: window.destroy())
        entry.focus_set()

    def _replace_dialog(self) -> None:
        if not self._text_editable():
            return
        window = getattr(self, "_replace_window", None)
        if window is not None and window.winfo_exists():
            window.lift()
            window.focus_set()
            return
        window = tk.Toplevel(self.root)
        self._replace_window = window
        window.title("替换")
        window.transient(self.root)
        window.resizable(False, False)
        body = ttk.Frame(window, padding=10)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="查找内容：").grid(row=0, column=0, sticky="w")
        self.find_var = tk.StringVar(value=getattr(self, "last_find", ""))
        ttk.Entry(body, textvariable=self.find_var, width=32).grid(
            row=0, column=1, sticky="ew", padx=(4, 0)
        )
        ttk.Label(body, text="替换为：").grid(row=1, column=0, sticky="w", pady=(4, 0))
        self.replace_var = tk.StringVar()
        ttk.Entry(body, textvariable=self.replace_var, width=32).grid(
            row=1, column=1, sticky="ew", padx=(4, 0), pady=(4, 0)
        )
        self.find_case_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(body, text="区分大小写", variable=self.find_case_var).grid(
            row=2, column=1, sticky="w", pady=(4, 0)
        )
        buttons = ttk.Frame(body)
        buttons.grid(row=3, column=0, columnspan=2, sticky="e", pady=(8, 0))
        ttk.Button(buttons, text="替换", command=self._replace_current).pack(side="left")
        ttk.Button(buttons, text="全部替换", command=self._replace_all).pack(
            side="left", padx=(6, 0)
        )
        ttk.Button(buttons, text="关闭", command=window.destroy).pack(side="left", padx=(6, 0))
        window.bind("<Escape>", lambda _event: window.destroy())
        body.grid_columnconfigure(1, weight=1)

    def _find_next(self) -> None:
        query = self.find_var.get()
        if not query:
            self._set_status("请输入要查找的内容")
            return
        self.last_find = query
        case = bool(self.find_case_var.get())
        start = self.text.index("insert")
        found = self.text.search(query, start, stopindex="end", nocase=not case)
        if not found:
            found = self.text.search(query, "1.0", stopindex="end", nocase=not case)
        if not found:
            self._set_status(f"未找到：{query}")
            return
        end = f"{found}+{len(query)}c"
        self.text.tag_remove("sel", "1.0", "end")
        self.text.tag_add("sel", found, end)
        self.text.mark_set("insert", end)
        self.text.see(found)
        self.editor_tabs.select(0)
        self._set_status(f"已找到：{query}")

    def _replace_current(self) -> None:
        if not self._text_editable():
            return
        query = self.find_var.get()
        if not query:
            self._set_status("请输入要查找的内容")
            return
        try:
            selected = self.text.get("sel.first", "sel.last")
        except tk.TclError:
            selected = ""
        case = bool(self.find_case_var.get())
        if selected != query and (case or selected.casefold() != query.casefold()):
            self._find_next()
            return
        replacement = self.replace_var.get()
        start = self.text.index("sel.first")
        self.text.configure(autoseparators=False)
        self.text.edit_separator()
        try:
            self.text.delete("sel.first", "sel.last")
            self.text.insert(start, replacement)
        finally:
            self.text.edit_separator()
            self.text.configure(autoseparators=True)
        self.text.mark_set("insert", f"{start}+{len(replacement)}c")
        self.text.see("insert")
        self._set_status("已替换 1 处")

    def _replace_all(self) -> None:
        if not self._text_editable():
            return
        query = self.find_var.get()
        if not query:
            self._set_status("请输入要查找的内容")
            return
        replacement = self.replace_var.get()
        updated, count = replace_all(
            self.text.get("1.0", "end-1c"),
            query,
            replacement,
            match_case=bool(self.find_case_var.get()),
        )
        if not count:
            self._set_status(f"未找到：{query}")
            return
        self.text.configure(autoseparators=False)
        self.text.edit_separator()
        try:
            self.text.delete("1.0", "end")
            self.text.insert("1.0", updated)
        finally:
            self.text.edit_separator()
            self.text.configure(autoseparators=True)
        self._refresh_preview()
        self._set_status(f"已替换 {count} 处")

    def _text_editable(self) -> bool:
        if self.multae_preview is not None:
            self._set_status(".multae 仅支持只读预览，不能编辑", error=True)
            return False
        if str(self.text.cget("state")) == "disabled":
            self._set_status("当前内容不可编辑", error=True)
            return False
        return True

    def _toggle_wrap(self) -> None:
        self.text.configure(wrap="word" if self.wrap_var.get() else "none")

    def _rename_current(self) -> None:
        """Rename the open file on disk and update its database path."""
        if self.current_path is None:
            messagebox.showinfo("重命名", "请先打开一个文件。", parent=self.root)
            return
        if self.dirty:
            answer = messagebox.askyesnocancel(
                "未保存的修改",
                "保存修改后再重命名吗？",
                parent=self.root,
            )
            if answer is None or (answer and not self.save()):
                return
        old_path = self.current_path
        try:
            clean = validate_file_name(
                simpledialog.askstring(
                    "重命名文件",
                    "新文件名：",
                    initialvalue=old_path.name,
                    parent=self.root,
                )
                or ""
            )
        except ValueError as exc:
            messagebox.showerror("文件名不合法", str(exc), parent=self.root)
            return
        if clean == old_path.name:
            return
        new_path = old_path.with_name(clean)
        if new_path.exists():
            messagebox.showerror("重命名失败", f"已存在同名文件：{clean}", parent=self.root)
            return
        try:
            old_path.rename(new_path)
        except OSError as exc:
            messagebox.showerror("重命名失败", str(exc), parent=self.root)
            return
        if self.conn is not None and self.current_file_id is not None:
            identity = path_identity(new_path, self.roots)
            if identity is None:
                try:
                    new_path.rename(old_path)
                except OSError:
                    pass
                messagebox.showerror("重命名失败", "新文件不在已登记目录中。", parent=self.root)
                return
            root, rel = identity
            try:
                actions.rename_file_record(self.conn, self.current_file_id, clean)
                actions.update_file_path(
                    self.conn,
                    self.current_file_id,
                    root_key=str(root),
                    rel_path=rel,
                )
                self.conn.commit()
            except Exception as exc:
                self._rollback_quietly()
                try:
                    new_path.rename(old_path)
                except OSError as restore_error:
                    self._set_status(f"数据库更新失败，且无法还原文件：{restore_error}", error=True)
                    return
                messagebox.showerror("重命名失败", f"数据库更新失败：{exc}", parent=self.root)
                return
        self.current_path = new_path
        self.path_label.configure(text=str(new_path))
        self._update_title()
        self.refresh()
        self._refresh_current_tags()
        self._refresh_relations()
        self._set_status(f"已重命名：{clean}")

    def _delete_current(self) -> None:
        """Move the open file to the platform trash and unregister it."""
        if self.current_path is None:
            messagebox.showinfo("删除文件", "请先打开一个文件。", parent=self.root)
            return
        if self.dirty:
            answer = messagebox.askyesnocancel(
                "未保存的修改",
                "当前文件有未保存的修改，是否先保存？",
                parent=self.root,
            )
            if answer is None or (answer and not self.save()):
                return
        target = self.current_path
        if not target.is_file():
            messagebox.showinfo("文件不存在", f"磁盘上找不到：\n{target}", parent=self.root)
            self.refresh()
            return
        if not messagebox.askyesno(
            "删除文件",
            f"将文件移到系统回收站？\n\n{target}\n\n数据库登记也会移除。",
            parent=self.root,
        ):
            return
        try:
            move_to_trash(target)
        except Exception as exc:
            messagebox.showerror("删除失败", str(exc), parent=self.root)
            self._set_status(f"删除失败：{exc}", error=True)
            return
        file_id = self.current_file_id
        if self.conn is not None and file_id is None:
            file_id = self._lookup_file_id(target)
        db_error: Exception | None = None
        if self.conn is not None and file_id is not None:
            try:
                actions.unregister_file(self.conn, file_id)
                self.conn.commit()
            except Exception as exc:
                db_error = exc
                self._rollback_quietly()
        self.current_path = None
        self.current_file_id = None
        self.multae_preview = None
        self._clear_multae_media()
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.edit_modified(False)
        self.text.edit_reset()
        self.dirty = False
        self.path_label.configure(text="从左侧选择文件")
        self._update_title()
        self.editor_tabs.select(0)
        self.refresh()
        self._refresh_current_tags()
        self._refresh_relations()
        self._refresh_preview()
        if db_error is not None:
            self._set_status(f"文件已移入回收站，但数据库记录未移除：{db_error}", error=True)
            return
        self._set_status(f"已移入回收站：{target.name}")

    def _update_title(self) -> None:
        name = self.current_path.name if self.current_path else "未打开文件"
        if self.multae_preview is not None:
            name = f"{name}（只读）"
        mark = " *" if self.dirty else ""
        mode = "离线" if self.conn is None else "已连接"
        self.root.title(f"{name}{mark} — Category（{mode}）")
        self.offline_label.configure(text="离线模式" if self.conn is None else "")

    def _rollback_quietly(self) -> None:
        """Rollback only when the connection can still accept commands."""
        if self.conn is None:
            return
        try:
            self.conn.rollback()
        except Exception as exc:
            # A dropped connection must not turn a recoverable UI action into
            # an unhandled Tk callback traceback.  Unexpected rollback failures
            # are still surfaced in the status bar.
            if not getattr(self.conn, "closed", False):
                self._set_status(f"数据库回滚失败：{exc}", error=True)

    def _set_status(self, message: str, *, error: bool = False) -> None:
        self.status.configure(text=message)
        self.status.configure(foreground="#b00020" if error else "")

    # -- library / tags ------------------------------------------------
    def _lookup_file_id(self, path: Path) -> int | None:
        if self.conn is None:
            return None
        identity = path_identity(path, self.roots)
        if identity is None:
            return None
        root, rel = identity
        try:
            row = actions.file_by_path(self.conn, str(root), rel)
        except Exception as exc:
            self._rollback_quietly()
            self._set_status(f"查询文件记录失败：{exc}", error=True)
            return None
        return int(row["file_id"]) if row else None

    def _ensure_registered(self, path: Path) -> int | None:
        """Register a saved file so tags and search can see it."""
        if self.conn is None:
            return None
        existing = self._lookup_file_id(path)
        if existing is not None:
            return existing
        identity = path_identity(path, self.roots)
        if identity is None:
            self._set_status("文件不在受管根或真实目录内，无法登记", error=True)
            return None
        root, rel = identity
        try:
            file_id = actions.create_file_record(
                self.conn,
                root_key=str(root),
                rel_path=rel,
                original_name=path.name,
                mime=actions.guess_mime(path.name),
            )
            self.conn.commit()
            return int(file_id)
        except Exception as exc:
            self._rollback_quietly()
            self._set_status(f"文件已保存，但登记失败：{exc}", error=True)
            return None

    def _refresh_tags(self) -> None:
        self.tag_list.delete(0, "end")
        self._tag_ids = []
        if self.conn is None:
            self.tag_hint.configure(text="离线模式不显示标签")
            return
        try:
            rows = service.list_tags(self.conn)
        except Exception as exc:
            self._rollback_quietly()
            self.tag_hint.configure(text=f"读取标签失败：{exc}")
            return
        for row in rows:
            self._tag_ids.append(int(row["tag_id"]))
            suffix = "（关系）" if row.get("is_relation") else ""
            self.tag_list.insert("end", f"{row['tag_name']}{suffix}")
        self.tag_hint.configure(text=f"共 {len(rows)} 个标签")

    def _refresh_current_tags(self) -> None:
        if self.current_path is None:
            self.current_tags.configure(text="")
            return
        if self.conn is None:
            self.current_tags.configure(text="离线模式：标签不可用")
            return
        if self.current_file_id is None:
            self.current_tags.configure(text="未登记：保存后可用标签")
            return
        try:
            page = service.file_page(self.conn, self.current_file_id)
        except Exception as exc:
            self._rollback_quietly()
            self.current_tags.configure(text=f"读取标签失败：{exc}")
            return
        names = [str(row["tag_name"]) for row in (page or {}).get("tags", [])]
        self.current_tags.configure(text=("标签：" + "、".join(names)) if names else "当前文件没有标签")

    def _add_tag(self) -> None:
        if self.conn is None:
            messagebox.showinfo("离线模式", "连接数据库后才能管理标签。", parent=self.root)
            return
        if self.current_path is None:
            messagebox.showinfo("没有文件", "请先打开一个文件。", parent=self.root)
            return
        name = simpledialog.askstring("添加标签", "标签名：", parent=self.root)
        if not name or not name.strip():
            return
        file_id = self.current_file_id or self._ensure_registered(self.current_path)
        if file_id is None:
            return
        try:
            row = actions.find_tag_by_name(self.conn, name.strip())
            if row is None:
                tag_id = actions.create_tag(self.conn, name.strip())
            else:
                tag_id = int(row["tag_id"])
            actions.add_tag_to_file(self.conn, file_id, int(tag_id))
            self.conn.commit()
        except Exception as exc:
            self._rollback_quietly()
            messagebox.showerror("添加标签失败", str(exc), parent=self.root)
            return
        self.current_file_id = file_id
        self._refresh_tags()
        self._refresh_current_tags()
        self._set_status(f"已添加标签：{name.strip()}")

    def _remove_tag(self) -> None:
        if self.conn is None:
            messagebox.showinfo("离线模式", "连接数据库后才能管理标签。", parent=self.root)
            return
        if self.current_file_id is None:
            messagebox.showinfo("没有标签", "当前文件尚未登记或没有标签。", parent=self.root)
            return
        selection = self.tag_list.curselection()
        if not selection:
            messagebox.showinfo("选择标签", "请先在左下角选择要移除的标签。", parent=self.root)
            return
        index = int(selection[0])
        if index >= len(self._tag_ids):
            return
        tag_id = self._tag_ids[index]
        try:
            actions.remove_tag_from_file(self.conn, self.current_file_id, tag_id)
            self.conn.commit()
        except Exception as exc:
            self._rollback_quietly()
            messagebox.showerror("移除标签失败", str(exc), parent=self.root)
            return
        self._refresh_current_tags()
        self._set_status("已移除标签")

    def _manage_tags(self) -> None:
        if self.conn is None:
            messagebox.showinfo("离线模式", "连接数据库后才能管理标签。", parent=self.root)
            return
        existing = getattr(self, "_tag_window", None)
        if existing is not None:
            existing.lift()
            existing.focus_force()
            return
        window = tk.Toplevel(self.root)
        window.title("标签管理")
        window.geometry("560x460")
        window.transient(self.root)
        self._tag_window = window
        self._tag_window.bind("<Escape>", lambda _event: self._close_tag_manager())
        window.protocol("WM_DELETE_WINDOW", self._close_tag_manager)

        frame = ttk.Frame(window, padding=8)
        frame.pack(fill="both", expand=True)
        self._tag_hint = ttk.Label(frame, text="")
        self._tag_hint.pack(fill="x", pady=(0, 6))
        tree_frame = ttk.Frame(frame)
        tree_frame.pack(fill="both", expand=True)
        self._tag_tree = ttk.Treeview(
            tree_frame,
            columns=("name", "kind"),
            show="headings",
            selectmode="browse",
        )
        self._tag_tree.heading("name", text="标签")
        self._tag_tree.heading("kind", text="类型")
        self._tag_tree.column("name", width=360, anchor="w")
        self._tag_tree.column("kind", width=110, anchor="center")
        scroll = ttk.Scrollbar(tree_frame, orient="vertical", command=self._tag_tree.yview)
        self._tag_tree.configure(yscrollcommand=scroll.set)
        self._tag_tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self._tag_tree.bind("<Double-1>", lambda _event: self._rename_tag())
        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(8, 0))
        ttk.Button(buttons, text="新建标签…", command=self._create_tag).pack(side="left")
        ttk.Button(buttons, text="新建关系标签…", command=self._create_relation_tag).pack(
            side="left", padx=(6, 0)
        )
        ttk.Button(buttons, text="重命名…", command=self._rename_tag).pack(
            side="left", padx=(6, 0)
        )
        ttk.Button(buttons, text="删除…", command=self._delete_tag).pack(side="left", padx=(6, 0))
        ttk.Button(buttons, text="关闭", command=self._close_tag_manager).pack(side="right")
        self._reload_tag_manager()

    def _close_tag_manager(self) -> None:
        window = getattr(self, "_tag_window", None)
        if window is not None:
            window.destroy()
        self._tag_window = None
        self._tag_tree = None

    def _reload_tag_manager(self) -> None:
        tree = getattr(self, "_tag_tree", None)
        if tree is None or self.conn is None:
            return
        tree.delete(*tree.get_children(""))
        try:
            rows = service.list_tags(self.conn)
        except Exception as exc:
            self._rollback_quietly()
            self._tag_hint.configure(text=f"读取标签失败：{exc}")
            return
        for row in rows:
            tree.insert(
                "",
                "end",
                iid=str(row["tag_id"]),
                values=(str(row["tag_name"]), "关系" if row.get("is_relation") else "普通"),
            )
        self._tag_hint.configure(text=f"共 {len(rows)} 个标签；双击可重命名")

    def _selected_tag(self) -> tuple[int, str, bool] | None:
        tree = getattr(self, "_tag_tree", None)
        if tree is None:
            return None
        selection = tree.selection()
        if not selection:
            messagebox.showinfo("选择标签", "请先在列表中选择一个标签。", parent=self._tag_window)
            return None
        values = tree.item(selection[0], "values")
        return int(selection[0]), str(values[0]), str(values[1]) == "关系"

    def _create_tag(self) -> None:
        if self.conn is None:
            return
        name = simpledialog.askstring("新建标签", "标签名：", parent=self._tag_window)
        if not name or not name.strip():
            return
        try:
            actions.create_tag(self.conn, name.strip())
            self.conn.commit()
        except Exception as exc:
            self._rollback_quietly()
            messagebox.showerror("新建标签失败", str(exc), parent=self._tag_window)
            return
        self._after_tag_change(f"已创建标签：{name.strip()}")

    def _create_relation_tag(self) -> None:
        if self.conn is None:
            return
        name = simpledialog.askstring("新建关系标签", "关系名：", parent=self._tag_window)
        if not name or not name.strip():
            return
        try:
            actions.create_relation_tag(self.conn, name.strip())
            self.conn.commit()
        except Exception as exc:
            self._rollback_quietly()
            messagebox.showerror("新建关系标签失败", str(exc), parent=self._tag_window)
            return
        self._after_tag_change(f"已创建关系标签：{name.strip()}（默认非传递、非自反、非对称）")

    def _rename_tag(self) -> None:
        if self.conn is None:
            return
        selected = self._selected_tag()
        if selected is None:
            return
        tag_id, old_name, _is_relation = selected
        name = simpledialog.askstring(
            "重命名标签", "新标签名：", initialvalue=old_name, parent=self._tag_window
        )
        if not name or not name.strip():
            return
        try:
            actions.rename_tag(self.conn, tag_id, name.strip())
            self.conn.commit()
        except Exception as exc:
            self._rollback_quietly()
            messagebox.showerror("重命名标签失败", str(exc), parent=self._tag_window)
            return
        self._after_tag_change(f"已重命名标签：{old_name} → {name.strip()}")

    def _delete_tag(self) -> None:
        if self.conn is None:
            return
        selected = self._selected_tag()
        if selected is None:
            return
        tag_id, name, is_relation = selected
        if is_relation:
            prompt = (
                f"删除关系标签「{name}」会同时删除所有相关关系边。\n\n"
                "确定继续吗？"
            )
        else:
            prompt = f"删除标签「{name}」？\n\n所有文件上的这个标签都会移除。"
        if not messagebox.askyesno("删除标签", prompt, parent=self._tag_window):
            return
        try:
            actions.delete_tag(self.conn, tag_id)
            self.conn.commit()
        except Exception as exc:
            self._rollback_quietly()
            messagebox.showerror("删除标签失败", str(exc), parent=self._tag_window)
            return
        self._after_tag_change(f"已删除标签：{name}")

    def _after_tag_change(self, message: str) -> None:
        self._reload_tag_manager()
        self._refresh_tags()
        self._refresh_current_tags()
        self._refresh_relations()
        self._set_status(message)

    def _refresh_relations(self) -> None:
        self.relation_tree.delete(*self.relation_tree.get_children())
        self._relation_rows.clear()
        if self.conn is None:
            self.relation_hint.configure(text="离线模式不显示文件关系")
            return
        if self.current_path is None:
            self.relation_hint.configure(text="打开文件后显示关系")
            return
        if self.current_file_id is None:
            self.relation_hint.configure(text="未登记：保存后可用文件关系")
            return
        try:
            page = service.file_page(self.conn, self.current_file_id)
        except Exception as exc:
            self._rollback_quietly()
            self.relation_hint.configure(text=f"读取关系失败：{exc}")
            return
        if not page:
            self.relation_hint.configure(text="当前文件没有数据库记录")
            return
        out_rows = list(page.get("edges_out", []))
        in_rows = list(page.get("edges_in", []))
        for inbound, rows in ((False, out_rows), (True, in_rows)):
            for row in rows:
                direction, rel_name, target_name = relation_view(row, inbound)
                other_id = int(row["other_id"])
                iid = f"rel{len(self._relation_rows)}"
                self.relation_tree.insert(
                    "", "end", iid=iid, values=(direction, rel_name, target_name)
                )
                record = dict(row)
                record.update(
                    {
                        "inbound": inbound,
                        "direction": direction,
                        "rel_name": rel_name,
                        "target_name": target_name,
                        "src": self.current_file_id if not inbound else other_id,
                        "dst": other_id if not inbound else self.current_file_id,
                    }
                )
                self._relation_rows[iid] = record
        if out_rows or in_rows:
            self.relation_hint.configure(
                text=f"出边 {len(out_rows)} · 反向链接 {len(in_rows)}（双击目标打开）"
            )
        else:
            self.relation_hint.configure(text="当前文件还没有文件关系")

    def _open_relation(self) -> None:
        selection = self.relation_tree.selection()
        if not selection:
            return
        row = self._relation_rows.get(selection[0])
        if row is None:
            return
        root = row.get("other_root")
        rel = row.get("other_path")
        if not root or not rel:
            messagebox.showinfo("无法打开", "这条关系没有可用的目标路径。", parent=self.root)
            return
        target = file_path(str(root), str(rel))
        if not target.is_file():
            messagebox.showinfo("文件不存在", f"磁盘上找不到：\n{target}", parent=self.root)
            return
        self.open_file(target)

    def _show_graph(self) -> None:
        if self.conn is None:
            messagebox.showinfo("离线模式", "连接数据库后才能查看关系图。", parent=self.root)
            return
        if self.current_path is None:
            messagebox.showinfo("没有文件", "请先打开一个文件。", parent=self.root)
            return
        file_id = self.current_file_id or self._ensure_registered(self.current_path)
        if file_id is None:
            return
        try:
            initial = service.file_graph_depth(self.conn, file_id, 1)
        except Exception as exc:
            self._rollback_quietly()
            messagebox.showerror("读取关系图失败", str(exc), parent=self.root)
            return
        if len(initial.get("nodes") or []) <= 1:
            messagebox.showinfo(
                "没有关系", str(initial.get("empty") or "还没有文件关系。"), parent=self.root
            )
            return
        window = tk.Toplevel(self.root)
        window.geometry("900x620")
        window.transient(self.root)
        toolbar = ttk.Frame(window, padding=(8, 6))
        toolbar.pack(fill="x")
        ttk.Label(toolbar, text="关系深度：").pack(side="left")
        depth = tk.StringVar(value="1")
        selector = ttk.Combobox(
            toolbar, textvariable=depth, values=("1", "2", "3"), width=3, state="readonly"
        )
        selector.pack(side="left")
        ttk.Label(toolbar, text="跳（双击节点打开文件）").pack(side="left", padx=(6, 0))
        canvas = tk.Canvas(window, background="#fbfbfb", highlightthickness=0)
        canvas.pack(fill="both", expand=True)

        def redraw() -> None:
            try:
                graph = service.file_graph_depth(self.conn, file_id, int(depth.get()))
            except Exception as exc:
                self._rollback_quietly()
                canvas.delete("all")
                canvas.create_text(
                    20, 20, anchor="nw", text=f"读取关系图失败：{exc}", fill="#b91c1c"
                )
                return
            window.title(
                f"关系图（{int(depth.get())} 跳） — {graph.get('title') or self.current_path.name}"
            )
            self._draw_graph(canvas, window, graph)

        selector.bind("<<ComboboxSelected>>", lambda _event: redraw())
        window.bind("<Escape>", lambda _event: window.destroy())
        window.after_idle(redraw)

    def _draw_graph(self, canvas: tk.Canvas, window: tk.Toplevel, graph: dict[str, Any]) -> None:
        canvas.delete("all")
        width = max(640, canvas.winfo_width() or 860)
        height = max(480, canvas.winfo_height() or 560)
        nodes = list(graph.get("nodes") or [])
        positions = graph_layout(nodes, width, height, radius=min(width, height) * 0.34)
        node_by_key = {str(node["key"]): node for node in nodes}
        for edge in graph.get("edges") or []:
            start = positions.get(str(edge.get("src")))
            end = positions.get(str(edge.get("dst")))
            if start is None or end is None:
                continue
            canvas.create_line(
                start[0], start[1], end[0], end[1],
                arrow="last", arrowshape=(10, 12, 4), fill="#7a8699", width=1.5,
            )
            mid = edge_midpoint(start, end)
            canvas.create_text(
                mid[0], mid[1] - 8, text=str(edge.get("label") or ""),
                fill="#5b6472", font=("TkDefaultFont", 8),
            )
        for key, (x, y) in positions.items():
            node = node_by_key.get(key)
            if node is None:
                continue
            center = bool(node.get("center"))
            fill = "#dbeafe" if center else "#ffffff"
            outline = "#2563eb" if center else "#94a3b8"
            label = str(node.get("label") or node.get("rel_path") or key)
            if len(label) > 30:
                label = label[:27] + "…"
            box = canvas.create_rectangle(
                x - 78, y - 20, x + 78, y + 20,
                fill=fill, outline=outline, width=2 if center else 1,
            )
            text = canvas.create_text(
                x, y, text=label, fill="#1e293b",
                font=("TkDefaultFont", 9, "bold" if center else "normal"),
            )
            for item in (box, text):
                canvas.tag_bind(
                    item,
                    "<Double-1>",
                    lambda _event, n=node: self._open_graph_node(window, n),
                )

    def _open_graph_node(self, window: tk.Toplevel, node: dict[str, Any]) -> None:
        path = node.get("path")
        if not path:
            return
        target = Path(str(path))
        if not target.is_file():
            messagebox.showinfo("文件不存在", f"磁盘上找不到：\n{target}", parent=window)
            return
        window.destroy()
        self.open_file(target)

    def _add_relation(self) -> None:
        if self.conn is None:
            messagebox.showinfo("离线模式", "连接数据库后才能管理文件关系。", parent=self.root)
            return
        if self.current_path is None:
            messagebox.showinfo("没有文件", "请先打开一个文件。", parent=self.root)
            return
        file_id = self.current_file_id or self._ensure_registered(self.current_path)
        if file_id is None:
            return
        try:
            relation_tags = [
                row for row in service.list_tags(self.conn) if row.get("is_relation")
            ]
            other_files = [
                row for row in service.list_files(self.conn) if int(row["file_id"]) != file_id
            ]
        except Exception as exc:
            self._rollback_quietly()
            messagebox.showerror("读取关系失败", str(exc), parent=self.root)
            return
        if not relation_tags:
            messagebox.showinfo("没有关系类型", "请先在 GTK 版或数据库里创建关系标签。", parent=self.root)
            return
        relation = self._choose_item(
            "添加文件关系",
            "选择关系类型：",
            [(str(row["tag_name"]), row) for row in relation_tags],
        )
        if relation is None:
            return
        if not other_files:
            messagebox.showinfo("没有目标文件", "数据库里还没有其他文件。", parent=self.root)
            return

        def file_label(row: dict[str, Any]) -> str:
            name = str(row.get("original_name") or row.get("rel_path") or "")
            rel = str(row.get("rel_path") or "")
            return f"{name} — {rel}" if rel and rel != name else name

        target = self._choose_item(
            "添加文件关系",
            "选择目标文件：",
            [(file_label(row), row) for row in other_files],
        )
        if target is None:
            return
        reverse = messagebox.askyesnocancel(
            "关系方向",
            "把当前文件作为源（当前文件 → 目标）吗？\n选“否”则目标 → 当前文件。",
            parent=self.root,
        )
        if reverse is None:
            return
        if reverse:
            src, dst = int(file_id), int(target["file_id"])
        else:
            src, dst = int(target["file_id"]), int(file_id)
        try:
            actions.add_file_edge(self.conn, src, dst, int(relation["tag_id"]))
            self.conn.commit()
        except Exception as exc:
            self._rollback_quietly()
            messagebox.showerror("添加关系失败", str(exc), parent=self.root)
            return
        self.current_file_id = file_id
        self._refresh_relations()
        self._set_status(f"已添加关系：{relation['tag_name']}")

    def _remove_relation(self) -> None:
        if self.conn is None:
            messagebox.showinfo("离线模式", "连接数据库后才能管理文件关系。", parent=self.root)
            return
        selection = self.relation_tree.selection()
        if not selection:
            messagebox.showinfo("选择关系", "请先在右侧选择要移除的关系。", parent=self.root)
            return
        row = self._relation_rows.get(selection[0])
        if row is None:
            return
        description = f"{row['direction']} {row['rel_name']} {row['target_name']}"
        if not messagebox.askyesno(
            "移除关系", f"确定移除这条关系吗？\n{description}", parent=self.root
        ):
            return
        try:
            actions.remove_file_edge(
                self.conn, int(row["src"]), int(row["dst"]), int(row["rel"])
            )
            self.conn.commit()
        except Exception as exc:
            self._rollback_quietly()
            messagebox.showerror("移除关系失败", str(exc), parent=self.root)
            return
        self._refresh_relations()
        self._set_status("已移除关系")

    def _choose_item(self, title: str, prompt: str, items: list[tuple[str, Any]]) -> Any | None:
        """Show a modal list and return the selected item's value."""
        if not items:
            return None
        window = tk.Toplevel(self.root)
        window.title(title)
        window.transient(self.root)
        window.resizable(False, True)
        ttk.Label(window, text=prompt, padding=(8, 8)).pack(fill="x")
        frame = ttk.Frame(window, padding=(8, 0, 8, 8))
        frame.pack(fill="both", expand=True)
        listbox = tk.Listbox(
            frame, width=60, height=min(16, len(items)), exportselection=False
        )
        scroll = ttk.Scrollbar(frame, orient="vertical", command=listbox.yview)
        listbox.configure(yscrollcommand=scroll.set)
        for label, _value in items:
            listbox.insert("end", label)
        listbox.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        result: dict[str, Any] = {"value": None}

        def accept(_event=None) -> None:
            selection = listbox.curselection()
            if not selection:
                return
            result["value"] = items[int(selection[0])][1]
            window.destroy()

        def cancel(_event=None) -> None:
            window.destroy()

        buttons = ttk.Frame(window, padding=(8, 0, 8, 8))
        buttons.pack(fill="x")
        ttk.Button(buttons, text="取消", command=cancel).pack(side="right")
        ttk.Button(buttons, text="确定", command=accept).pack(side="right", padx=(0, 4))
        listbox.selection_set(0)
        listbox.activate(0)
        listbox.focus_set()
        listbox.bind("<Double-1>", accept)
        window.bind("<Return>", accept)
        window.bind("<Escape>", cancel)
        window.protocol("WM_DELETE_WINDOW", window.destroy)
        window.update_idletasks()
        window.grab_set()
        self.root.wait_window(window)
        return result["value"]

    def _open_selected_tag(self) -> None:
        if self.conn is None:
            return
        selection = self.tag_list.curselection()
        if not selection:
            return
        index = int(selection[0])
        if index >= len(self._tag_ids):
            return
        tag_id = self._tag_ids[index]
        try:
            page = service.tag_page(self.conn, tag_id)
        except Exception as exc:
            self._rollback_quietly()
            messagebox.showerror("读取标签失败", str(exc), parent=self.root)
            return
        if not page:
            return
        window = tk.Toplevel(self.root)
        window.title(f"标签：{page['tag']['tag_name']}")
        window.geometry("700x400")
        window.transient(self.root)
        frame = ttk.Frame(window, padding=8)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text=f"文件 {len(page['files'])} 个（双击打开）").pack(anchor="w", pady=(0, 6))
        tree = ttk.Treeview(frame, columns=("name", "path"), show="headings")
        tree.heading("name", text="名称")
        tree.heading("path", text="相对路径")
        tree.column("name", width=260)
        tree.column("path", width=400)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        for row in page["files"]:
            tree.insert("", "end", iid=f"tagfile:{row['file_id']}", values=(row["original_name"] or row["rel_path"], row["rel_path"]))
        def open_selected(_event=None) -> None:
            selected = tree.focus()
            if not selected.startswith("tagfile:"):
                return
            try:
                file_id = int(selected.split(":", 1)[1])
                file_page = service.file_page(self.conn, file_id)
            except Exception as exc:
                messagebox.showerror("打开失败", str(exc), parent=window)
                return
            if not file_page:
                return
            target = file_path(file_page["file"]["root_key"], file_page["file"]["rel_path"])
            if not target.is_file():
                messagebox.showinfo("文件不存在", f"磁盘上找不到：\n{target}", parent=window)
                return
            window.destroy()
            self.open_file(target)
        tree.bind("<Double-1>", open_selected)

    # -- search -------------------------------------------------------
    def _search(self) -> None:
        query = self.search_var.get().strip()
        if not query:
            return
        result: dict[str, Any] = {"files": [], "tags": []}
        if self.conn is not None:
            try:
                result = service.basic_search(self.conn, query)
            except Exception as exc:
                self._rollback_quietly()
                messagebox.showerror("搜索失败", str(exc), parent=self.root)
                return
        content = search_contents(self.roots, query)
        self._show_search_results(query, result, content)

    def _show_search_results(
        self,
        query: str,
        result: dict[str, Any],
        content: list[ContentHit] | None = None,
    ) -> None:
        content = content or []
        window = tk.Toplevel(self.root)
        window.title(f"搜索：{query}")
        window.geometry("760x460")
        window.transient(self.root)
        frame = ttk.Frame(window, padding=8)
        frame.pack(fill="both", expand=True)
        ttk.Label(
            frame,
            text=(
                f"文件 {len(result.get('files', []))} · "
                f"标签 {len(result.get('tags', []))} · "
                f"正文 {len(content)}（双击打开）"
            ),
        ).pack(anchor="w", pady=(0, 6))
        columns = ("kind", "name", "detail")
        tree = ttk.Treeview(frame, columns=columns, show="headings")
        tree.heading("kind", text="类型")
        tree.heading("name", text="名称")
        tree.heading("detail", text="位置 / 备注")
        tree.column("kind", width=70, stretch=False)
        tree.column("name", width=260)
        tree.column("detail", width=390)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        for row in result.get("files", []):
            tree.insert(
                "",
                "end",
                iid=f"file:{row['file_id']}",
                values=("文件", row["original_name"] or row["rel_path"], row["rel_path"]),
            )
        for row in result.get("tags", []):
            tree.insert(
                "",
                "end",
                iid=f"tag:{row['tag_id']}",
                values=("标签", row["tag_name"], row.get("tag_info") or ""),
            )
        self._content_hits = content
        for index, hit in enumerate(content):
            tree.insert(
                "",
                "end",
                iid=f"content:{index}",
                values=("正文", f"{hit.path.name}:{hit.line_number}", hit.line),
            )
        tree.bind("<Double-1>", lambda _event: self._open_search_result(tree, window))

    def _open_search_result(self, tree: Any, window: Any) -> None:
        selection = tree.focus()
        if not selection or ":" not in selection:
            return
        kind, raw_id = selection.split(":", 1)
        try:
            ident = int(raw_id)
        except ValueError:
            return
        if kind == "content":
            if 0 <= ident < len(self._content_hits):
                hit = self._content_hits[ident]
                window.destroy()
                if hit.path.is_file():
                    self.open_file(hit.path)
                else:
                    messagebox.showinfo("文件不存在", str(hit.path), parent=self.root)
            return
        if kind == "tag":
            for index, tag_id in enumerate(self._tag_ids):
                if tag_id == ident:
                    self.tag_list.selection_clear(0, "end")
                    self.tag_list.selection_set(index)
                    self.tag_list.see(index)
                    break
            self._set_status("已在左下角选中标签；双击标签可查看文件")
            window.destroy()
            return
        if self.conn is None:
            return
        try:
            page = service.file_page(self.conn, ident)
        except Exception as exc:
            messagebox.showerror("打开失败", str(exc), parent=self.root)
            return
        if not page:
            messagebox.showinfo("文件不存在", "数据库中没有这个文件记录。", parent=self.root)
            return
        row = page["file"]
        target = file_path(row["root_key"], row["rel_path"])
        if not target.is_file():
            messagebox.showinfo("文件不存在", f"磁盘上找不到：\n{target}", parent=self.root)
            return
        window.destroy()
        self.open_file(target)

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
    parser.add_argument(
        "--stop-embedded", action="store_true", help="停止内置 PostgreSQL 后退出"
    )
    args = parser.parse_args(argv)
    if args.doctor:
        from category_app import doctor

        return doctor.main()
    if args.stop_embedded:
        manager = embedded_db.EmbeddedPostgres.discover()
        if manager is None:
            print("当前安装没有内置 PostgreSQL。", file=sys.stderr)
            return 1
        manager.stop()
        return 0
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
