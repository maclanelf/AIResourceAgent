from __future__ import annotations

from typing import Callable

from aira import archive as archive_core
from aira import sevenzip
from aira.config import Settings
from aira.formats import is_volume_name
from aira.info_api import query_unpack_info as query_info
from aira.naming import resolve_volume_entry
from aira.passwords import build_password_candidates
from aira.tools.analysis_tools import make_analysis_tools
from aira.tools.common import (
    compact_report,
    error_payload,
    resolve_local,
    save_report,
    to_json,
)
from langchain_core.tools import tool


def _api_password_hints(settings: Settings, archive_path) -> list[str]:
    if not settings.unpack_info_api_url.strip() or not settings.unpack_info_api_auto:
        return []
    names = [archive_path.parent.name]
    workdir_name = settings.workdir_path.name
    if workdir_name not in names:
        names.append(workdir_name)
    for name in names:
        try:
            info = query_info(settings, name)
        except Exception:
            continue
        if info.get("ok") and info.get("password_hints"):
            return list(info["password_hints"])
    return []


def make_archive_tools(
    settings: Settings,
    progress: Callable[[str], None] | None = None,
) -> list:
    @tool
    def find_archives(path: str = "", recursive: bool = True) -> str:
        """扫描一个目录或单个文件，列出所有可识别压缩包（zip/rar/7z/tar/gz 等）。
        会通过文件头识别被改名的压缩包；path 为空时扫描工作目录。
        返回绝对路径、实际格式、是否改名与大小。"""
        try:
            base = resolve_local(settings, path or ".")
            archives = archive_core.find_archives(base, recursive=recursive)
            return to_json(
                {
                    "ok": True,
                    "root": str(base),
                    "count": len(archives),
                    "archives": archives[:200],
                    "truncated": len(archives) > 200,
                }
            )
        except Exception as exc:
            return to_json(error_payload(exc))

    @tool
    def inspect_archive(path: str, password: str = "", resolve_volume: bool = True) -> str:
        """查看压缩包概览：实际格式、是否改名、是否加密、文件数量与部分文件名。
         path 支持分卷中的任意一卷（会自动定位主卷）。不会执行解压。
         resolve_volume: 是否按标准分卷规则自动定位主卷；模型判断为独立文件时传 false。
        password 可选；也会自动尝试环境变量密码、名称/说明线索和密码本。"""
        try:
            archive_path = resolve_local(settings, path)
            if resolve_volume and is_volume_name(archive_path.name):
                archive_path = resolve_volume_entry(archive_path).resolve()
            candidates, _ = build_password_candidates(
                settings,
                explicit_password=password,
                archive_path=archive_path,
            )
            seven = sevenzip.resolve_7z(settings.seven_zip_path)
            report = archive_core.inspect_archive(
                archive_path,
                passwords=candidates,
                seven_zip_path=seven or settings.seven_zip_path,
                resolve_volume=resolve_volume,
            )
            return to_json(report)
        except Exception as exc:
            return to_json(error_payload(exc))

    @tool
    def extract_archive(
        path: str,
        dest: str = "",
        password: str = "",
        recurse: bool = True,
        resolve_volume: bool = True,
    ) -> str:
        """解压压缩包，自动识别真实格式，支持改名压缩包、分卷、嵌套与多密码。
         path: 压缩包路径（绝对路径或相对工作目录）；resolve_volume=true 时传分卷中任意一卷会自动切换到主卷。
        dest: 输出目录；留空则解压到主压缩包同级的同名文件夹。
        password: 针对这个压缩包的明确密码（不同压缩包可分别传入）。
        还会自动尝试：解压信息接口中的密码、压缩包名称/说明文本中的密码、
        以及密码本（默认 D:\\password.txt）。
        recurse: 是否自动解压内部嵌套的压缩包。
        resolve_volume: 是否按标准分卷规则自动定位主卷；默认为 true。模型已判断为独立文件时传 false。
        返回输出目录、文件数、文件清单、密码来源统计与错误信息。"""
        try:
            availability = sevenzip.status(settings)
            if not availability.get("available"):
                return to_json(
                    {
                        "ok": False,
                        "error": "7-Zip 不可用。请先调用 ensure_7z 自动下载安装（或配置 SEVEN_ZIP_PATH）后再解压。",
                        "seven_zip": availability,
                    }
                )
            seven_path = availability.get("path") or settings.seven_zip_path
            archive_path = resolve_local(settings, path)
            if resolve_volume and is_volume_name(archive_path.name):
                archive_path = resolve_volume_entry(archive_path).resolve()
            extra_passwords = [] if password.strip() else _api_password_hints(settings, archive_path)
            candidates, sources = build_password_candidates(
                settings,
                explicit_password=password,
                archive_path=archive_path,
                extra_passwords=extra_passwords,
            )
            dest_path = resolve_local(settings, dest) if dest.strip() else None

            def password_provider(path) -> list[str]:
                return _api_password_hints(settings, path)

            report = archive_core.extract_archive(
                archive_path,
                dest_path,
                passwords=candidates,
                recurse=recurse,
                seven_zip_path=seven_path,
                password_provider=password_provider,
                progress=progress,
                resolve_volume=resolve_volume,
            )
            report["password_sources"] = sources
            report_file = save_report(settings, "extract", report)
            payload = compact_report(report)
            payload["report_file"] = report_file
            return to_json(payload)
        except Exception as exc:
            return to_json(error_payload(exc, path=str(path)))

    @tool
    def list_files(path: str = "", limit: int = 200) -> str:
        """列出目录内的文件与子目录（相对路径和大小），用于检查解压结果或上传来源。
        path 为空时列出工作目录；limit 控制最多返回的条目数。"""
        try:
            base = resolve_local(settings, path or ".")
            if not base.exists():
                raise FileNotFoundError(f"路径不存在: {base}")
            if base.is_file():
                return to_json(
                    {
                        "ok": True,
                        "root": str(base),
                        "is_file": True,
                        "files": [{"path": base.name, "size": base.stat().st_size}],
                    }
                )

            directories = sorted(
                (item for item in base.iterdir() if item.is_dir()),
                key=lambda item: item.name.lower(),
            )
            files = sorted(
                (item for item in base.rglob("*") if item.is_file()),
                key=lambda item: str(item).lower(),
            )
            total_bytes = 0
            entries: list[dict] = [
                {"path": item.name + "/", "is_dir": True} for item in directories
            ]
            for item in files:
                try:
                    size = item.stat().st_size
                except OSError:
                    size = 0
                total_bytes += size
                entries.append(
                    {"path": item.relative_to(base).as_posix(), "size": size, "is_dir": False}
                )
            return to_json(
                {
                    "ok": True,
                    "root": str(base),
                    "file_count": len(files),
                    "directory_count": len(directories),
                    "total_bytes": total_bytes,
                    "entries": entries[: max(1, limit)],
                    "truncated": len(entries) > max(1, limit),
                }
            )
        except Exception as exc:
            return to_json(error_payload(exc))

    return [find_archives, inspect_archive, extract_archive, list_files]


def make_unpack_tools(
    settings: Settings,
    progress: Callable[[str], None] | None = None,
) -> list:
    return make_analysis_tools(settings) + make_archive_tools(settings, progress=progress)
