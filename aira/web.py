from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
import time
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from aira import __version__, sevenzip
from aira.config import ENV_FILE, get_settings
from aira.gui.settings_store import MODEL_PRESETS, model_history, remember_model, save_config
from aira.model_api import fetch_available_models
from aira.gui.watcher import ArchiveWatcher
from aira.pipeline import ResourcePipeline
from aira.resource_log import ResourceLogStore

logger = logging.getLogger("aira.web")


class WebService:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.watchers: list[ArchiveWatcher] = []
        self.pipeline: ResourcePipeline | None = None
        self.cancelled = threading.Event()
        self.running = False
        self.detected = 0
        self.logs: list[dict[str, str]] = []
        self.log_date = date.today()
        self.log_dir = get_settings().workdir_path / "logs"
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.log_path = self.log_dir / f"{self.log_date.isoformat()}.log"
        self.resource_logs = ResourceLogStore(
            get_settings().workdir_path / ".aira" / "resource_logs.sqlite3"
        )
        self._new_pipeline()

    def _new_pipeline(self) -> None:
        self.pipeline = ResourcePipeline(self.log, self._set_extracting, self.resource_logs)

    def _set_extracting(self, extracting: bool) -> None:
        self.log("信息", "正在处理资源" if extracting else "资源处理完成")

    def log(self, level: str, message: str) -> None:
        timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
        record = {"time": timestamp, "level": level, "message": message.strip()}
        with self.lock:
            self.logs.append(record)
            self.logs = self.logs[-2000:]
        try:
            today = date.today()
            if today != self.log_date:
                self.log_date = today
                self.log_path = self.log_dir / f"{today.isoformat()}.log"
            with self.log_path.open("a", encoding="utf-8") as file:
                file.write(f"[{timestamp}] [{level}] {message.strip()}\n")
        except OSError:
            logger.exception("无法写入运行日志")

    def _make_watchers(self, settings) -> list[ArchiveWatcher]:
        watchers = []
        cancelled = self.cancelled
        for directory in settings.watch_dir_paths:
            watcher = ArchiveWatcher(
                directory=directory,
                stable_seconds=settings.watch_stable_seconds,
                on_event=self.log,
                ignore_dirs=[settings.workdir_path / ".aira"],
                exclude_keywords=settings.watch_exclude_list,
                recursive=True,
            )
            watcher.on_ready = lambda root, watcher=watcher: self._archive_ready(
                root, settings, cancelled, watcher
            )
            watchers.append(watcher)
        return watchers

    def _archive_ready(self, primary: Path, settings, cancelled, watcher) -> None:
        pipeline = self.pipeline
        if pipeline is None or not pipeline.submit(
            primary, settings, cancelled, lambda: watcher.has_pending(primary)
        ):
            return
        with self.lock:
            self.detected += 1
        self.log("信息", f"检测到稳定资源目录: {primary}，已加入串行处理队列")

    def _scan(self) -> None:
        for watcher in list(self.watchers):
            try:
                watcher.scan_existing()
            except Exception as exc:
                self.log("错误", f"扫描现有文件失败: {exc}")

    def start(self) -> dict[str, Any]:
        with self.lock:
            if self.running:
                return self.status()
            settings = get_settings()
            try:
                directories = settings.ensure_watch_dirs()
                self.cancelled = threading.Event()
                self.watchers = self._make_watchers(settings)
                for watcher in self.watchers:
                    watcher.start()
            except Exception as exc:
                for watcher in self.watchers:
                    watcher.stop()
                self.watchers = []
                self.log("错误", f"启动监控失败: {type(exc).__name__}: {exc}")
                raise
            self.detected = 0
            self.running = True
            self.log("开始", f"已监控 {len(directories)} 个目录，文件稳定阈值 {settings.watch_stable_seconds:g} 秒。")
            threading.Thread(target=self._scan, daemon=True).start()
            return self.status()

    def stop(self) -> dict[str, Any]:
        with self.lock:
            watchers, self.watchers = self.watchers, []
            self.cancelled.set()
            self.running = False
        for watcher in watchers:
            watcher.stop()
        self.log("停止", "监控已停止。")
        return self.status()

    def status(self) -> dict[str, Any]:
        settings = get_settings()
        with self.lock:
            return {
                "running": self.running,
                "extracting": bool(self.pipeline and self.pipeline.busy),
                "detected": self.detected,
                "watch_dirs": [str(path) for path in settings.watch_dir_paths],
                "model": settings.model,
            }

    def scan(self) -> None:
        with self.lock:
            if not self.running or not self.watchers:
                raise HTTPException(status_code=409, detail="请先开始监控")
        threading.Thread(target=self._scan, daemon=True).start()

    def shutdown(self) -> None:
        if self.running:
            self.stop()


