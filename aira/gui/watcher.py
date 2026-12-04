from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Callable, Iterable

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from aira.formats import format_info, is_volume_name
from aira.naming import volume_group_info
from aira.watch_rules import is_excluded_name, parse_exclude_keywords

IGNORE_NAMES = {"desktop.ini", "thumbs.db", ".ds_store"}


class _WatchdogHandler(FileSystemEventHandler):
    def __init__(self, watcher: "ArchiveWatcher") -> None:
        self.watcher = watcher

    def on_created(self, event) -> None:
        if not event.is_directory:
            self.watcher.touch(event.src_path)

    def on_modified(self, event) -> None:
        if not event.is_directory:
            self.watcher.touch(event.src_path)

    def on_moved(self, event) -> None:
        if not event.is_directory:
            destination = getattr(event, "dest_path", "")
            if destination:
                self.watcher.touch(destination)

    def on_deleted(self, event) -> None:
        if not event.is_directory:
            self.watcher.forget(event.src_path)


class ArchiveWatcher:
    def __init__(
        self,
        directory: str | Path,
        stable_seconds: float = 5.0,
        on_ready: Callable[[Path], None] | None = None,
        on_event: Callable[[str, str], None] | None = None,
        ignore_dirs: list[str | Path] | None = None,
        exclude_keywords: Iterable[str] | None = None,
        recursive: bool = True,
    ) -> None:
        self.directory = Path(directory).expanduser().resolve()
        self.stable_seconds = max(0.5, float(stable_seconds))
        self.on_ready = on_ready
        self.on_event = on_event
        self.ignore_dirs = [
            Path(item).expanduser().resolve() for item in (ignore_dirs or []) if str(item).strip()
        ]
        self.exclude_keywords = parse_exclude_keywords(exclude_keywords)
        self.recursive = recursive

        self._pending: dict[str, float] = {}
        self._signatures: dict[str, tuple[int, int]] = {}
        self._announced: set[str] = set()
        self._waiting_announced: set[str] = set()
        self._handled: set[str] = set()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._observer: Observer | None = None
        self._ticker: threading.Thread | None = None

    @property
    def running(self) -> bool:
        return bool(self._observer and self._observer.is_alive())

    def _emit(self, kind: str, message: str) -> None:
        if self.on_event is None:
            return
        try:
            self.on_event(kind, message)
        except Exception:
            pass

    def _ignored(self, path: Path) -> bool:
        try:
            resolved = path.resolve()
        except OSError:
            return True
        for base in self.ignore_dirs:
            try:
                resolved.relative_to(base)
                return True
            except ValueError:
                continue
        return False

    def add_ignore_dir(self, path: str | Path) -> None:
        try:
            resolved = Path(path).expanduser().resolve()
        except OSError:
            resolved = Path(path)
        with self._lock:
            if resolved not in self.ignore_dirs:
                self.ignore_dirs.append(resolved)

    def _is_temp(self, path: Path) -> bool:
        return path.name.lower() in IGNORE_NAMES or is_excluded_name(
            path.name, self.exclude_keywords
        )

    def touch(self, raw_path: str | Path) -> None:
        path = Path(raw_path)
        if self._is_temp(path) or self._ignored(path):
            return
        try:
            if not path.is_file():
                return
        except OSError:
            return
        key = str(path)
        announce = False
        with self._lock:
            self._pending[key] = time.monotonic()
            if key not in self._announced:
                self._announced.add(key)
                announce = True
        if announce:
            self._emit("发现", f"新文件: {path.name}，等待写入稳定")

    def forget(self, raw_path: str | Path) -> None:
        key = str(Path(raw_path))
        with self._lock:
            self._pending.pop(key, None)
            self._signatures.pop(key, None)
            self._announced.discard(key)
            self._waiting_announced.discard(key)

    def _part_stable(self, path: Path, now_monotonic: float, now_wall: float) -> bool:
        with self._lock:
            last_event = self._pending.get(str(path))
        if last_event is not None and now_monotonic - last_event < self.stable_seconds:
            return False
        try:
            stat = path.stat()
        except OSError:
            return False
        if last_event is None and now_wall - stat.st_mtime < self.stable_seconds:
            return False
        return True

    def _job_key(self, primary: Path) -> str:
        try:
            stat = primary.stat()
            return f"{str(primary.resolve()).lower()}|{stat.st_size}|{stat.st_mtime_ns}"
        except OSError:
            return str(primary).lower()

    def _schedule(self, primary: Path, source_key: str) -> None:
        try:
            primary = primary.resolve()
        except OSError:
            pass
        key = self._job_key(primary)
        with self._lock:
            if key in self._handled:
                self._pending.pop(source_key, None)
                return
            self._handled.add(key)
            self._pending.pop(source_key, None)
        self._emit("触发", f"交给解压 Agent: {primary.name}")
        if self.on_ready is not None:
            try:
                self.on_ready(primary)
            except Exception as exc:
                self.release(primary)
                self._emit("错误", f"任务入队失败: {exc}")

    def release(self, primary: str | Path) -> None:
        path = Path(primary)
        key = self._job_key(path)
        with self._lock:
            self._handled.discard(key)

    def _process_pending(self) -> None:
        now_monotonic = time.monotonic()
        now_wall = time.time()
        with self._lock:
            items = list(self._pending.items())

        for source_key, last_event in items:
            if now_monotonic - last_event < self.stable_seconds:
                continue
            path = Path(source_key)
            try:
                stat = path.stat()
            except OSError:
                self.forget(source_key)
                continue
            signature = (stat.st_size, stat.st_mtime_ns)
            if self._signatures.get(source_key) != signature:
                self._signatures[source_key] = signature
                with self._lock:
                    self._pending[source_key] = now_monotonic
                continue

            if is_volume_name(path.name):
                group = volume_group_info(path)
                if group is None:
                    self.forget(source_key)
                    continue
                parts = [Path(item) for item in group["parts"]]
                if any(
                    not self._part_stable(part, now_monotonic, now_wall) for part in parts
                ):
                    continue
                if not group["complete"]:
                    group_key = str(path.parent / group["base"]).lower()
                    if group_key not in self._waiting_announced:
                        self._waiting_announced.add(group_key)
                        missing = ", ".join(str(item) for item in group["missing_parts"])
                        self._emit(
                            "等待",
                            f"分卷不完整: {path.name}（缺少: {missing}），等待补卷",
                        )
                    continue
                primary = Path(group["primary"]) if group["primary"] else None
                if primary is None:
                    continue
                self._waiting_announced.discard(
                    str(path.parent / group["base"]).lower()
                )
                self._schedule(primary, source_key)
            else:
                info = format_info(path)
                if info["effective_format"] == "unknown":
                    self.forget(source_key)
                    continue
                self._schedule(path, source_key)

    def _tick_loop(self) -> None:
        while not self._stop.wait(0.4):
            try:
                self._process_pending()
            except Exception as exc:
                self._emit("错误", f"监控循环异常: {exc}")

    def scan_existing(self) -> None:
        if not self.directory.is_dir():
            return
        iterator = self.directory.rglob("*") if self.recursive else self.directory.glob("*")
        now_wall = time.time()
        for path in iterator:
            if not path.is_file() or self._is_temp(path) or self._ignored(path):
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            key = str(path)
            with self._lock:
                self._signatures[key] = (stat.st_size, stat.st_mtime_ns)
                self._announced.add(key)
                if now_wall - stat.st_mtime >= self.stable_seconds:
                    self._pending[key] = time.monotonic() - self.stable_seconds - 0.1
                else:
                    self._pending[key] = time.monotonic()
        self._emit("扫描", "已扫描监控目录中的现有文件")

    def start(self) -> None:
        if self.running:
            return
        if not self.directory.is_dir():
            raise FileNotFoundError(f"监控目录不存在: {self.directory}")
        self._stop.clear()
        observer = Observer()
        observer.schedule(_WatchdogHandler(self), str(self.directory), recursive=self.recursive)
        observer.start()
        self._observer = observer
        self._ticker = threading.Thread(target=self._tick_loop, daemon=True)
        self._ticker.start()
        self._emit("开始", f"事件监控已启动: {self.directory}")

    def stop(self) -> None:
        self._stop.set()
        observer = self._observer
        self._observer = None
        if observer is not None:
            try:
                observer.stop()
                observer.join(timeout=3)
            except Exception:
                pass
        ticker = self._ticker
        self._ticker = None
        if ticker is not None:
            try:
                ticker.join(timeout=3)
            except Exception:
                pass
        self._emit("停止", "事件监控已停止")
