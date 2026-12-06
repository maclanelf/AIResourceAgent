from __future__ import annotations

import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from aira import sevenzip
from aira.config import ENV_FILE, get_settings
from aira.gui.settings_store import (
    MODEL_PRESETS,
    model_history,
    remember_model,
    save_config,
)
from aira.model_api import fetch_available_models
from aira.watch_rules import parse_exclude_keywords, parse_watch_dirs


class ConfigTab(ttk.Frame):
    def __init__(self, master, app) -> None:
        super().__init__(master)
        self.app = app
        self.vars: dict[str, tk.Variable] = {}
        self.model_combo: ttk.Combobox | None = None
        self.refresh_model_button: ttk.Button | None = None
        self.watch_dirs_text: tk.Text | None = None
        self.exclude_text: tk.Text | None = None
        self.status_var = tk.StringVar(value="")
        self.seven_status_var = tk.StringVar(value="7-Zip: 检测中...")
        self._build()
        self.reload()

    def _canvas_bg(self) -> str:
        try:
            return ttk.Style().lookup("TFrame", "background") or "#f0f0f0"
        except Exception:
            return "#f0f0f0"

    def _build(self) -> None:
        bottom = ttk.Frame(self, padding=(14, 10))
        bottom.pack(side="bottom", fill="x")
        ttk.Label(bottom, textvariable=self.status_var, foreground="#666666").pack(
            side="left"
        )
        ttk.Button(bottom, text="保存配置", command=self.save).pack(
            side="right", padx=(6, 0)
        )
        ttk.Button(bottom, text="重新载入", command=self.reload).pack(
            side="right", padx=(6, 0)
        )
        ttk.Button(bottom, text="检测 7-Zip", command=self.check_seven).pack(
            side="right", padx=(6, 0)
        )
        ttk.Label(bottom, textvariable=self.seven_status_var).pack(
            side="right", padx=(0, 16)
        )

        container = ttk.Frame(self)
        container.pack(side="top", fill="both", expand=True)
        self.canvas = tk.Canvas(
            container, highlightthickness=0, borderwidth=0, background=self._canvas_bg()
        )
        scrollbar = ttk.Scrollbar(container, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=scrollbar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        self.inner = ttk.Frame(self.canvas, padding=(14, 12, 18, 12))
        self.window_id = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", self._on_inner_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self.bind_all("<MouseWheel>", self._on_mousewheel, add="+")

        self._build_llm_section()
        self._build_watch_section()
        self._build_policy_section()
        self._build_password_section()
        self._build_seven_section()
        self._build_info_api_section()
        self._build_webdav_section()

    def _on_inner_configure(self, event=None) -> None:
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _on_canvas_configure(self, event) -> None:
        self.canvas.itemconfigure(self.window_id, width=event.width)

    def _on_mousewheel(self, event) -> None:
        if not self.winfo_ismapped():
            return
        try:
            widget = self.winfo_containing(event.x_root, event.y_root)
        except Exception:
            return
        while widget is not None:
            if widget is self:
                self.canvas.yview_scroll(int(-event.delta / 120), "units")
                return
            widget = getattr(widget, "master", None)

    def _section(self, title: str) -> ttk.LabelFrame:
        frame = ttk.LabelFrame(self.inner, text=title, padding=(12, 8))
        frame.pack(fill="x", pady=(0, 10))
        frame.columnconfigure(1, weight=1)
        return frame

    def _entry(
        self,
        parent: ttk.LabelFrame,
        row: int,
        label: str,
        key: str,
        show: str | None = None,
        browse: str | None = None,
        hint: str = "",
    ) -> None:
        var = tk.StringVar()
        self.vars[key] = var
        ttk.Label(parent, text=label).grid(
            row=row, column=0, sticky="w", padx=(0, 10), pady=3
        )
        if browse:
            box = ttk.Frame(parent)
            box.grid(row=row, column=1, sticky="ew", pady=3)
            box.columnconfigure(0, weight=1)
            entry = ttk.Entry(box, textvariable=var, show=show or "")
            entry.grid(row=0, column=0, sticky="ew")
            ttk.Button(
                box,
                text="浏览",
                width=6,
                command=lambda: self._browse(key, browse),
            ).grid(row=0, column=1, padx=(6, 0))
        else:
            entry = ttk.Entry(parent, textvariable=var, show=show or "")
            entry.grid(row=row, column=1, sticky="ew", pady=3)
        if hint:
            ttk.Label(parent, text=hint, foreground="#888888").grid(
                row=row, column=2, sticky="w", padx=(8, 0)
            )

    def _password_entry(
        self,
        parent: ttk.LabelFrame,
        row: int,
        label: str,
        key: str,
        hint: str = "",
    ) -> None:
        var = tk.StringVar()
        self.vars[key] = var
        ttk.Label(parent, text=label).grid(
            row=row, column=0, sticky="w", padx=(0, 10), pady=3
        )
        box = ttk.Frame(parent)
        box.grid(row=row, column=1, sticky="ew", pady=3)
        box.columnconfigure(0, weight=1)
        entry = ttk.Entry(box, textvariable=var, show="*")
        entry.grid(row=0, column=0, sticky="ew")
        visible = tk.BooleanVar(value=False)

        def toggle() -> None:
            entry.configure(show="" if visible.get() else "*")

        ttk.Checkbutton(box, text="显示", variable=visible, command=toggle).grid(
            row=0, column=1, padx=(6, 0)
        )
        if hint:
            ttk.Label(parent, text=hint, foreground="#888888").grid(
                row=row, column=2, sticky="w", padx=(8, 0)
            )

    def _boolean(
        self,
        parent: ttk.LabelFrame,
        row: int,
        label: str,
        key: str,
        hint: str = "",
    ) -> None:
        var = tk.BooleanVar(value=True)
        self.vars[key] = var
        ttk.Label(parent, text=label).grid(
            row=row, column=0, sticky="w", padx=(0, 10), pady=3
        )
        ttk.Checkbutton(parent, variable=var, text="启用").grid(
            row=row, column=1, sticky="w", pady=3
        )
        if hint:
            ttk.Label(parent, text=hint, foreground="#888888").grid(
                row=row, column=2, sticky="w", padx=(8, 0)
            )

    def _build_llm_section(self) -> None:
        section = self._section("大模型")
        self._password_entry(section, 0, "API Key", "OPENAI_API_KEY")
        self._entry(section, 1, "Base URL", "OPENAI_BASE_URL")
        self.vars["MODEL"] = tk.StringVar()
        ttk.Label(section, text="模型名称").grid(
            row=2, column=0, sticky="w", padx=(0, 10), pady=3
        )
        model_box = ttk.Frame(section)
        model_box.grid(row=2, column=1, sticky="ew", pady=3)
        model_box.columnconfigure(0, weight=1)
        self.model_combo = ttk.Combobox(
            model_box,
            textvariable=self.vars["MODEL"],
            values=list(MODEL_PRESETS),
            state="normal",
        )
        self.model_combo.grid(row=0, column=0, sticky="ew")
        self.refresh_model_button = ttk.Button(
            model_box,
            text="刷新模型",
            width=9,
            command=self.refresh_models,
        )
        self.refresh_model_button.grid(row=0, column=1, padx=(6, 0))
        ttk.Label(
            section,
            text="配置 API Key 与 Base URL 后点击刷新",
            foreground="#888888",
        ).grid(row=2, column=2, sticky="w", padx=(8, 0))

    def _build_watch_section(self) -> None:
        section = self._section("监控设置")
        ttk.Label(section, text="监控目录").grid(
            row=0, column=0, sticky="nw", padx=(0, 10), pady=3
        )
        watch_box = ttk.Frame(section)
        watch_box.grid(row=0, column=1, sticky="ew", pady=3)
        watch_box.columnconfigure(0, weight=1)
        self.watch_dirs_text = tk.Text(
            watch_box,
            height=4,
            wrap="none",
            borderwidth=1,
            relief="solid",
            font=("Consolas", 9),
        )
        self.watch_dirs_text.grid(row=0, column=0, sticky="ew")
        watch_scroll = ttk.Scrollbar(
            watch_box, orient="vertical", command=self.watch_dirs_text.yview
        )
        self.watch_dirs_text.configure(yscrollcommand=watch_scroll.set)
        watch_scroll.grid(row=0, column=1, sticky="ns")
        self.watch_dirs_text.bind("<MouseWheel>", self._on_watch_dirs_wheel)
        ttk.Button(
            section,
            text="添加目录",
            width=9,
            command=self._add_watch_dir,
        ).grid(row=0, column=2, sticky="n", padx=(8, 0))
        self._entry(
            section,
            1,
            "文件稳定秒数",
            "WATCH_STABLE_SECONDS",
            hint="时间过短可能解压到未下载完的文件",
        )
        ttk.Label(section, text="排除关键字").grid(
            row=2, column=0, sticky="nw", padx=(0, 10), pady=3
        )
        exclude_box = ttk.Frame(section)
        exclude_box.grid(row=2, column=1, sticky="ew", pady=3)
        exclude_box.columnconfigure(0, weight=1)
        self.exclude_text = tk.Text(
            exclude_box,
            height=8,
            wrap="word",
            borderwidth=1,
            relief="solid",
            font=("Consolas", 9),
        )
        self.exclude_text.grid(row=0, column=0, sticky="ew")
        exclude_scroll = ttk.Scrollbar(
            exclude_box, orient="vertical", command=self.exclude_text.yview
        )
        self.exclude_text.configure(yscrollcommand=exclude_scroll.set)
        exclude_scroll.grid(row=0, column=1, sticky="ns")
        self.exclude_text.bind("<MouseWheel>", self._on_exclude_wheel)
        ttk.Label(
            section,
            text="监控目录每行一个；排除关键字每行一个或逗号分隔，文件名包含即忽略。",
            foreground="#888888",
            wraplength=980,
            justify="left",
        ).grid(row=3, column=0, columnspan=3, sticky="w", pady=(4, 0))
        ttk.Label(
            section,
            text="已内置常见浏览器/百度/夸克/迅雷/115 等下载临时后缀；解压结果默认输出到压缩包所在目录下的同名文件夹。",
            foreground="#888888",
            wraplength=980,
            justify="left",
        ).grid(row=4, column=0, columnspan=3, sticky="w", pady=(2, 0))

    def _add_watch_dir(self) -> None:
        value = filedialog.askdirectory(initialdir=str(Path.home()), mustexist=False)
        if not value or self.watch_dirs_text is None:
            return
        current = self.watch_dirs_text.get("1.0", "end-1c").strip()
        if current:
            self.watch_dirs_text.insert("end", "\n" + value)
        else:
            self.watch_dirs_text.insert("1.0", value)

    def _on_watch_dirs_wheel(self, event) -> str:
        if self.watch_dirs_text is not None:
            self.watch_dirs_text.yview_scroll(int(-event.delta / 120), "units")
        return "break"

    def _build_policy_section(self) -> None:
        section = self._section("启动与清理")
        self._boolean(
            section,
            0,
            "启动后自动开始监控",
            "AUTO_MONITOR",
            hint="软件启动后自动监听配置的目录",
        )
        self._boolean(
            section,
            1,
            "解压成功后源压缩包移入回收站",
            "RECYCLE_EXTRACTED_SOURCES",
            hint="默认开启；解压失败时不会移动源文件",
        )
        self._boolean(
            section,
            2,
            "自动清理杂乱资源",
            "AUTO_CLEAN_JUNK",
            hint="所有压缩包解压完成后，由大模型分析并把推广、广告、无用小文件移入回收站",
        )

    def _on_exclude_wheel(self, event) -> str:
        if self.exclude_text is not None:
            self.exclude_text.yview_scroll(int(-event.delta / 120), "units")
        return "break"

    def _build_password_section(self) -> None:
        section = self._section("密码本")
        self._entry(section, 0, "密码本路径", "PASSWORD_BOOK_PATH", browse="file")
        self._entry(section, 1, "密码本最多尝试", "PASSWORD_BOOK_MAX_CANDIDATES")
        ttk.Label(
            section,
            text="解压出来的文件只要仍是压缩包，就会继续自动解压，不设层数限制。",
            foreground="#888888",
        ).grid(row=2, column=0, columnspan=3, sticky="w", pady=(4, 0))

    def _build_seven_section(self) -> None:
        section = self._section("7-Zip")
        self._entry(section, 0, "7z 可执行文件", "SEVEN_ZIP_PATH", browse="file")
        ttk.Label(
            section,
            text="留空时自动探测；未安装时解压 Agent 会调用 ensure_7z 下载便携版。",
            foreground="#888888",
        ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(4, 0))

    def _build_info_api_section(self) -> None:
        section = self._section("解压信息接口（GET）")
        self._entry(
            section,
            0,
            "接口地址",
            "UNPACK_INFO_API_URL",
            hint="默认追加 ?name=目录名，也可用 {name} 占位",
        )
        self._entry(section, 1, "超时秒数", "UNPACK_INFO_API_TIMEOUT")
        self._boolean(
            section,
            2,
            "自动使用接口密码",
            "UNPACK_INFO_API_AUTO",
            hint="解压时从接口结果中提取密码作为兜底",
        )

    def _build_webdav_section(self) -> None:
        section = self._section("WebDAV（上传 Agent）")
        self._entry(section, 0, "WebDAV 地址", "WEBDAV_URL")
        self._entry(section, 1, "用户名", "WEBDAV_USERNAME")
        self._password_entry(section, 2, "密码", "WEBDAV_PASSWORD")
        self._entry(section, 3, "远端根目录", "WEBDAV_ROOT")
        self._boolean(section, 4, "校验 SSL 证书", "WEBDAV_VERIFY_SSL")
        self._entry(section, 5, "超时秒数", "WEBDAV_TIMEOUT")
        self._entry(section, 6, "并发上传数", "WEBDAV_MAX_WORKERS")
        self._boolean(section, 7, "跳过同大小文件", "WEBDAV_SKIP_EXISTING")

    def _browse(self, key: str, kind: str) -> None:
        current = str(self.vars[key].get()).strip()
        initial = current or str(Path.home())
        try:
            if kind == "dir":
                value = filedialog.askdirectory(initialdir=initial, mustexist=False)
            else:
                value = filedialog.askopenfilename(initialdir=initial)
        except Exception:
            return
        if value:
            self.vars[key].set(value)

    def refresh_model_values(self) -> None:
        if self.model_combo is None:
            return
        current = str(self.vars["MODEL"].get()).strip()
        values = list(
            dict.fromkeys(MODEL_PRESETS + model_history() + ([current] if current else []))
        )
        self.model_combo.configure(values=values)

    def refresh_models(self) -> None:
        api_key = str(self.vars["OPENAI_API_KEY"].get()).strip()
        base_url = str(self.vars["OPENAI_BASE_URL"].get()).strip()
        if not api_key or not base_url:
            messagebox.showwarning("刷新模型", "请先填写 API Key 和 Base URL。")
            return
        if self.refresh_model_button is not None:
            self.refresh_model_button.configure(state="disabled", text="刷新中...")
        self.status_var.set("正在从模型接口获取模型列表...")

        def work() -> None:
            try:
                models = fetch_available_models(base_url, api_key)
            except Exception as exc:
                error = str(exc)
                self.after(0, lambda error=error: self._models_failed(error))
                return
            self.after(0, lambda: self._models_loaded(models))

        threading.Thread(target=work, daemon=True).start()

    def _models_loaded(self, models: list[str]) -> None:
        if self.refresh_model_button is not None:
            self.refresh_model_button.configure(state="normal", text="刷新模型")
        current = str(self.vars["MODEL"].get()).strip()
        values = list(
            dict.fromkeys(
                (models or [])
                + MODEL_PRESETS
                + model_history()
                + ([current] if current else [])
            )
        )
        if self.model_combo is not None:
            self.model_combo.configure(values=values)
        if not current and models:
            self.vars["MODEL"].set(models[0])
        self.status_var.set(f"已获取 {len(models)} 个模型")
        messagebox.showinfo(
            "模型列表",
            f"已获取 {len(models)} 个模型，请在下拉框选择并保存配置。",
        )

    def _models_failed(self, error: str) -> None:
        if self.refresh_model_button is not None:
            self.refresh_model_button.configure(state="normal", text="刷新模型")
        self.status_var.set("获取模型列表失败")
        messagebox.showerror("刷新模型失败", error)

    def reload(self) -> None:
        settings = get_settings()
        mapping = {
            "OPENAI_API_KEY": settings.openai_api_key,
            "OPENAI_BASE_URL": settings.openai_base_url,
            "MODEL": settings.model,
            "WATCH_STABLE_SECONDS": settings.watch_stable_seconds,
            "PASSWORD_BOOK_PATH": settings.password_book_path,
            "PASSWORD_BOOK_MAX_CANDIDATES": settings.password_book_max_candidates,
            "SEVEN_ZIP_PATH": settings.seven_zip_path,
            "UNPACK_INFO_API_URL": settings.unpack_info_api_url,
            "UNPACK_INFO_API_TIMEOUT": settings.unpack_info_api_timeout,
            "WEBDAV_URL": settings.webdav_url,
            "WEBDAV_USERNAME": settings.webdav_username,
            "WEBDAV_PASSWORD": settings.webdav_password,
            "WEBDAV_ROOT": settings.webdav_root,
            "WEBDAV_TIMEOUT": settings.webdav_timeout,
            "WEBDAV_MAX_WORKERS": settings.webdav_max_workers,
        }
        boolean_mapping = {
            "UNPACK_INFO_API_AUTO": settings.unpack_info_api_auto,
            "AUTO_MONITOR": settings.auto_monitor,
            "RECYCLE_EXTRACTED_SOURCES": settings.recycle_extracted_sources,
            "AUTO_CLEAN_JUNK": settings.auto_clean_junk,
            "WEBDAV_VERIFY_SSL": settings.webdav_verify_ssl,
            "WEBDAV_SKIP_EXISTING": settings.webdav_skip_existing,
        }
        for key, value in mapping.items():
            variable = self.vars.get(key)
            if variable is not None:
                variable.set(str(value))
        for key, value in boolean_mapping.items():
            variable = self.vars.get(key)
            if isinstance(variable, tk.BooleanVar):
                variable.set(bool(value))
        if self.watch_dirs_text is not None:
            self.watch_dirs_text.delete("1.0", "end")
            self.watch_dirs_text.insert(
                "1.0", "\n".join(str(path) for path in settings.watch_dir_paths)
            )
        if self.exclude_text is not None:
            self.exclude_text.delete("1.0", "end")
            self.exclude_text.insert("1.0", "\n".join(settings.watch_exclude_list))
        self.refresh_model_values()
        self.status_var.set(f"配置文件: {ENV_FILE}")
        self._refresh_seven_status()

    def _refresh_seven_status(self) -> None:
        try:
            result = sevenzip.status(get_settings())
        except Exception as exc:
            self.seven_status_var.set(f"7-Zip: 检测失败 {exc}")
            return
        if result.get("available"):
            version = result.get("version") or ""
            self.seven_status_var.set(f"7-Zip: 可用 {version}".strip())
        else:
            self.seven_status_var.set("7-Zip: 未安装（解压 Agent 可自动安装）")

    def check_seven(self) -> None:
        result = sevenzip.status(get_settings())
        if result.get("available"):
            messagebox.showinfo(
                "7-Zip",
                f"7-Zip 可用\n\n版本: {result.get('version') or '未知'}\n路径: {result.get('path')}",
            )
        else:
            messagebox.showwarning(
                "7-Zip",
                "未检测到 7-Zip。\n\n解压 Agent 会在 ensure_7z 步骤自动下载便携版；\n"
                "也可以在此页面手动指定 7z.exe 路径。",
            )
        self._refresh_seven_status()

    def _validated(self, key: str, cast, label: str, minimum=None):
        raw = str(self.vars[key].get()).strip()
        try:
            value = cast(raw)
        except (TypeError, ValueError):
            raise ValueError(f"{label} 格式不正确: {raw}") from None
        if minimum is not None and value < minimum:
            raise ValueError(f"{label} 不能小于 {minimum}")
        return raw

    def save(self) -> None:
        try:
            model = str(self.vars["MODEL"].get()).strip()
            if not model:
                raise ValueError("模型名称不能为空")
            base_url = str(self.vars["OPENAI_BASE_URL"].get()).strip()
            if not base_url:
                raise ValueError("Base URL 不能为空")
            watch_dirs = parse_watch_dirs(
                self.watch_dirs_text.get("1.0", "end-1c")
                if self.watch_dirs_text is not None
                else ""
            )
            if not watch_dirs:
                raise ValueError("至少填写一个监控目录")
            exclude_text = (
                self.exclude_text.get("1.0", "end-1c")
                if self.exclude_text is not None
                else ""
            )
            exclude_keywords = ",".join(parse_exclude_keywords(exclude_text))

            self._validated("WATCH_STABLE_SECONDS", float, "文件稳定秒数", 0.5)
            self._validated("PASSWORD_BOOK_MAX_CANDIDATES", int, "密码本最多尝试", 1)
            self._validated("UNPACK_INFO_API_TIMEOUT", int, "接口超时", 1)
            self._validated("WEBDAV_TIMEOUT", int, "WebDAV 超时", 1)
            self._validated("WEBDAV_MAX_WORKERS", int, "并加上传数", 1)

            values = {
                "OPENAI_API_KEY": str(self.vars["OPENAI_API_KEY"].get()).strip(),
                "OPENAI_BASE_URL": base_url,
                "MODEL": model,
                "WATCH_DIRS": ";".join(watch_dirs),
                "WATCH_STABLE_SECONDS": str(
                    self.vars["WATCH_STABLE_SECONDS"].get()
                ).strip(),
                "WATCH_EXCLUDE_KEYWORDS": exclude_keywords,
                "AUTO_MONITOR": bool(self.vars["AUTO_MONITOR"].get()),
                "RECYCLE_EXTRACTED_SOURCES": bool(
                    self.vars["RECYCLE_EXTRACTED_SOURCES"].get()
                ),
                "AUTO_CLEAN_JUNK": bool(self.vars["AUTO_CLEAN_JUNK"].get()),
                "PASSWORD_BOOK_PATH": str(self.vars["PASSWORD_BOOK_PATH"].get()).strip(),
                "PASSWORD_BOOK_MAX_CANDIDATES": str(
                    self.vars["PASSWORD_BOOK_MAX_CANDIDATES"].get()
                ).strip(),
                "SEVEN_ZIP_PATH": str(self.vars["SEVEN_ZIP_PATH"].get()).strip(),
                "UNPACK_INFO_API_URL": str(
                    self.vars["UNPACK_INFO_API_URL"].get()
                ).strip(),
                "UNPACK_INFO_API_TIMEOUT": str(
                    self.vars["UNPACK_INFO_API_TIMEOUT"].get()
                ).strip(),
                "UNPACK_INFO_API_AUTO": bool(self.vars["UNPACK_INFO_API_AUTO"].get()),
                "WEBDAV_URL": str(self.vars["WEBDAV_URL"].get()).strip(),
                "WEBDAV_USERNAME": str(self.vars["WEBDAV_USERNAME"].get()).strip(),
                "WEBDAV_PASSWORD": str(self.vars["WEBDAV_PASSWORD"].get()).strip(),
                "WEBDAV_ROOT": str(self.vars["WEBDAV_ROOT"].get()).strip(),
                "WEBDAV_VERIFY_SSL": bool(
                    self.vars["WEBDAV_VERIFY_SSL"].get()
                ),
                "WEBDAV_TIMEOUT": str(self.vars["WEBDAV_TIMEOUT"].get()).strip(),
                "WEBDAV_MAX_WORKERS": str(
                    self.vars["WEBDAV_MAX_WORKERS"].get()
                ).strip(),
                "WEBDAV_SKIP_EXISTING": bool(
                    self.vars["WEBDAV_SKIP_EXISTING"].get()
                ),
            }
        except ValueError as exc:
            messagebox.showerror("配置错误", str(exc))
            return

        try:
            save_config(values)
        except Exception as exc:
            messagebox.showerror("保存失败", f"{type(exc).__name__}: {exc}")
            return

        remember_model(model)
        self.reload()
        try:
            self.app.on_config_saved()
        except Exception:
            pass
        messagebox.showinfo("配置已保存", f"配置已写入:\n{ENV_FILE}")