class ConfigPayload(BaseModel):
    values: dict[str, Any]


service: WebService | None = None


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global service
    service = WebService()
    if get_settings().auto_monitor:
        try:
            service.start()
        except Exception:
            logger.exception("自动启动监控失败")
    yield
    service.shutdown()
    service = None


app = FastAPI(title="AIResourceAgent", version=__version__, lifespan=lifespan)
STATIC_DIR = Path(__file__).resolve().parent / "web_static"
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def _service() -> WebService:
    if service is None:
        raise HTTPException(status_code=503, detail="服务正在启动")
    return service


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/status")
def get_status():
    current = _service()
    settings = get_settings()
    try:
        zip_status = sevenzip.status(settings)
        zip_text = f"7-Zip {zip_status.get('version') or '可用'}" if zip_status.get("available") else "7-Zip 未安装"
    except Exception:
        zip_text = "7-Zip 未知"
    return {**current.status(), "api_configured": bool(settings.openai_api_key.strip()), "sevenzip": zip_text, "version": __version__}


@app.post("/api/monitor/start")
def start_monitor():
    try:
        return _service().start()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/monitor/stop")
def stop_monitor():
    return _service().stop()


@app.post("/api/monitor/scan")
def scan_monitor():
    _service().scan()
    return {"ok": True}


@app.get("/api/logs")
def get_logs(after: int = 0):
    current = _service()
    with current.lock:
        return {"logs": current.logs[after:], "next": len(current.logs)}


@app.get("/api/resources")
def get_resources(q: str = ""):
    return _service().resource_logs.search(q)[:500]


@app.get("/api/resources/{name}")
def get_resource(name: str):
    rows = _service().resource_logs.search(name)
    row = next((item for item in rows if item["resource_name"] == name), None)
    if row is None:
        raise HTTPException(status_code=404, detail="未找到资源")
    try:
        row["history_log"] = json.loads(row.get("history_log") or "{}")
    except (TypeError, json.JSONDecodeError):
        row["history_log"] = {}
    return row


@app.get("/api/config")
def get_config():
    settings = get_settings()
    return {
        "values": {
            "OPENAI_API_KEY": settings.openai_api_key,
            "OPENAI_BASE_URL": settings.openai_base_url,
            "MODEL": settings.model,
            "LLM_TIMEOUT": settings.llm_timeout,
            "LLM_MAX_RETRIES": settings.llm_max_retries,
            "WATCH_DIRS": "\n".join(str(path) for path in settings.watch_dir_paths),
            "WATCH_STABLE_SECONDS": settings.watch_stable_seconds,
            "WATCH_EXCLUDE_KEYWORDS": "\n".join(settings.watch_exclude_list),
            "AUTO_MONITOR": settings.auto_monitor,
            "RECYCLE_EXTRACTED_SOURCES": settings.recycle_extracted_sources,
            "AUTO_CLEAN_JUNK": settings.auto_clean_junk,
            "JUNK_FILE_SIZE_KB": settings.junk_file_size_kb,
            "PASSWORD_BOOK_PATH": settings.password_book_path,
            "SEVEN_ZIP_PATH": settings.seven_zip_path,
            "UNPACK_INFO_API_URL": settings.unpack_info_api_url,
            "UNPACK_INFO_API_TIMEOUT": settings.unpack_info_api_timeout,
            "UNPACK_INFO_API_AUTO": settings.unpack_info_api_auto,
            "WEBDAV_URL": settings.webdav_url,
            "WEBDAV_USERNAME": settings.webdav_username,
            "WEBDAV_PASSWORD": settings.webdav_password,
            "WEBDAV_ROOT": settings.webdav_root,
            "WEBDAV_VERIFY_SSL": settings.webdav_verify_ssl,
            "WEBDAV_TIMEOUT": settings.webdav_timeout,
            "WEBDAV_MAX_WORKERS": settings.webdav_max_workers,
            "WEBDAV_SKIP_EXISTING": settings.webdav_skip_existing,
        },
        "env_file": str(ENV_FILE),
        "model_presets": MODEL_PRESETS,
        "model_history": model_history(),
    }


