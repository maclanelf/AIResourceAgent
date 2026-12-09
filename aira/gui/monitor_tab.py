from __future__ import annotations

import math
import queue
import threading
import tkinter as tk
import time
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Callable

from aira.config import get_settings
from aira.gui.runner import UnpackJobRunner
from aira.gui.watcher import ArchiveWatcher

LOG_TAGS = {
    "信息": "#cbd5e1",
    "发现": "#93c5fd",
    "等待": "#fbbf24",
    "触发": "#c084fc",
    "任务": "#e5e7eb",
    "工具": "#5eead4",
    "进度": "#38bdf8",
    "完成": "#86efac",
    "清理": "#f9a8d4",
    "错误": "#fca5a5",
    "开始": "#86efac",
    "停止": "#94a3b8",
    "扫描": "#93c5fd",
}


def _blend_color(start: str, end: str, ratio: float) -> str:
    ratio = max(0.0, min(1.0, ratio))
    start_rgb = [int(start[index : index + 2], 16) for index in (1, 3, 5)]
    end_rgb = [int(end[index : index + 2], 16) for index in (1, 3, 5)]
    values = [
        round(first + (second - first) * ratio)
        for first, second in zip(start_rgb, end_rgb)
    ]
    return "#" + "".join(f"{value:02x}" for value in values)


