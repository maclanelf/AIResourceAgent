from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from aira import __version__, sevenzip
from aira.config import get_settings
from aira.gui.config_tab import ConfigTab
from aira.gui.monitor_tab import MonitorTab


class Application:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(f"AIResourceAgent {__version__} - 智能资源解压")
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        width = min(1180, max(980, screen_w - 60))
        height = min(820, max(620, screen_h - 80))
        left = max(0, (screen_w - width) // 2)
        top = max(0, (screen_h - height) // 2 - 12)
        self.root.geometry(f"{width}x{height}+{left}+{top}")
        self.root.minsize(min(980, width), min(620, height))
        self.root.configure(background="#eef2f7")

        self._setup_style()
        self._build_header()
        self._build_tabs()
        self.update_header()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(500, self._auto_start)

    def _setup_style(self) -> None:
        style = ttk.Style(self.root)
        try:
            if "vista" in style.theme_names():
                style.theme_use("vista")
        except tk.TclError:
            pass
        try:
            style.configure(".", font=("Microsoft YaHei UI", 10))
            style.configure("TNotebook.Tab", padding=(18, 7), font=("Microsoft YaHei UI", 10))
            style.configure("TLabelframe.Label", font=("Microsoft YaHei UI", 10, "bold"))
            style.configure("TButton", padding=(10, 4))
        except tk.TclError:
            pass

    def _build_header(self) -> None:
        header = tk.Frame(self.root, background="#0f172a", height=82)
        header.pack(fill="x")
        header.pack_propagate(False)

        text_frame = tk.Frame(header, background="#0f172a")
        text_frame.pack(side="left", padx=24, pady=12)
        tk.Label(
            text_frame,
            text="AIResourceAgent",
            background="#0f172a",
            foreground="#f8fafc",
            font=("Microsoft YaHei UI", 19, "bold"),
        ).pack(anchor="w")
        tk.Label(
            text_frame,
            text="智能解压 · 目录事件监控 · WebDAV 上传",
            background="#0f172a",
            foreground="#94a3b8",
            font=("Microsoft YaHei UI", 9),
        ).pack(anchor="w")

        right = tk.Frame(header, background="#0f172a")
        right.pack(side="right", padx=24)
        self.header_model_var = tk.StringVar(value="")
        self.header_status_var = tk.StringVar(value="")
        tk.Label(
            right,
            textvariable=self.header_model_var,
            background="#0f172a",
            foreground="#e2e8f0",
            font=("Microsoft YaHei UI", 10),
        ).pack(anchor="e")
        tk.Label(
            right,
            textvariable=self.header_status_var,
            background="#0f172a",
            foreground="#64748b",
            font=("Microsoft YaHei UI", 8),
        ).pack(anchor="e", pady=(3, 0))

    def _build_tabs(self) -> None:
        container = ttk.Frame(self.root, padding=(14, 12, 14, 10))
        container.pack(fill="both", expand=True)
        self.notebook = ttk.Notebook(container)
        self.notebook.pack(fill="both", expand=True)

        self.monitor_tab = MonitorTab(self.notebook, self)
        self.config_tab = ConfigTab(self.notebook, self)
        self.notebook.add(self.monitor_tab, text="  运行监控  ")
        self.notebook.add(self.config_tab, text="  配置  ")
        self.notebook.select(self.monitor_tab)

    def update_header(self) -> None:
        settings = get_settings()
        model = settings.model or "未设置模型"
        self.header_model_var.set(f"模型: {model}")
        api_status = "已配置 API Key" if settings.openai_api_key.strip() else "未配置 API Key"
        try:
            seven = sevenzip.status(settings)
            seven_status = (
                f"7-Zip {seven.get('version') or '可用'}"
                if seven.get("available")
                else "7-Zip 未安装"
            )
        except Exception:
            seven_status = "7-Zip 未知"
        self.header_status_var.set(f"{api_status} · {seven_status} · v{__version__}")

    def select_config_tab(self) -> None:
        self.notebook.select(self.config_tab)

    def _auto_start(self) -> None:
        settings = get_settings()
        if not settings.auto_monitor:
            return
        if not settings.openai_api_key.strip():
            self.monitor_tab.log(
                "信息", "已启用启动后自动监控，但未配置 API Key，监控未自动启动。"
            )
            return
        self.monitor_tab.start_monitoring(auto=True)

    def on_config_saved(self) -> None:
        self.update_header()
        self.config_tab.refresh_model_values()
        self.monitor_tab.on_config_saved()

    def _on_close(self) -> None:
        try:
            self.monitor_tab.shutdown()
        except Exception:
            pass
        self.root.destroy()


def _enable_dpi_awareness() -> None:
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            import ctypes

            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def main() -> None:
    _enable_dpi_awareness()
    root = tk.Tk()
    Application(root)
    root.mainloop()


if __name__ == "__main__":
    main()
