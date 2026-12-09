from __future__ import annotations

import json
import hashlib
import os
import queue
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable

from aira import archive as archive_core
from aira.cleanup import SKIP_DIR_NAMES
from aira.config import get_settings
from aira.naming import annotated_7z_groups
from aira.watch_rules import IGNORE_NAMES, ignored_resource_directory, is_excluded_name, is_link


_WORKSPACE_NAME = ".aira-unpack"
_WORKSPACE_MARKER = ".aira-workspace.json"
_FILE_MAP = ".aira-file-map.json"
_INVENTORY = ".aira-source-inventory.json"
_COPY_PREFIX = ".aira-copy-"
_WORKSPACE_METADATA = {_WORKSPACE_MARKER, _FILE_MAP, _INVENTORY}


def _open_workspace(root: Path) -> Path:
    dest = root / _WORKSPACE_NAME
    marker = dest / _WORKSPACE_MARKER
    try:
        dest.mkdir()
    except FileExistsError:
        if (is_link(dest) or not dest.is_dir() or is_link(marker)
                or not marker.is_file() or marker.read_text(encoding="utf-8").strip() != "1"):
            raise RuntimeError(f"拒绝使用未识别的工作区: {dest}")
    else:
        marker.write_text("1\n", encoding="utf-8")
    return dest


def _collect_resource_files(root: Path, dest: Path, source_inventory: dict, progress) -> None:
    mapping_path = dest / _FILE_MAP
    inventory_path = dest / _INVENTORY
    if is_link(mapping_path) or is_link(inventory_path):
        raise RuntimeError(f"工作区清单不能是链接: {dest}")
    mapping = json.loads(mapping_path.read_text(encoding="utf-8")) if mapping_path.exists() else {}
    previous = json.loads(inventory_path.read_text(encoding="utf-8")) if inventory_path.exists() else {}
    originals = {Path(value): key for key, value in mapping.items()}
    inventory = {item["workspace_name"]: item for item in previous.get("files", [])}
    reserved = {path.name.casefold() for path in dest.iterdir()} | _WORKSPACE_METADATA
    entries = source_inventory["files"]
    for index, entry in enumerate(entries, 1):
        source = root / entry["workspace_name"]
        if is_link(source):
            raise RuntimeError(f"汇总期间源文件变为链接: {source}")
        original = source.resolve()
        target_name = originals.get(original, source.name)
        if original in originals:
            if Path(target_name).name != target_name or target_name.casefold() in _WORKSPACE_METADATA:
                raise RuntimeError(f"工作区清单包含无效路径: {target_name}")
        else:
            counter = 2
            while target_name.casefold() in reserved:
                target_name = f"({counter}) - {source.name}"
                counter += 1
        target = dest / target_name
        if is_link(target) or (target.exists() and not target.is_file()):
            raise RuntimeError(f"工作区目标不是普通文件: {target}")
        before = _signature(source)
        if before is None:
            raise RuntimeError(f"汇总期间源文件消失: {source}")
        old = inventory.get(target_name)
        # A successful extraction removes its batch input even if recycling originals is disabled.
        already_processed = (original in originals and not target.exists() and old is not None
                             and (old.get("size"), old.get("mtime_ns")) == before)
        if not already_processed and _signature(target) != before:
            progress(f"平铺汇总 {index}/{len(entries)}: {entry['source']}")
            with tempfile.NamedTemporaryFile(prefix=_COPY_PREFIX, dir=dest, delete=False) as handle:
                staged = Path(handle.name)
            try:
                shutil.copy2(source, staged)
                if _signature(source) != before:
                    raise RuntimeError(f"汇总期间源文件发生变化: {source}")
                staged.replace(target)
            finally:
                staged.unlink(missing_ok=True)
        reserved.add(target_name.casefold())
        mapping[target_name] = str(original)
        original_entry = old if old is not None and entry["source"] == source.name else entry
        inventory[target_name] = {**original_entry, "workspace_name": target_name,
                                  "size": before[0], "mtime_ns": before[1]}
    directories = list(dict.fromkeys([*previous.get("directories", []), *source_inventory["directories"]]))
    for path, data in ((mapping_path, mapping),
                       (inventory_path, {"directories": directories, "files": list(inventory.values())})):
        with tempfile.NamedTemporaryFile(prefix=_COPY_PREFIX, dir=dest, delete=False) as handle:
            staged = Path(handle.name)
        try:
            staged.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)


