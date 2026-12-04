from __future__ import annotations

import json
import queue
import threading
import time
from pathlib import Path
from typing import Callable

from aira import archive as archive_core
from aira.cleanup import SKIP_DIR_NAMES
from aira.config import get_settings
from aira.formats import is_volume_name, suggest_dest_name
from aira.naming import resolve_volume_entry
from aira.watch_rules import is_excluded_name


def _unique_dest(root: Path, stem: str) -> Path:
    candidate = root / (stem or "extracted")
    if not candidate.exists():
        return candidate
    stamp = time.strftime("%Y%m%d-%H%M%S")
    candidate = root / f"{stem}-{stamp}"
    counter = 2
    while candidate.exists():
        candidate = root / f"{stem}-{stamp}-{counter}"
        counter += 1
    return candidate


def _signature(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_size, stat.st_mtime_ns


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


def _source_files(primary: Path) -> list[Path]:
    from aira.naming import volume_group_info

    candidates: list[Path] = []
    group = volume_group_info(primary)
    if group:
        candidates = [Path(item) for item in group.get("parts") or []]
    if not candidates:
        candidates = [primary]
    files: list[Path] = []
    for path in candidates:
        try:
            if path.is_file() and path not in files:
                files.append(path)
        except OSError:
            continue
    return files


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
    ) -> None:
        self._log = log
        self._on_done = on_done
        self._on_output_dir = on_output_dir
        self._on_job_start = on_job_start
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._stop = threading.Event()
        self._extracted: set[str] = set()
        self._extracted_paths: set[str] = set()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def submit(self, primary: Path) -> bool:
        if self._stop.is_set():
            return False
        self._queue.put(str(primary))
        return True

    def stop(self) -> None:
        self._stop.set()
        self._queue.put(None)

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
            if self._on_done is not None:
                try:
                    self._on_done(primary, success, summary)
                except Exception:
                    pass
            self._queue.task_done()

    def _run_job(self, primary: Path) -> str:
        from langchain_core.messages import AIMessage, ToolMessage

        from aira.agents.runtime import message_text
        from aira.agents.worker import build_unpack_agent

        settings = get_settings()
        if not settings.openai_api_key.strip():
            raise RuntimeError(
                "未配置大模型 API Key，请在“配置”页填写 OPENAI_API_KEY 后再启动监控。"
            )

        output_root = primary.parent
        dest = _unique_dest(output_root, suggest_dest_name(primary))
        dest.mkdir(parents=True, exist_ok=True)
        if self._on_output_dir is not None:
            try:
                self._on_output_dir(dest)
            except Exception:
                pass

        source_files = _source_files(primary)
        source_snapshot = {str(path): _signature(path) for path in source_files}

        instruction = f"""这是监控目录触发的自动解压任务，请直接执行，不要询问。
源压缩包（分卷组请使用此入口）: {primary}
指定输出目录: {dest}

要求:
1. 只处理上面这一个入口压缩包，不要处理同目录的其他压缩包；分卷组以该入口为准。
2. 先 ensure_7z，再按需 analyze_unpack_directory 分析源目录，结合解压信息接口、说明文本、密码本进行理解式解压。
3. 使用 extract_archive 把内容解压到指定输出目录；该目录位于源压缩包所在目录内。
4. 所有嵌套压缩包的输出都必须继续保留在这个输出目录下，不要写到监控目录之外。
5. 若因分卷缺失或密码错误失败，如实汇报原因，不要编造。
6. 完成后简要汇报输出目录、文件数、密码来源和失败项。"""
        self._log_safely("任务", f"开始处理: {primary.name}")
        self._log_safely("任务", f"输出目录: {dest}")

        agent = build_unpack_agent(
            settings,
            progress=lambda message: self._log_safely("进度", message),
        )
        final = ""
        extracted_ok = False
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
                            names = ", ".join(
                                call.get("name", "?") for call in message.tool_calls
                            )
                            self._log_safely("工具", f"调用: {names}")
                            for call in message.tool_calls:
                                name = call.get("name", "")
                                args = call.get("args") or {}
                                if not isinstance(args, dict):
                                    continue
                                if name == "extract_archive":
                                    detail = f"开始解压: {args.get('path') or ''}"
                                    if args.get("dest"):
                                        detail += f" -> {args.get('dest')}"
                                    self._log_safely("进度", detail)
                                elif name == "analyze_unpack_directory":
                                    self._log_safely(
                                        "进度",
                                        f"分析目录: {args.get('path') or '工作目录'}",
                                    )
                                elif name == "inspect_archive":
                                    self._log_safely(
                                        "进度", f"检查压缩包: {args.get('path') or ''}"
                                    )
                                elif name == "ensure_7z":
                                    self._log_safely("进度", "检查 7-Zip 环境")
                        elif text:
                            final = text
                    elif isinstance(message, ToolMessage):
                        tool_text = message_text(message)
                        if message.name == "extract_archive":
                            try:
                                payload = json.loads(tool_text)
                            except json.JSONDecodeError:
                                payload = None
                            if isinstance(payload, dict) and payload.get("ok") is True:
                                self._record_extraction(payload)
                                self._log_extraction_report(payload)
                                extracted_path = payload.get("archive")
                                try:
                                    if (
                                        extracted_path
                                        and Path(extracted_path).resolve()
                                        == primary.resolve()
                                    ):
                                        extracted_ok = True
                                except OSError:
                                    pass
                            else:
                                summary = _summarize_result(tool_text)
                                self._log_safely(
                                    "错误", f"解压失败: {summary or tool_text[:800]}"
                                )
                        else:
                            summary = _summarize_result(tool_text)
                            if summary:
                                self._log_safely("工具", f"{message.name}: {summary}")

        if settings.recycle_extracted_sources:
            if extracted_ok:
                self._recycle_sources(source_files, source_snapshot)
            else:
                self._log_safely("信息", "未检测到成功解压，源压缩包保留。")

        if extracted_ok:
            self._maybe_cleanup(primary.parent, settings)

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

    def _record_extraction(self, payload: dict) -> None:
        report = payload
        report_file = payload.get("report_file")
        if report_file:
            try:
                report = json.loads(Path(str(report_file)).read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                report = payload
        self._collect_report_archives(report)

    def _collect_report_archives(self, report) -> None:
        if not isinstance(report, dict):
            return
        for key in ("archive", "requested"):
            value = report.get(key)
            if not value:
                continue
            path = Path(str(value))
            file_key = _archive_key(path)
            if file_key:
                self._extracted.add(file_key)
            self._extracted_paths.add(_norm_path(path))
        for item in report.get("nested") or []:
            self._collect_report_archives(item)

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
            entry = path
            if is_volume_name(path.name):
                try:
                    entry = resolve_volume_entry(path).resolve()
                except OSError:
                    pass
            file_key = _archive_key(entry)
            fallback = _norm_path(entry)
            seen_key = file_key or fallback
            if seen_key in seen or fallback in seen:
                continue
            seen.add(seen_key)
            if file_key and file_key in self._extracted:
                continue
            if fallback in self._extracted_paths:
                continue
            remaining.append(entry)
        return remaining

    def _maybe_cleanup(self, root: Path, settings) -> None:
        if not settings.auto_clean_junk:
            return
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
3. 只清理确定与资源主体无关的文件；apk/exe、图片、说明文本必须确认不是资源本体。
4. 不要删除压缩包、目录、大型媒体、成组资源文件和不确定用途的文件。
5. 使用 cleanup_junk_files(root="{root}", paths=[...], reason="...") 执行清理，并汇报清理数量、释放空间、保留项和跳过原因。"""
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
