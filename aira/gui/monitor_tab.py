from __future__ import annotations

import queue
import math
import threading
import tkinter as tk
import time
from datetime import date
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Callable

from aira.config import get_settings
from aira.gui.watcher import ArchiveWatcher
from aira.pipeline import ResourcePipeline
from aira.resource_log import ResourceLogStore

LOG_TAGS = {
    "信息": "#cbd5e1",
    "发现": "#93c5fd",
    "等待": "#fbbf24",
    "错误": "#fca5a5",
    "开始": "#86efac",
    "停止": "#94a3b8",
    "扫描": "#93c5fd",
}


class MonitorTab(ttk.Frame):
    def __init__(self, master) -> None:
        super().__init__(master, padding=14)
        self.watchers: list[ArchiveWatcher] = []
        self.running = False
        self.detected = 0
        self._ui_queue: queue.Queue[Callable[[], None]] = queue.Queue()
        self._extracting = False
        self._pulse_step = 0
        self._indicator_after_id = None
        self._log_dir = get_settings().workdir_path / "logs"
        self._log_dir.mkdir(parents=True, exist_ok=True)
        self._log_date = date.today()
        self._log_path = self._log_dir / f"{self._log_date.isoformat()}.log"
        resource_logs = ResourceLogStore(get_settings().workdir_path / ".aira" / "resource_logs.sqlite3")
        self._pipeline = ResourcePipeline(self.log, self._set_extracting, resource_logs)
        self._cancelled = threading.Event()
        self.status_var = tk.StringVar(value="已停止")
        self.stats_var = tk.StringVar(value="已检测 0")
        self._build()
        self.after(100, self._drain_ui)
        self.log("信息", "配置监控目录后，可启动监控或扫描现有文件。")

    def _build(self) -> None:
        header = ttk.Frame(self)
        header.pack(fill="x", pady=(0, 10))

        title = ttk.Label(header, text="目录事件监控", font=("Microsoft YaHei UI", 15, "bold"))
        title.pack(side="left")
        self.status_label = ttk.Label(
            header, textvariable=self.status_var, foreground="#94a3b8"
        )
        self.status_label.pack(side="left", padx=(14, 0))

        self.toggle_button = ttk.Button(
            header, text="开始监控", command=self.toggle_monitoring, width=12
        )
        self.toggle_button.pack(side="right")

        toolbar = ttk.Frame(self)
        toolbar.pack(fill="x", pady=(0, 8))
        ttk.Button(toolbar, text="立即扫描", command=self.scan_existing).pack(
            side="left"
        )
        ttk.Label(
            toolbar,
            text="按一级子目录串行分析、平铺、改名和分层解压",
            foreground="#94a3b8",
        ).pack(side="left", padx=(16, 0))
        ttk.Label(toolbar, textvariable=self.stats_var, foreground="#64748b").pack(
            side="right"
        )

        log_frame = ttk.LabelFrame(self, text="运行日志", padding=(8, 8))
        log_frame.pack(fill="both", expand=True)
        log_frame.rowconfigure(1, weight=1)
        log_frame.columnconfigure(0, weight=1)

        log_header = ttk.Frame(log_frame)
        log_header.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 4))
        ttk.Label(log_header, text="实时输出", foreground="#94a3b8").pack(side="left")

        self.log_indicator = tk.Canvas(
            log_header,
            width=20,
            height=20,
            background=self._panel_bg(),
            highlightthickness=0,
            borderwidth=0,
        )
        self.log_indicator.pack(side="right")
        self._indicator_dot = self.log_indicator.create_oval(
            7, 7, 13, 13, fill="#ef4444", outline=""
        )
        self._sync_indicator()

        self.log_text = tk.Text(
            log_frame,
            height=18,
            wrap="word",
            state="disabled",
            borderwidth=0,
            highlightthickness=0,
            background="#0f172a",
            foreground="#e2e8f0",
            insertbackground="#e2e8f0",
            font=("Consolas", 9),
            padx=10,
            pady=8,
        )
        scrollbar = ttk.Scrollbar(log_frame, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scrollbar.set)
        self.log_text.grid(row=1, column=0, sticky="nsew")
        scrollbar.grid(row=1, column=1, sticky="ns")
        for tag, color in LOG_TAGS.items():
            self.log_text.tag_configure(tag, foreground=color)
        self.log_text.tag_configure("time", foreground="#64748b")
        self._load_today_log()

    def _panel_bg(self) -> str:
        style = ttk.Style()
        for name in ("TLabelframe", "TFrame"):
            try:
                color = style.lookup(name, "background")
            except tk.TclError:
                color = ""
            if color:
                return color
        return "#f0f0f0"

    def _post(self, callback: Callable[[], None]) -> None:
        self._ui_queue.put(callback)

    def _drain_ui(self) -> None:
        try:
            while True:
                callback = self._ui_queue.get_nowait()
                try:
                    callback()
                except Exception:
                    pass
        except queue.Empty:
            pass
        self.after(100, self._drain_ui)

    def log(self, level: str, message: str) -> None:
        timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{timestamp}] [{level}] {message.strip()}\n"
        try:
            today = date.today()
            if today != self._log_date:
                self._log_date = today
                self._log_path = self._log_dir / f"{today.isoformat()}.log"
            with self._log_path.open("a", encoding="utf-8") as log_file:
                log_file.write(line)
        except OSError:
            pass

        def append() -> None:
            self.log_text.configure(state="normal")
            self.log_text.insert("end", f"[{timestamp}] ", "time")
            self.log_text.insert("end", f"[{level}] ", level)
            self.log_text.insert("end", message.strip() + "\n")
            self.log_text.configure(state="disabled")
            self.log_text.see("end")
            try:
                lines = int(self.log_text.index("end-1c").split(".")[0])
                if lines > 20000:
                    self.log_text.configure(state="normal")
                    self.log_text.delete("1.0", "1000.0")
                    self.log_text.configure(state="disabled")
            except Exception:
                pass

        self._post(append)

    def _load_today_log(self) -> None:
        try:
            content = self._log_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except OSError:
            return
        if not content:
            return
        self.log_text.configure(state="normal")
        self.log_text.insert("end", content)
        self.log_text.configure(state="disabled")
        self.log_text.see("end")

    def _set_running_ui(self, running: bool) -> None:
        self.running = running
        self.toggle_button.configure(text="停止监控" if running else "开始监控")
        self.status_var.set(self._status_text())
        self.status_label.configure(foreground="#16a34a" if running else "#94a3b8")
        self._sync_indicator()

    def _status_text(self) -> str:
        if not self.running:
            return "已停止"
        return "● 解压中" if self._extracting else "● 监控中"

    def _set_indicator_dot(self, color: str, radius: float = 3.0) -> None:
        try:
            if not self.log_indicator.winfo_exists():
                return
            center = 10.0
            self.log_indicator.coords(
                self._indicator_dot,
                center - radius,
                center - radius,
                center + radius,
                center + radius,
            )
            self.log_indicator.itemconfigure(self._indicator_dot, fill=color)
        except tk.TclError:
            pass

    def _sync_indicator(self) -> None:
        self._indicator_after_id = None
        if not self.running:
            self._set_indicator_dot("#ef4444", 3.6)
        elif self._extracting:
            self._pulse_step = (self._pulse_step + 1) % 20
            phase = 0.5 - 0.5 * math.cos(2 * math.pi * self._pulse_step / 20)
            radius = 2.0 + phase * 7.0
            green = int(90 + 160 * phase)
            self._set_indicator_dot(f"#00{green:02x}00", radius)
            self._indicator_after_id = self.after(50, self._sync_indicator)
        else:
            self._set_indicator_dot("#22c55e", 3.6)

    def _set_extracting(self, extracting: bool) -> None:
        self._post(lambda: self._update_extracting(extracting))

    def _update_extracting(self, extracting: bool) -> None:
        self._extracting = extracting
        self.status_var.set(self._status_text())
        if self.running:
            if self._indicator_after_id is not None:
                try:
                    self.after_cancel(self._indicator_after_id)
                except tk.TclError:
                    pass
                self._indicator_after_id = None
            self._pulse_step = 0
            self._sync_indicator()

    def _update_stats(self) -> None:
        self.stats_var.set(f"已检测 {self.detected}")

    def toggle_monitoring(self) -> None:
        if self.running:
            self.stop_monitoring()
        else:
            self.start_monitoring()

    def _make_watchers(self, settings) -> list[ArchiveWatcher]:
        watchers: list[ArchiveWatcher] = []
        cancelled = self._cancelled
        for directory in settings.watch_dir_paths:
            watcher = ArchiveWatcher(
                directory=directory,
                stable_seconds=settings.watch_stable_seconds,
                on_event=self.log,
                ignore_dirs=[settings.workdir_path / ".aira"],
                exclude_keywords=settings.watch_exclude_list,
                recursive=True,
            )
            watcher.on_ready = lambda root, watcher=watcher: self._archive_ready(root, settings, cancelled, watcher)
            watchers.append(watcher)
        return watchers

    def start_monitoring(self, auto: bool = False) -> None:
        if self.running:
            return
        settings = get_settings()
        self._cancelled = threading.Event()
        try:
            directories = settings.ensure_watch_dirs()
            self.watchers = self._make_watchers(settings)
            for watcher in self.watchers:
                watcher.start()
        except Exception as exc:
            self.stop_monitoring(show_log=False)
            self.log("错误", f"启动监控失败: {type(exc).__name__}: {exc}")
            if not auto:
                messagebox.showerror("启动失败", str(exc))
            return

        self.detected = 0
        self._update_stats()
        self._set_running_ui(True)
        self.log(
            "开始",
            f"已监控 {len(directories)} 个目录，文件稳定阈值 {settings.watch_stable_seconds:g} 秒。",
        )
        threading.Thread(target=self._scan_existing_safe, daemon=True).start()

    def stop_monitoring(self, show_log: bool = True) -> None:
        watchers = self.watchers
        self.watchers = []
        self._cancelled.set()
        for watcher in watchers:
            watcher.stop()
        self._set_running_ui(False)
        if show_log:
            self.log("停止", "监控已停止。")

    def _restart_watchers(self) -> None:
        if not self.running:
            return
        try:
            settings = get_settings()
            self._cancelled.set()
            for watcher in self.watchers:
                watcher.stop()
            self.watchers = []
            settings.ensure_watch_dirs()
            self._cancelled = threading.Event()
            self.watchers = self._make_watchers(settings)
            for watcher in self.watchers:
                watcher.start()
            self.log("信息", "配置已更新，事件监控已重启。")
            threading.Thread(target=self._scan_existing_safe, daemon=True).start()
        except Exception as exc:
            self.log("错误", f"重启监控失败: {exc}")
            self.stop_monitoring(show_log=False)

    def on_config_saved(self) -> None:
        self._restart_watchers()

    def _archive_ready(self, primary: Path, settings, cancelled: threading.Event, watcher: ArchiveWatcher) -> None:
        if not self._pipeline.submit(primary, settings, cancelled, lambda: watcher.has_pending(primary)):
            return

        def mark() -> None:
            self.detected += 1
            self._update_stats()

        self._post(mark)
        self.log("信息", f"检测到稳定资源目录: {primary}，已加入串行处理队列")

    def scan_existing(self) -> None:
        if not self.running or not self.watchers:
            messagebox.showinfo("提示", "请先开始监控。")
            return
        threading.Thread(target=self._scan_existing_safe, daemon=True).start()

    def _scan_existing_safe(self) -> None:
        if not self.watchers:
            return
        for watcher in list(self.watchers):
            try:
                watcher.scan_existing()
            except Exception as exc:
                self.log("错误", f"扫描现有文件失败: {exc}")

    def shutdown(self) -> None:
        self.stop_monitoring(show_log=False)
