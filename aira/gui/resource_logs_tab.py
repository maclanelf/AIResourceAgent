from __future__ import annotations

import json
import tkinter as tk
from tkinter import ttk

from aira.config import get_settings
from aira.resource_log import ResourceLogStore


class ResourceLogsTab(ttk.Frame):
    PAGE_SIZE = 5

    def __init__(self, master) -> None:
        super().__init__(master, padding=12)
        self.store = ResourceLogStore(get_settings().workdir_path / ".aira" / "resource_logs.sqlite3")
        self._pages = {"全部": 0, "失败": 0}
        self._rows: list[dict[str, str]] = []
        self._build()
        self.refresh()

    def _build(self) -> None:
        toolbar = ttk.Frame(self)
        toolbar.pack(fill="x", pady=(0, 8))
        ttk.Label(toolbar, text="资源名称").pack(side="left")
        self.query_var = tk.StringVar()
        entry = ttk.Entry(toolbar, textvariable=self.query_var, width=32)
        entry.pack(side="left", padx=(8, 6))
        entry.bind("<Return>", lambda _event: self.refresh())
        ttk.Button(toolbar, text="查询", command=self.refresh).pack(side="left")
        ttk.Button(toolbar, text="刷新", command=self.refresh).pack(side="left", padx=6)

        self.subtabs = ttk.Notebook(self)
        self.subtabs.pack(fill="both", expand=True)
        self.tables: dict[str, ttk.Treeview] = {}
        self.page_labels: dict[str, ttk.Label] = {}
        for name in ("全部", "失败"):
            frame = ttk.Frame(self.subtabs, padding=(0, 8, 0, 0))
            self.subtabs.add(frame, text=name)
            self._build_table(frame, name)
        self.subtabs.bind("<<NotebookTabChanged>>", self._tab_changed)

        detail = ttk.Panedwindow(self, orient="vertical")
        detail.pack(fill="both", expand=True, pady=(8, 0))
        current_frame = ttk.LabelFrame(detail, text="本次解压日志", padding=6)
        history_frame = ttk.LabelFrame(detail, text="历史解压日志", padding=6)
        self.current_text = self._text_area(current_frame)
        history_split = ttk.Panedwindow(history_frame, orient="horizontal")
        history_split.pack(fill="both", expand=True)
        keys_frame = ttk.Frame(history_split)
        self.history_keys = tk.Listbox(keys_frame, exportselection=False, width=20)
        keys_scroll = ttk.Scrollbar(keys_frame, orient="vertical", command=self.history_keys.yview)
        self.history_keys.configure(yscrollcommand=keys_scroll.set)
        self.history_keys.pack(side="left", fill="both", expand=True)
        keys_scroll.pack(side="right", fill="y")
        self.history_keys.bind("<<ListboxSelect>>", self._show_history_entry)
        self.history_text = self._text_area(history_split)
        history_split.add(keys_frame, weight=1)
        history_split.add(self.history_text, weight=4)
        detail.add(current_frame, weight=1)
        detail.add(history_frame, weight=1)

    def _build_table(self, parent: ttk.Frame, name: str) -> None:
        columns = ("index", "directory", "resource", "status", "updated")
        tree = ttk.Treeview(parent, columns=columns, show="headings", height=self.PAGE_SIZE)
        self.tables[name] = tree
        tree.heading("index", text="序号")
        tree.heading("directory", text="监控目录")
        tree.heading("resource", text="资源名称")
        tree.heading("status", text="解压状态")
        tree.heading("updated", text="最近更新")
        tree.column("index", width=55, anchor="center", stretch=False)
        tree.column("directory", width=280, anchor="w")
        tree.column("resource", width=280, anchor="w")
        tree.column("status", width=100, anchor="center")
        tree.column("updated", width=170, anchor="center")
        scrollbar = ttk.Scrollbar(parent, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scrollbar.set)
        tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="left", fill="y")
        tree.bind("<<TreeviewSelect>>", self._show_selected)

        pagination = ttk.Frame(parent)
        pagination.pack(fill="x", pady=(6, 0))
        ttk.Button(pagination, text="上一页", command=lambda: self._change_page(name, -1)).pack(side="left")
        label = ttk.Label(pagination, anchor="center")
        label.pack(side="left", fill="x", expand=True)
        self.page_labels[name] = label
        ttk.Button(pagination, text="下一页", command=lambda: self._change_page(name, 1)).pack(side="right")

    def _active_tab(self) -> str:
        return self.subtabs.tab(self.subtabs.select(), "text")

    def _tab_changed(self, _event=None) -> None:
        self._render_table(self._active_tab())

    def _change_page(self, name: str, delta: int) -> None:
        rows = self._rows_for_tab(name)
        max_page = max(0, (len(rows) - 1) // self.PAGE_SIZE)
        self._pages[name] = min(max_page, max(0, self._pages[name] + delta))
        self._render_table(name)

    def _rows_for_tab(self, name: str) -> list[dict[str, str]]:
        if name == "失败":
            return [row for row in self._rows if row["status"] == "失败"]
        return self._rows

    def _render_table(self, name: str) -> None:
        tree = self.tables[name]
        rows = self._rows_for_tab(name)
        max_page = max(0, (len(rows) - 1) // self.PAGE_SIZE)
        self._pages[name] = min(self._pages[name], max_page)
        start = self._pages[name] * self.PAGE_SIZE
        for item in tree.get_children():
            tree.delete(item)
        for index, row in enumerate(rows[start:start + self.PAGE_SIZE], start=start + 1):
            item_id = f"{row['monitor_directory']}\0{row['resource_name']}"
            tree.insert("", "end", iid=item_id, values=(
                index, row["monitor_directory"], row["resource_name"], row["status"], row["updated_at"],
            ))
        self.page_labels[name].configure(
            text=f"第 {self._pages[name] + 1}/{max_page + 1} 页，共 {len(rows)} 条"
        )

    @staticmethod
    def _text_area(parent) -> tk.Text:
        text = tk.Text(parent, height=7, wrap="word", state="disabled", font=("Consolas", 9),
                       background="#f1f4f8", foreground="#172238", relief="flat", padx=8, pady=6)
        scroll = ttk.Scrollbar(parent, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        return text

    def refresh(self) -> None:
        tree = self.tables[self._active_tab()]
        selected = tree.selection()
        selected_id = selected[0] if selected else None
        self._rows = self.store.search(self.query_var.get())
        for name in self.tables:
            self._render_table(name)
        if selected_id and tree.exists(selected_id):
            tree.selection_set(selected_id)
            self._show_selected()

    def _show_selected(self, _event=None) -> None:
        selection = self.tables[self._active_tab()].selection()
        if not selection:
            return
        values = self.tables[self._active_tab()].item(selection[0], "values")
        directory, name = values[1], values[2]
        row = self.store.get(directory, name)
        if row is None:
            return
        history = json.loads(row["history_log"] or "{}")
        self._history = history
        self.history_keys.delete(0, "end")
        self._history_key_list = sorted(history, reverse=True)
        self.history_keys.configure(font=("TkDefaultFont", 10, "bold"))
        for key in self._history_key_list:
            self.history_keys.insert("end", key)
        self._set_text(self.current_text, row["current_log"])
        self._set_text(self.history_text, "")
        if self._history_key_list:
            self.history_keys.selection_set(0)
            self._show_history_entry()

    def _show_history_entry(self, _event=None) -> None:
        selection = self.history_keys.curselection()
        if selection:
            key = self._history_key_list[selection[0]]
            self._set_text(self.history_text, self._history.get(key, ""))

    @staticmethod
    def _set_text(widget: tk.Text, value: str) -> None:
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", value)
        widget.configure(state="disabled")
