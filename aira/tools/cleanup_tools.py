from __future__ import annotations

from pathlib import Path

from aira import cleanup as cleanup_core
from aira.config import Settings
from aira.tools.common import error_payload, resolve_local, to_json
from langchain_core.tools import tool


def make_cleanup_tools(
    settings: Settings,
    locked_root: str | Path | None = None,
) -> list:
    fixed_root = Path(locked_root).expanduser().resolve() if locked_root else None

    @tool
    def scan_cleanup_directory(
        path: str = "",
        preview_chars: int = 200,
        max_entries: int = 200,
    ) -> str:
        """扫描已完成解压的资源目录，列出可能属于杂乱信息的文件，供大模型判断。
        返回候选文件与目录（相对路径、大小、启发式信号、文本预览、所在目录统计）、
        受保护的压缩包清单、大文件清单与扩展名汇总；path 为空时扫描工作目录。
        自动清理模式下始终扫描触发目录。候选分数只是提示，不代表必须删除。"""
        try:
            root = fixed_root or resolve_local(settings, path or ".")
            report = cleanup_core.scan_directory(
                root,
                max_entries=max_entries,
                preview_chars=preview_chars,
            )
            return to_json(report)
        except Exception as exc:
            return to_json(error_payload(exc, path=str(path)))

    @tool
    def cleanup_junk_files(
        paths: list[str],
        directories: list[str] | None = None,
        reason: str = "",
        root: str = "",
    ) -> str:
        """把明确判断为杂乱信息的文件移入回收站。
        paths: 要清理的文件路径列表，可使用相对 root 的路径；一次建议不超过 200 个。
        reason: 清理理由，便于日志审计。
        root: 清理根目录（绝对路径或相对工作目录）；自动清理模式下固定为触发目录，可留空。
        工具会拒绝清理压缩包、目录外文件、受保护目录、符号链接和超过 64MB 的文件。"""
        try:
            if not paths:
                return to_json({"ok": False, "error": "paths 不能为空"})
            if len(paths) > 500:
                return to_json(
                    {"ok": False, "error": f"一次最多清理 500 个文件，当前 {len(paths)} 个"}
                )
            root_path = fixed_root or resolve_local(settings, root or ".")
            return to_json(
                cleanup_core.cleanup_files(root_path, paths, directories=directories, reason=reason)
            )
        except Exception as exc:
            return to_json(error_payload(exc, root=str(root)))

    return [scan_cleanup_directory, cleanup_junk_files]
