from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Callable, Iterable

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from aira.watch_rules import (
    IGNORE_NAMES, ignored_resource_directory, is_excluded_name, is_link, parse_exclude_keywords,
)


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
            self.watcher.forget(event.src_path)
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
        self._internal_moves: dict[Path, tuple[int, int]] = {}
        self._announced: set[str] = set()
        self._active: set[Path] = set()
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
            relative = resolved.relative_to(self.directory)
            lexical = path.absolute().relative_to(self.directory)
        except (OSError, ValueError, RuntimeError):
            return True
        if len(relative.parts) < 2 or lexical != relative or is_link(path):
            return True
        if any(ignored_resource_directory(part) for part in relative.parts[:-1]):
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

    def ignore_internal_move(self, path: Path, signature: tuple[int, int]) -> None:
        path = path.absolute()
        if self.directory not in path.parents:
            return
        with self._lock:
            self._internal_moves[path] = signature
            self._pending.pop(str(path), None)

    def touch(self, raw_path: str | Path) -> None:
        path = Path(raw_path).absolute()
        if self._is_temp(path) or self._ignored(path):
            return
        try:
            if not path.is_file():
                return
            stat = path.stat()
        except OSError:
            return
        key = str(path)
        announce = False
        with self._lock:
            if self._internal_moves.get(path) == (stat.st_size, stat.st_mtime_ns):
                return
            self._internal_moves.pop(path, None)
            self._pending[key] = time.monotonic()
            if key not in self._announced:
                self._announced.add(key)
                announce = True
        if announce:
            self._emit("发现", f"新文件: {path.name}，等待写入稳定")

    def forget(self, raw_path: str | Path) -> None:
        key = str(Path(raw_path).absolute())
        with self._lock:
            self._internal_moves.pop(Path(key), None)
            self._pending.pop(key, None)
            self._signatures.pop(key, None)
            self._announced.discard(key)

    def _schedule_directory(self, resource: Path) -> None:
        self._emit("触发", f"提交资源目录任务: {resource}")
        if self.on_ready is not None:
            try:
                self.on_ready(resource)
            except Exception as exc:
                self.release(resource)
                self._emit("错误", f"任务入队失败: {exc}")

    def release(self, primary: str | Path) -> None:
        with self._lock:
            self._active.discard(Path(primary))

    def _process_pending(self) -> None:
        now_monotonic = time.monotonic()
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
            with self._lock:
                if self._pending.get(source_key) == last_event and self._signatures.get(source_key) != signature:
                    self._signatures[source_key] = signature
                    self._pending[source_key] = now_monotonic

        ready = []
        with self._lock:
            batches: dict[Path, list[str]] = {}
            for key in self._pending:
                resource = self.directory / Path(key).relative_to(self.directory).parts[0]
                batches.setdefault(resource, []).append(key)
            for resource, keys in batches.items():
                if resource in self._active or any(
                    now_monotonic - self._pending[key] < self.stable_seconds for key in keys
                ):
                    continue
                self._active.add(resource)
                for key in keys:
                    self._pending.pop(key)
                ready.append(resource)
        for resource in ready:
            self._schedule_directory(resource)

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
        queued = skipped = waiting = 0
        scanned = []
        for path in iterator:
            if not path.is_file():
                continue
            if self._is_temp(path) or self._ignored(path):
                skipped += 1
                continue
            try:
                stat = path.stat()
            except OSError:
                skipped += 1
                continue
            scanned.append((str(path), stat))
        with self._lock:
            for key, stat in scanned:
                if key in self._pending:
                    continue  # Keep the stability window for a live file event.
                resource = self.directory / Path(key).relative_to(self.directory).parts[0]
                if resource in self._active:
                    continue
                self._signatures[key] = (stat.st_size, stat.st_mtime_ns)
                self._announced.add(key)
                if now_wall - stat.st_mtime >= self.stable_seconds:
                    self._pending[key] = time.monotonic() - self.stable_seconds - 0.1
                else:
                    self._pending[key] = time.monotonic()
                    waiting += 1
                queued += 1
        self._emit("扫描", f"扫描完成：新增待处理 {queued} 个，跳过 {skipped} 个文件。")
        if waiting:
            self._emit("等待", f"{waiting} 个文件近期有写入，等待至少 {self.stable_seconds:g} 秒稳定后提交目录任务。")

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
                observer.join()
            except Exception:
                pass
        ticker = self._ticker
        self._ticker = None
        if ticker is not None:
            try:
                ticker.join()
            except Exception:
                pass
        self._emit("停止", "事件监控已停止")