class ModelRequest(BaseModel):
    base_url: str
    api_key: str


@app.post("/api/models")
def get_models(payload: ModelRequest):
    try:
        return {"models": fetch_available_models(payload.base_url, payload.api_key)}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.put("/api/config")
def put_config(payload: ConfigPayload):
    values = payload.values
    try:
        watch_dirs = [line.strip() for line in str(values.get("WATCH_DIRS", "")).replace(";", "\n").splitlines() if line.strip()]
        if not watch_dirs:
            raise ValueError("至少填写一个监控目录")
        if not str(values.get("MODEL", "")).strip():
            raise ValueError("模型名称不能为空")
        if not str(values.get("OPENAI_BASE_URL", "")).strip():
            raise ValueError("Base URL 不能为空")
        stable = float(values.get("WATCH_STABLE_SECONDS", 5))
        if stable < 0.5:
            raise ValueError("文件稳定秒数不能小于 0.5")
        for key in ("JUNK_FILE_SIZE_KB", "UNPACK_INFO_API_TIMEOUT", "WEBDAV_TIMEOUT", "WEBDAV_MAX_WORKERS"):
            number = int(values.get(key, 0))
            if number < (1 if key.endswith("TIMEOUT") or key == "WEBDAV_MAX_WORKERS" else 0):
                raise ValueError(f"{key} 数值不正确")
        current = _service()
        with current.lock:
            was_running = current.running
        if was_running:
            current.stop()
        normalized = {
            **values,
            "WATCH_DIRS": ";".join(watch_dirs),
            "WATCH_EXCLUDE_KEYWORDS": ",".join(
                item.strip()
                for item in str(values.get("WATCH_EXCLUDE_KEYWORDS", "")).replace("\n", ",").split(",")
                if item.strip()
            ),
        }
        save_config(normalized)
        remember_model(str(normalized.get("MODEL", "")))
        current._new_pipeline()
        if was_running:
            current.start()
        return {"ok": True, "env_file": str(ENV_FILE)}
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def main() -> None:
    import uvicorn

    uvicorn.run("aira.web:app", host="0.0.0.0", port=8765, log_level="info")


def ensure_running() -> bool:
    """Start the Web service detached if its local endpoint is not responding."""
    import urllib.error
    import urllib.request

    try:
        with urllib.request.urlopen("http://127.0.0.1:8765/api/status", timeout=1):
            return False
    except (OSError, urllib.error.URLError):
        pass

    command = [sys.executable, "-m", "aira.web"]
    creation_flags = 0
    if os.name == "nt":
        creation_flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        if pythonw.exists():
            command[0] = str(pythonw)

    log_path = get_settings().workdir_path / "logs" / "web-service.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as log_file:
        subprocess.Popen(
            command,
            cwd=str(Path(__file__).resolve().parent.parent),
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            creationflags=creation_flags,
            start_new_session=os.name != "nt",
        )
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen("http://127.0.0.1:8765/api/status", timeout=1):
                return True
        except (OSError, urllib.error.URLError):
            time.sleep(0.25)
    raise RuntimeError(f"Web 服务未能启动，请查看日志: {log_path}")


if __name__ == "__main__":
    main()