class MonitorTab(ttk.Frame):
    def __init__(self, master, app) -> None:
        super().__init__(master, padding=14)
        self.app = app
        self.watchers: list[ArchiveWatcher] = []
        self.runner: UnpackJobRunner | None = None
        self.running = False
        self.triggered = 0
        self.succeeded = 0
        self.failed = 0
        self.active_jobs = 0
        self._pulse_after_id: str | None = None
        self._pulse_phase = 0.0
        self._ui_queue: queue.Queue[Callable[[], None]] = queue.Queue()
        self.status_var = tk.StringVar(value="已停止")
        self.stats_var = tk.StringVar(value="已触发 0 · 成功 0 · 失败 0")
        self._output_ignores: set[Path] = set()
        self._build()
        self.after(100, self._drain_ui)
        self.log("信息", "就绪。请先在“配置”页设置模型与目录，然后点击“开始监控”。")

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
            text="按一级子目录处理；已有文件可点“立即扫描”补处理",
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

    def _set_running_ui(self, running: bool) -> None:
        self.running = running
        self.toggle_button.configure(text="停止监控" if running else "开始监控")
        self.status_var.set("● 监控中" if running else "已停止")
        self.status_label.configure(foreground="#16a34a" if running else "#94a3b8")
        self._sync_indicator()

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

    def _cancel_pulse(self) -> None:
        if self._pulse_after_id is None:
            return
        try:
            self.after_cancel(self._pulse_after_id)
        except tk.TclError:
            pass
        self._pulse_after_id = None

    def _sync_indicator(self) -> None:
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        if not self.running:
            self._cancel_pulse()
            self._set_indicator_dot("#ef4444", 3.6)
            return
        if self.active_jobs > 0:
            if self._pulse_after_id is None:
                self._pulse_phase = 0.0
                self._pulse()
            return
        self._cancel_pulse()
        self._set_indicator_dot("#22c55e", 3.6)

    def _pulse(self) -> None:
        self._pulse_after_id = None
        if not self.running or self.active_jobs <= 0:
            self._sync_indicator()
            return
        self._pulse_phase += 0.3
        ratio = (math.sin(self._pulse_phase) + 1.0) / 2.0
        self._set_indicator_dot(
            _blend_color("#15803d", "#4ade80", ratio),
            2.4 + ratio * 2.6,
        )
        self._pulse_after_id = self.after(70, self._pulse)

    def destroy(self) -> None:
        self._cancel_pulse()
        super().destroy()

    def _update_stats(self) -> None:
        active = f" · 处理中 {self.active_jobs}" if self.active_jobs else ""
        self.stats_var.set(
            f"已触发 {self.triggered} · 成功 {self.succeeded} · 失败 {self.failed}{active}"
        )

    def toggle_monitoring(self) -> None:
        if self.running:
            self.stop_monitoring()
        else:
            self.start_monitoring()

    def _make_watchers(self, settings) -> list[ArchiveWatcher]:
        watchers: list[ArchiveWatcher] = []
        for directory in settings.watch_dir_paths:
            watchers.append(
                ArchiveWatcher(
                    directory=directory,
                    stable_seconds=settings.watch_stable_seconds,
                    on_ready=self._archive_ready,
                    on_event=self.log,
                    ignore_dirs=[
                        settings.workdir_path / ".aira",
                        *self._output_ignores,
                    ],
                    exclude_keywords=settings.watch_exclude_list,
                    recursive=True,
                )
            )
        return watchers

    def _register_output_dir(self, path: Path) -> None:
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path
        self._output_ignores.add(resolved)
        for watcher in self.watchers:
            watcher.add_ignore_dir(resolved)

    def _ignore_internal_move(self, path: Path, signature: tuple[int, int]) -> None:
        for watcher in self.watchers:
            watcher.ignore_internal_move(path, signature)

    def start_monitoring(self, auto: bool = False) -> None:
        if self.running:
            return
        settings = get_settings()
        if not settings.openai_api_key.strip():
            self.log("错误", "未配置 OPENAI_API_KEY，无法调用解压 Agent。")
            if auto:
                return
            messagebox.showwarning(
                "未配置大模型",
                "请先在“配置”页填写 OPENAI_API_KEY 与模型名称。",
            )
            self.app.select_config_tab()
            return
        try:
            settings.ensure_workdir()
            directories = settings.ensure_watch_dirs()
            watchers = self._make_watchers(settings)
            started: list[ArchiveWatcher] = []
            try:
                for watcher in watchers:
                    watcher.start()
                    started.append(watcher)
            except Exception:
                for watcher in started:
                    watcher.stop()
                raise
            self.watchers = started
            self.runner = UnpackJobRunner(
                log=self.log,
                on_done=self._job_done,
                on_output_dir=self._register_output_dir,
                on_job_start=self._job_started,
                on_internal_move=self._ignore_internal_move,
            )
        except Exception as exc:
            self.log("错误", f"启动监控失败: {type(exc).__name__}: {exc}")
            if not auto:
                messagebox.showerror("启动失败", str(exc))
            return

        self.triggered = 0
        self.succeeded = 0
        self.failed = 0
        self._update_stats()
        self._set_running_ui(True)
        self.log(
            "开始",
            f"已监控 {len(directories)} 个目录，文件稳定阈值 {settings.watch_stable_seconds:g} 秒。",
        )
        threading.Thread(target=self._scan_existing_safe, daemon=True).start()

    def stop_monitoring(self, show_log: bool = True) -> None:
        runner = self.runner
        self.runner = None
        watchers = self.watchers
        self.watchers = []
        for watcher in watchers:
            watcher.stop()
        if runner is not None:
            runner.stop()
        self._set_running_ui(False)
        if show_log:
            self.log("停止", "监控已停止；正在执行的任务会完成当前步骤。")

    def _restart_watchers(self) -> None:
        if not self.running:
            return
        try:
            settings = get_settings()
            for watcher in self.watchers:
                watcher.stop()
            self.watchers = []
            settings.ensure_watch_dirs()
            watchers = self._make_watchers(settings)
            for watcher in watchers:
                watcher.start()
            self.watchers = watchers
            self.log("信息", "配置已更新，事件监控已重启。")
        except Exception as exc:
            self.log("错误", f"重启监控失败: {exc}")
            self.stop_monitoring(show_log=False)

    def on_config_saved(self) -> None:
        self._restart_watchers()

    def _archive_ready(self, primary: Path) -> None:
        runner = self.runner
        if runner is None or not runner.submit(primary):
            raise RuntimeError("解压任务队列未启动或已停止")

        def mark() -> None:
            self.triggered += 1
            self._update_stats()

        self._post(mark)

    def _job_started(self, primary: Path) -> None:
        def mark() -> None:
            self.active_jobs += 1
            self._sync_indicator()
            self._update_stats()

        self._post(mark)

    def _job_done(self, primary: Path, success: bool, summary: str) -> None:
        for watcher in self.watchers:
            watcher.release(primary)

        def mark() -> None:
            if success:
                self.succeeded += 1
            else:
                self.failed += 1
            self.active_jobs = max(0, self.active_jobs - 1)
            self._sync_indicator()
            self._update_stats()

        self._post(mark)
        if success:
            self.log("完成", f"{primary.name} 处理结束。")
        else:
            self.log(
                "错误",
                f"{primary.name} 处理失败: {summary[:2000]}（修复问题后可点击“立即扫描”重试）",
            )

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
        if self._pulse_after_id is not None:
            self._cancel_pulse()