def _source_context(root: Path) -> str:
    inventory_path = root / _INVENTORY
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "原始目录线索清单不可用；请以当前文件内容和名称分析。"
    lines = ["原始目录结构与文件对应关系（文件已全部平铺，以下路径是平铺前来源）："]
    for directory in inventory.get("directories", []):
        lines.append(f"目录: {directory}")
    for item in inventory.get("files", []):
        lines.append(
            f"文件: {item.get('source')} -> {item.get('workspace_name')} "
            f"({item.get('size', 0)} bytes)"
        )
    return "\n".join(lines)


def _flatten_source_tree(root: Path, excluded, progress, move=shutil.move) -> dict:
    def fail(exc: OSError) -> None:
        raise exc

    sources = []
    directories = []
    for current, dirs, names in os.walk(root, topdown=True, onerror=fail):
        parent = Path(current)
        dirs[:] = sorted(
            name for name in dirs
            if not ignored_resource_directory(name) and not name.casefold().startswith(".aira-")
            and not is_link(parent / name)
        )
        directories.extend((parent / name) for name in dirs)
        sources.extend(
            parent / name for name in sorted(names)
            if name.casefold() not in IGNORE_NAMES and not is_excluded_name(name, excluded)
            and not is_link(parent / name) and (parent / name).is_file()
        )

    reserved = {item.name.casefold() for item in root.iterdir()}
    inventory = {"directories": [], "files": []}
    for folder in directories:
        relative_dir = folder.relative_to(root).as_posix()
        if relative_dir not in inventory["directories"]:
            inventory["directories"].append(relative_dir)
    for index, source in enumerate(sources, 1):
        relative = source.relative_to(root).as_posix()
        target_name = source.name
        if source.parent != root and target_name.casefold() in reserved:
            stem, suffix = source.stem, source.suffix
            parent_prefix = source.parent.name
            candidate = f"{parent_prefix} - {stem}{suffix}"
            counter = 2
            while candidate.casefold() in reserved:
                candidate = f"{parent_prefix} ({counter}) - {stem}{suffix}"
                counter += 1
            target_name = candidate
        target = root / target_name
        if source.parent != root:
            progress(f"平铺资源 {index}/{len(sources)}: {relative}")
            move(source, target)
        reserved.add(target_name.casefold())
        inventory["files"].append({"source": relative, "name": source.name, "workspace_name": target_name,
                                   "size": target.stat().st_size})

    for folder in sorted(directories, key=lambda item: len(item.parts), reverse=True):
        try:
            folder.rmdir()
        except OSError:
            pass
    return inventory


