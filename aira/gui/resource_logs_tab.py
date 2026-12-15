from __future__ import annotations

import json
import tkinter as tk
from tkinter import ttk

from aira.config import get_settings
from aira.resource_log import ResourceLogStore


class ResourceLogsTab(ttk.Frame):
    def __init__(self, master) -> None:
        super().__init__(master, padding=12)
        self.store = ResourceLogStore(get_settings().workdir_path / ".aira" / "resource_logs.sqlite3")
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

        columns = ("index", "directory", "resource", "status", "updated")
        self.tree = ttk.Treeview(self, columns=columns, show="headings", height=9)
        self.tree.heading("index", text="序号")
        self.tree.heading("directory", text="监控目录")
        self.tree.heading("resource", text="资源名称")
        self.tree.heading("status", text="解压状态")
        self.tree.heading("updated", text="最近更新")
        self.tree.column("index", width=55, anchor="center", stretch=False)
        self.tree.column("directory", width=280, anchor="w")
        self.tree.column("resource", width=280, anchor="w")
        self.tree.column("status", width=100, anchor="center")
        self.tree.column("updated", width=170, anchor="center")
        scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="left", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self._show_selected)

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
        selected = self.tree.selection()
        selected_id = selected[0] if selected else None
        for item in self.tree.get_children():
            self.tree.delete(item)
        for index, row in enumerate(self.store.search(self.query_var.get()), start=1):
            item_id = f"{row['monitor_directory']}\0{row['resource_name']}"
            self.tree.insert("", "end", iid=item_id, values=(
                index, row["monitor_directory"], row["resource_name"], row["status"], row["updated_at"],
            ))
        if selected_id and self.tree.exists(selected_id):
            self.tree.selection_set(selected_id)
            self._show_selected()

    def _show_selected(self, _event=None) -> None:
        selection = self.tree.selection()
        if not selection:
            return
        values = self.tree.item(selection[0], "values")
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