def _signature(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_size, stat.st_mtime_ns


def _flatten_results(source: Path, destination: Path, *, move=shutil.move) -> int:
    archives = {str(Path(item["path"]).resolve()).casefold()
                for item in archive_core.find_archives(source, recursive=True)}
    mapping_path = source / ".aira-file-map.json"
    input_paths = set()
    if mapping_path.is_file():
        try:
            input_paths = set(json.loads(mapping_path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            pass
    files = sorted(
        (path for path in source.rglob("*") if path.is_file() and not is_link(path)
         and str(path.resolve()).casefold() not in archives
         and path.relative_to(source).as_posix() not in input_paths
         and path.suffix.casefold() != ".json"
         and path != mapping_path),
        key=lambda item: str(item).casefold(),
    )
    reserved = {item.name.casefold() for item in destination.iterdir()}
    moved = 0
    for item in files:
        name = item.name
        existing = destination / name
        if existing.is_file() and existing.stat().st_size == item.stat().st_size:
            def digest(path: Path) -> str:
                value = hashlib.sha256()
                with path.open("rb") as handle:
                    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                        value.update(chunk)
                return value.hexdigest()

            if digest(existing) == digest(item):
                item.unlink()
                continue
        if name.casefold() in reserved:
            stem, suffix = item.stem, item.suffix
            counter = 2
            while f"{stem} ({counter}){suffix}".casefold() in reserved:
                counter += 1
            name = f"{stem} ({counter}){suffix}"
        target = destination / name
        move(item, target)
        reserved.add(name.casefold())
        moved += 1
    return moved


def _norm_path(path: Path) -> str:
    try:
        return str(path.resolve()).casefold()
    except OSError:
        return str(path).casefold()


def _archive_key(path: Path) -> str:
    signature = _signature(path)
    if signature is None:
        return ""
    size, mtime_ns = signature
    return f"{_norm_path(path)}|{size}|{mtime_ns}"


def _summarize_result(text: str, limit: int = 800) -> str:
    text = (text or "").strip()
    if not text:
        return ""
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return text[:limit]
    if not isinstance(data, dict):
        return text[:limit]
    keys = (
        "ok",
        "error",
        "count",
        "dest",
        "format",
        "renamed",
        "resolved_volume",
        "confirmed_volume",
        "content_verified",
        "password_required",
        "can_extract",
        "missing_parts",
        "reason",
        "passwords_tried",
        "password_sources",
        "summary",
        "archive_groups",
        "incomplete_groups",
    )
    parts: list[str] = []
    for key in keys:
        if key not in data:
            continue
        value = data[key]
        if isinstance(value, dict):
            value = {
                subkey: subvalue
                for subkey, subvalue in value.items()
                if subkey
                in {
                    "archive_groups",
                    "renamed_archives",
                    "incomplete_groups",
                    "volume_groups",
                    "hints",
                    "extra",
                    "book",
                    "explicit",
                }
            }
        parts.append(f"{key}={value}")
    return ", ".join(parts)[:limit] if parts else text[:limit]


class UnpackJobRunner:
    def __init__(
        self,
        log: Callable[[str, str], None],
        on_done: Callable[[Path, bool, str], None] | None = None,
        on_output_dir: Callable[[Path], None] | None = None,
        on_job_start: Callable[[Path], None] | None = None,
        on_internal_move: Callable[[Path, tuple[int, int]], None] | None = None,
    ) -> None:
        self._log = log
        self._on_done = on_done
        self._on_output_dir = on_output_dir
        self._on_job_start = on_job_start
        self._on_internal_move = on_internal_move
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._stop = threading.Event()
        self._submitted_lock = threading.Lock()
        self._submitted: set[str] = set()
        self._extracted: set[str] = set()
        self._thread = threading.Thread(target=self._loop, daemon=False)
        self._thread.start()

    def submit(self, primary: Path) -> bool:
        key = _norm_path(primary)
        with self._submitted_lock:
            if self._stop.is_set() or key in self._submitted:
                return False
            self._submitted.add(key)
            self._queue.put(str(primary))
            return True

    def stop(self) -> None:
        self._stop.set()
        while True:
            try:
                self._queue.get_nowait()
                self._queue.task_done()
            except queue.Empty:
                break
        self._queue.put(None)
        archive_core.terminate_active_processes()
        if self._thread is not threading.current_thread():
            self._thread.join()

    def _log_safely(self, level: str, message: str) -> None:
        try:
            self._log(level, message)
        except Exception:
            pass

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                item = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if item is None:
                break
            primary = Path(item)
            if self._on_job_start is not None:
                try:
                    self._on_job_start(primary)
                except Exception:
                    pass
            success = False
            summary = ""
            started = time.monotonic()
            stop_ticker = threading.Event()

            def ticker() -> None:
                while not stop_ticker.wait(20):
                    elapsed = int(time.monotonic() - started)
                    self._log_safely(
                        "进度", f"任务进行中: {primary.name}，已用时 {elapsed} 秒"
                    )

            ticker_thread = threading.Thread(target=ticker, daemon=True)
            ticker_thread.start()
            try:
                summary = self._run_job(primary)
                success = True
            except Exception as exc:
                summary = f"{type(exc).__name__}: {exc}"
                self._log_safely("错误", f"解压任务失败: {summary}")
            finally:
                stop_ticker.set()
                if ticker_thread is not threading.current_thread():
                    ticker_thread.join()
                with self._submitted_lock:
                    self._submitted.discard(_norm_path(primary))
            if self._on_done is not None:
                try:
                    self._on_done(primary, success, summary)
                except Exception:
                    pass
            self._queue.task_done()

    def _move_resource_file(self, source: Path, target: Path) -> None:
        if target.exists() or is_link(target):
            raise FileExistsError(target)
        signature = _signature(source)
        if signature is not None and self._on_internal_move is not None:
            self._on_internal_move(target, signature)
        source.rename(target)

    def _run_job(self, primary: Path) -> str:
        from langchain_core.messages import AIMessage, ToolMessage

        from aira.agents.runtime import message_text
        from aira.agents.worker import build_unpack_agent
        from aira.tools.archive_tools import make_archive_tools

        settings = get_settings()
        if not settings.openai_api_key.strip():
            raise RuntimeError(
                "未配置大模型 API Key，请在“配置”页填写 OPENAI_API_KEY 后再启动监控。"
            )

        if not primary.is_dir() or is_link(primary):
            raise RuntimeError(f"资源目录不存在或为链接: {primary}")
        dest = _open_workspace(primary)
        for staged in dest.glob(f"{_COPY_PREFIX}*"):
            if staged.is_file() and not is_link(staged):
                staged.unlink()
        if self._on_output_dir is not None:
            try:
                self._on_output_dir(dest)
            except Exception:
                pass

        self._log_safely("任务", f"开始处理: {primary.name}")
        self._log_safely("任务", f"临时工作区: {dest}")
        source_inventory = _flatten_source_tree(
            primary, settings.watch_exclude_list,
            lambda text: self._log_safely("进度", text), self._move_resource_file,
        )
        _collect_resource_files(primary, dest, source_inventory,
                                lambda text: self._log_safely("进度", text))
        self._log_safely("进度", f"目录线索已采集，资源文件平铺并汇总完成: {len(source_inventory['files'])} 个。")

        self._extracted.clear()
        final = ""
        layer_root = dest
        layer = 1
        progress = lambda text: self._log_safely("进度", text)
        extract_group = next(tool for tool in make_archive_tools(settings, progress, dest, primary.name)
                             if tool.name == "extract_archive_group")
        while True:
            layer_archives = archive_core.find_archives(layer_root, recursive=True)
            if not layer_archives:
                break
            layer_inputs = {
                _norm_path(Path(item["path"])): Path(item["path"])
                for item in layer_archives
            }
            annotated_groups = annotated_7z_groups(list(layer_inputs.values()))
            self._log_safely("进度", f"第 {layer} 层分析: {len(layer_archives)} 个归档候选")
            source_context = _source_context(dest) if layer == 1 else ""
            instruction = f"""这是监控触发的第 {layer} 层解压任务，请直接执行，不要询问。
监控资源目录: {primary}
当前层目录: {layer_root}

{source_context}

要求:
1. 调用 analyze_unpack_directory(path="{layer_root}", recursive=true)，并用 list_files 查看当前平铺文件；结合上面的原始目录线索判断文件归属。目录线索已在平铺前采集，不要假设当前文件仍位于来源子目录。
2. 重点查看分析结果中的 layer_inventory、text_notes、password_hints 以及文件名含“解压密码/密码/说明/教程/必看”的文件。不要把其他压缩包目录里的密码线索套用到当前包。
3. 综合文件名、目录名、分卷关系、说明文本、信息接口与密码本，先逐包总结格式、完整性、解压顺序和密码线索。若说明写“解压密码：www.shenme.com”等形式，把标签后的完整值作为候选密码；密码不必出现在密码本或接口中。
4. 调用解压工具时，将从说明文件推断出的密码明确放入对应包的 password 参数；如有多个候选，逐个尝试。工具还会合并接口、文件/目录线索和完整密码本候选。不要在汇报中回显密码原文。
5. 只处理当前层中已确认完整的归档。标准分卷先检查完整性，再对主卷调用 extract_archive；改名候选先 inspect_archive_group，can_extract=true 后调用 extract_archive_group。缺卷或损坏时停止并报告。
6. 当前层归档分别解压到当前层内独立的新目录；不要递归解压新产物。成功解压后工具会清除当前层归档副本。嵌套归档密码优先继承父级密码。
7. 如实汇报本层各归档结果和失败项，不要声称其他层已处理。"""
            agent = build_unpack_agent(
                settings,
                progress=lambda message: self._log_safely("进度", message),
                locked_root=dest,
                resource_name=primary.name,
            )
            layer_extracted = False
            layer_failed = False
            layer_reply = ""
            for chunk in agent.stream(
                {"messages": [("user", instruction)]},
                config={"recursion_limit": 100},
                stream_mode="updates",
            ):
                for node, update in chunk.items():
                    if not isinstance(update, dict):
                        continue
                    for message in update.get("messages") or []:
                        if isinstance(message, AIMessage):
                            text = message_text(message).strip()
                            if message.tool_calls:
                                for call in message.tool_calls:
                                    name = call.get("name", "")
                                    args = call.get("args") or {}
                                    if not isinstance(args, dict):
                                        continue
                                    self._log_safely("工具", f"Agent 调用: {name}")
                                    if name in {"extract_archive", "extract_archive_group"}:
                                        paths = args.get("paths") or []
                                        source = args.get("path") or (paths[0] if paths else "")
                                        self._log_safely("进度", f"开始解压: {source}")
                                    elif name == "analyze_unpack_directory":
                                        self._log_safely("进度", f"分析目录: {args.get('path') or layer_root}")
                            elif text:
                                layer_reply = text
                        elif isinstance(message, ToolMessage):
                            tool_text = message_text(message)
                            if message.name in {"analyze_unpack_directory", "inspect_archive_group", "inspect_archive"}:
                                self._log_safely("工具", f"Agent 返回: {message.name} | {_summarize_result(tool_text, 300)}")
                            if message.name in {"extract_archive", "extract_archive_group"}:
                                try:
                                    payload = json.loads(tool_text)
                                except json.JSONDecodeError:
                                    payload = None
                                if isinstance(payload, dict) and payload.get("ok") is True:
                                    layer_failed |= self._record_extraction(payload)
                                    self._log_extraction_report(payload)
                                    layer_extracted = True
                                else:
                                    layer_failed = True
                                    self._log_safely("错误", f"解压失败: {_summarize_result(tool_text) or tool_text[:800]}")
            for group in annotated_groups:
                paths = group["parts"]
                if layer_failed or self._stop.is_set() or not all(Path(path).is_file() for path in paths):
                    continue
                self._log_safely("进度", f"Agent 未完成带尾注分卷组，调用 7-Zip 整组验证: {Path(paths[0]).name} ({len(paths)} 卷)")
                parent = Path(paths[0]).parent
                output = parent / f"{group['base']}-unpacked"
                index = 2
                while output.exists() or is_link(output):
                    output = parent / f"{group['base']}-unpacked-{index}"
                    index += 1
                result = extract_group.invoke({"paths": paths, "dest": str(output)})
                payload = json.loads(result)
                if payload.get("ok") is True:
                    layer_failed |= self._record_extraction(payload)
                    self._log_extraction_report(payload)
                    layer_extracted = True
                    layer_reply = f"第 {layer} 层已通过 7-Zip 回退流程处理带尾注的分卷。"
                else:
                    layer_failed = True
                    self._log_safely("错误", f"带尾注分卷检查或解压失败: {_summarize_result(result)}")
            current_archives = {
                _norm_path(Path(item["path"])): Path(item["path"])
                for item in archive_core.find_archives(layer_root, recursive=True)
            }
            remaining = [
                path for key, path in layer_inputs.items()
                if key in current_archives
            ]
            if layer_failed or remaining or not layer_extracted:
                names = "、".join(path.name for path in remaining[:5])
                reason = f"第 {layer} 层仍有 {len(remaining)} 个归档（{names}）" if remaining else (
                    f"第 {layer} 层解压存在失败项" if layer_failed else f"第 {layer} 层没有成功解压结果"
                )
                if layer_reply:
                    reason += f"；Agent 最后回复: {layer_reply[:500]}"
                if remaining and not layer_extracted and not layer_failed:
                    reason += "；Agent 未调用解压工具，检查日志中的 Agent 最终回复和工具调用"
                self._log_safely("信息", f"失败层工作区已保留: {dest}")
                raise RuntimeError(f"{reason}；保留工作区并跳过自动清理")
            if layer_reply:
                final = layer_reply
                self._log_safely("信息", layer_reply)
            layer += 1
            if layer > 100:
                raise RuntimeError(f"嵌套层数超过安全上限，工作区保留: {dest}")
        self._maybe_cleanup(dest, settings)
        flattened = _flatten_results(dest, primary, move=self._move_resource_file)
        shutil.rmtree(dest)
        self._log_safely("完成", f"已将 {flattened} 个处理结果文件放入资源目录根部，并清理临时工作区。")
        self._maybe_cleanup(primary, settings)

        if final:
            self._log_safely("完成", final)
        else:
            self._log_safely("完成", "任务结束，但模型未返回最终文本。")
        return final or "任务结束"

    def _log_extraction_report(self, report: dict, prefix: str = "") -> None:
        if not isinstance(report, dict):
            return
        archive = str(report.get("archive") or "")
        name = Path(archive).name if archive else "压缩包"
        dest = str(report.get("dest") or "")
        fmt = report.get("format") or "?"
        count = report.get("count", 0)
        nested = report.get("nested") or []
        parts = [
            f"{prefix}解压完成: {name}",
            f"输出: {dest}",
            f"格式={fmt}",
            f"文件={count}",
        ]
        if isinstance(nested, list) and nested:
            parts.append(f"嵌套包={len(nested)}")
        if report.get("passwords_tried"):
            parts.append(f"密码尝试={report.get('passwords_tried')}")
        if report.get("renamed"):
            parts.append("改名压缩包")
        if report.get("resolved_volume"):
            parts.append("已定位分卷主卷")
        self._log_safely("进度", " | ".join(parts))

        if not prefix and report.get("report_file"):
            self._log_safely("进度", f"详细报告: {report.get('report_file')}")

        sources = report.get("password_sources")
        if isinstance(sources, dict):
            used = ", ".join(
                f"{key}={value}" for key, value in sources.items() if value
            )
            if used:
                self._log_safely("进度", f"{prefix}密码来源: {used}")

        files = report.get("files")
        if isinstance(files, list) and files:
            limit = 50 if not prefix else 20
            names = []
            for item in files[:limit]:
                names.append(
                    str(item.get("path", "")) if isinstance(item, dict) else str(item)
                )
            text = "、".join(name for name in names if name)
            if len(files) > limit:
                text += f" 等共 {len(files)} 个"
            if text:
                self._log_safely("进度", f"{prefix}文件: {text}")

        for key, level, label in (
            ("errors", "错误", ""),
            ("warnings", "信息", "警告: "),
        ):
            values = report.get(key) or []
            if not isinstance(values, list):
                continue
            for value in values:
                self._log_safely(level, f"{prefix}{label}{value}".strip())

        if isinstance(nested, list):
            for child in nested:
                if isinstance(child, dict):
                    self._log_extraction_report(child, prefix + "嵌套 ")

    def _record_extraction(self, payload: dict) -> bool:
        report = payload
        report_file = payload.get("report_file")
        if report_file:
            try:
                report = json.loads(Path(str(report_file)).read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                report = payload
        return self._collect_report_archives(report)

    def _collect_report_archives(self, report) -> bool:
        if not isinstance(report, dict):
            return True
        for value in (report.get("archive"), report.get("requested"), *(report.get("source_parts") or [])):
            if not value:
                continue
            path = Path(str(value))
            file_key = _archive_key(path)
            if file_key:
                self._extracted.add(file_key)
        failed = bool(report.get("errors") or report.get("nested_truncated"))
        for item in report.get("nested") or []:
            failed |= self._collect_report_archives(item)
        return failed

    def _remaining_archives(self, root: Path, settings) -> list[Path]:
        found = archive_core.find_archives(root, recursive=True)
        root_resolved = root.resolve()
        remaining: list[Path] = []
        seen: set[str] = set()
        for item in found:
            path = Path(item["path"])
            if is_excluded_name(path.name, settings.watch_exclude_list):
                continue
            try:
                relative = path.resolve().relative_to(root_resolved)
            except (OSError, ValueError):
                continue
            if any(
                part.casefold() in SKIP_DIR_NAMES or part.casefold().startswith(".aira-")
                for part in relative.parts[:-1]
            ):
                continue
            file_key = _archive_key(path)
            seen_key = file_key or _norm_path(path)
            if seen_key in seen:
                continue
            seen.add(seen_key)
            if file_key and file_key in self._extracted:
                continue
            remaining.append(path)
        return remaining

    def _maybe_cleanup(self, root: Path, settings) -> None:
        try:
            remaining = self._remaining_archives(root, settings)
        except Exception as exc:
            self._log_safely(
                "清理",
                f"无法确认压缩包解压状态，跳过自动清理: {type(exc).__name__}: {exc}",
            )
            return
        if remaining:
            names = "、".join(path.name for path in remaining[:5])
            suffix = f" 等 {len(remaining)} 个" if len(remaining) > 5 else ""
            self._log_safely(
                "清理", f"仍有未解压完成的压缩包（{names}{suffix}），暂不清理。"
            )
            return
        self._log_safely("清理", f"所有压缩包均已解压完成，开始分析杂乱资源: {root}")
        try:
            from langchain_core.messages import AIMessage, ToolMessage

            from aira.agents.runtime import message_text
            from aira.agents.worker import build_cleanup_agent

            agent = build_cleanup_agent(settings, locked_root=str(root))
            instruction = f"""这是监控触发的自动清理任务，请直接执行，不要询问。
清理根目录: {root}
该目录下所有压缩包均已确认解压完成。

要求:
1. 先调用 scan_cleanup_directory(path="{root}") 扫描清理根目录。
2. 结合候选信号、文本预览和目录统计，判断哪些是网站推广、破解广告、推广图片、无用小文件。
3. 检查根目录及子目录；目录名明显属于广告、推广、二维码、教程等无效资源，且不含压缩包、媒体主体或成组资源时，可以作为整个杂乱目录清理。
4. 只清理确定与资源主体无关的文件或目录；apk/exe、图片、说明文本必须确认不是资源本体。
5. 不要删除压缩包、.aira 工作目录、大型媒体、成组资源文件和不确定用途的内容。
6. 使用 cleanup_junk_files(root="{root}", paths=[...], directories=[...], reason="...") 执行清理，并汇报清理数量、释放空间、保留项和跳过原因。"""
            final = ""
            for chunk in agent.stream(
                {"messages": [("user", instruction)]},
                config={"recursion_limit": 40},
                stream_mode="updates",
            ):
                for node, update in chunk.items():
                    if not isinstance(update, dict):
                        continue
                    for message in update.get("messages") or []:
                        if isinstance(message, AIMessage):
                            text = message_text(message).strip()
                            if message.tool_calls:
                                names = ", ".join(
                                    call.get("name", "?") for call in message.tool_calls
                                )
                                self._log_safely("工具", f"清理调用: {names}")
                                for call in message.tool_calls:
                                    name = call.get("name", "")
                                    args = call.get("args") or {}
                                    if not isinstance(args, dict):
                                        continue
                                    if name == "scan_cleanup_directory":
                                        self._log_safely(
                                            "进度",
                                            f"扫描清理目录: {args.get('path') or root}",
                                        )
                                    elif name == "cleanup_junk_files":
                                        paths = args.get("paths") or []
                                        self._log_safely(
                                            "进度",
                                            f"准备清理 {len(paths)} 个文件"
                                            f"（{args.get('reason') or '未说明理由'}）",
                                        )
                            elif text:
                                final = text
                        elif isinstance(message, ToolMessage):
                            summary = self._summarize_cleanup_tool(
                                message.name, message_text(message)
                            )
                            if summary:
                                self._log_safely("工具", f"{message.name}: {summary}")
            if final:
                self._log_safely("清理", final)
            else:
                self._log_safely("清理", "清理任务结束，但模型未返回最终文本。")
        except Exception as exc:
            self._log_safely(
                "错误", f"自动清理杂乱资源失败: {type(exc).__name__}: {exc}"
            )

    def _summarize_cleanup_tool(self, name: str, text: str) -> str:
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return text[:200]
        if not isinstance(data, dict):
            return text[:200]
        if name == "scan_cleanup_directory":
            return (
                f"文件 {data.get('file_count', 0)} 个，候选 {data.get('candidate_count', 0)} 个，"
                f"压缩包 {len(data.get('archives') or [])} 个，"
                f"已截断={data.get('truncated', False)}"
            )
        if name == "cleanup_junk_files":
            cleaned = data.get("cleaned") or []
            skipped = data.get("skipped") or []
            failed = data.get("failed") or []
            parts = [
                f"清理 {len(cleaned)} 个，释放 {data.get('cleaned_bytes', 0)} 字节，"
                f"跳过 {len(skipped)} 个，失败 {len(failed)} 个"
            ]
            names = "、".join(
                str(item.get("path", "")) for item in cleaned[:20] if isinstance(item, dict)
            )
            if names:
                parts.append("已清理: " + names)
            if skipped:
                parts.append(
                    "跳过: "
                    + "; ".join(
                        f"{item.get('path')}（{item.get('reason')}）"
                        for item in skipped[:10]
                        if isinstance(item, dict)
                    )
                )
            if failed:
                parts.append(
                    "失败: "
                    + "; ".join(
                        f"{item.get('path')}（{item.get('error')}）"
                        for item in failed[:10]
                        if isinstance(item, dict)
                    )
                )
            return " | ".join(part for part in parts if part)[:1200]
        return text[:200]

    def _recycle_sources(
        self,
        files: list[Path],
        snapshot: dict[str, tuple[int, int] | None],
    ) -> None:
        if not files:
            return
        try:
            from send2trash import send2trash
        except ImportError:
            self._log_safely("错误", "缺少 send2trash，无法将源压缩包移入回收站。")
            return

        moved: list[str] = []
        failed: list[str] = []
        for path in files:
            current = _signature(path)
            if current is None:
                continue
            if snapshot.get(str(path)) != current:
                failed.append(f"{path.name}（文件已变化）")
                continue
            try:
                send2trash(str(path))
                moved.append(path.name)
            except Exception as exc:
                failed.append(f"{path.name}（{exc}）")
        if moved:
            names = ", ".join(moved[:8])
            if len(moved) > 8:
                names += f" 等 {len(moved)} 个"
            self._log_safely("完成", f"源压缩包已移入回收站: {names}")
        if failed:
            self._log_safely(
                "错误",
                f"部分源压缩包未能移入回收站: {'; '.join(failed[:3])}",
            )
