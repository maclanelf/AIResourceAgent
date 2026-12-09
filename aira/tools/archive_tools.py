from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

from aira import archive as archive_core
from aira import sevenzip
from aira.config import Settings
from aira.formats import is_volume_name
from aira.info_api import query_unpack_info as query_info
from aira.naming import numbered_name_group, resolve_volume_entry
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


def _api_password_hints(settings: Settings, archive_path, resource_name: str = "") -> list[str]:
    if not settings.unpack_info_api_url.strip() or not settings.unpack_info_api_auto:
        return []
    archive_path = Path(archive_path)
    archive_name = archive_path.stem
    for suffix in (".part",):
        index = archive_name.lower().find(suffix)
        if index > 0 and archive_name[index + len(suffix):].isdigit():
            archive_name = archive_name[:index]
            break
    names = []
    if archive_path.parent.name and archive_path.parent.name not in names:
        names.append(archive_path.parent.name)
    if archive_name and archive_name not in names:
        names.append(archive_name)
    workdir_name = settings.workdir_path.name
    if workdir_name not in names:
        names.append(workdir_name)
    hints: list[str] = []
    for name in ([resource_name] if resource_name else names):
        try:
            info = query_info(settings, name)
        except Exception:
            continue
        if info.get("ok") and info.get("password_hints"):
            for hint in info["password_hints"]:
                if hint not in hints:
                    hints.append(hint)
    return hints


def _password_candidates(settings: Settings, archive_path, explicit: str = "", resource_name: str = ""):
    api_passwords = _api_password_hints(settings, archive_path, resource_name)
    candidates, sources = build_password_candidates(
        settings,
        explicit_password=None,
        extra_passwords=api_passwords,
        archive_path=archive_path,
        include_book=True,
        recursive_hints=True,
    )
    if explicit.strip():
        candidates = [explicit] + [item for item in candidates if item != explicit]
        sources["explicit"] = 1
    return candidates, sources


def make_archive_tools(
    settings: Settings,
    progress: Callable[[str], None] | None = None,
    locked_root: Path | None = None,
    resource_name: str = "",
) -> list:
    def local(path: str) -> Path:
        return resolve_local(settings, path, locked_root)

    def output(path: str, default: Path) -> Path | None:
        if locked_root is None:
            return local(path) if path.strip() else None
        target = local(path if path.strip() else str(default))
        if target == locked_root:
            raise ValueError("请在批次目录内指定全新的解压子目录")
        target.mkdir(parents=True, exist_ok=False)
        return target

    def clear_batch_archives(sources: list[Path]) -> list[str]:
        batch_root = locked_root.resolve()
        resolved = list(dict.fromkeys(path.resolve() for path in sources))
        for source in resolved:
            source.relative_to(batch_root)
            if not source.is_file() or source.is_symlink():
                raise ValueError(f"批次归档文件不存在或不安全: {source}")
        originals: list[Path] = []
        mapping_path = batch_root / ".aira-file-map.json"
        if settings.recycle_extracted_sources and mapping_path.is_file():
            mapping = json.loads(mapping_path.read_text(encoding="utf-8"))
            resource_root = batch_root.parent.resolve()
            for source in resolved:
                original = mapping.get(source.relative_to(batch_root).as_posix())
                if not original:
                    continue
                original_path = Path(original).resolve()
                original_path.relative_to(resource_root)
                if not original_path.is_file() or original_path.is_symlink():
                    raise ValueError(f"原始归档文件不存在或不安全: {original_path}")
                originals.append(original_path)
        trash = None
        if settings.recycle_extracted_sources:
            try:
                from send2trash import send2trash as trash
            except ImportError as exc:
                raise RuntimeError("缺少 send2trash，未删除原始归档或批次副本") from exc
        removed = []
        for original in dict.fromkeys(originals):
            trash(str(original))
            removed.append(f"回收站:{original.name}")
        for source in resolved:
            if trash:
                trash(str(source))
                removed.append(f"回收站:{source.name}")
            else:
                source.unlink()
                removed.append(f"临时副本:{source.name}")
        return removed

    def create_output(path: str, default: Path) -> Path | None:
        if locked_root is None:
            return local(path) if path.strip() else None
        target = local(path if path.strip() else str(default))
        if target == locked_root or target == default.parent:
            raise ValueError("请在批次目录内为该归档指定独立输出子目录")
        target.mkdir(parents=True, exist_ok=False)
        return target

    @tool
    def find_archives(path: str = "", recursive: bool = True) -> str:
        """扫描一个目录或单个文件，列出所有可识别压缩包（zip/rar/7z/tar/gz 等）。
        会通过文件头识别被改名的压缩包；path 为空时扫描工作目录。
        返回绝对路径、实际格式、是否改名与大小。"""
        try:
            base = local(path or ".")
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
    def inspect_archive_group(paths: list[str]) -> str:
        """只读检查编号候选组。can_extract=true 时调用 extract_archive_group；password_required=true 不妨碍已放行的分卷解压。"""
        try:
            resolved = [local(item) for item in paths]
            if not resolved:
                raise ValueError("paths 不能为空")
            group = numbered_name_group(resolved[0])
            requested = {item.resolve() for item in resolved}
            if group is None or {Path(item).resolve() for item in group["parts"]} != requested:
                return to_json({"ok": True, "confirmed_volume": False, "reason": "路径不构成一致的编号候选组"})
            report = archive_core.inspect_numbered_group(
                group["parts"], group["numbers"], group["base"],
                sevenzip.resolve_7z(settings.seven_zip_path) or settings.seven_zip_path,
            )
            report["normalized_part_names"] = [
                Path(name).name for name in report.get("normalized_part_names", [])
            ]
            report["candidate"] = group
            return to_json(report)
        except Exception as exc:
            return to_json(error_payload(exc))

    @tool
    def inspect_archive(path: str, password: str = "", resolve_volume: bool = True) -> str:
        """查看压缩包概览：实际格式、是否改名、是否加密、文件数量与部分文件名。
         path 支持分卷中的任意一卷（会自动定位主卷）。不会执行解压。
         resolve_volume: 是否按标准分卷规则自动定位主卷；模型判断为独立文件时传 false。
        password 可选；也会自动尝试环境变量密码、名称/说明线索和密码本。"""
        try:
            archive_path = local(path)
            if resolve_volume and is_volume_name(archive_path.name):
                archive_path = local(str(resolve_volume_entry(archive_path)))
            candidates, _ = _password_candidates(settings, archive_path, password, resource_name)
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
        """解压一个层级的单个压缩包，自动识别真实格式，支持改名、分卷与多密码。
         path: 压缩包路径（绝对路径或相对工作目录）；resolve_volume=true 时传分卷中任意一卷会自动切换到主卷。
        dest: 输出目录；留空则解压到主压缩包同级的同名文件夹。
        password: 针对这个压缩包的明确密码（不同压缩包可分别传入）。嵌套归档会优先继承父级密码。
        还会自动尝试：解压信息接口中的密码、压缩包名称/说明文本中的密码、
        以及密码本（默认 D:\\password.txt）。
         recurse: 是否自动递归。监控批次应关闭递归，逐层确认处理。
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
            archive_path = local(path)
            if resolve_volume and is_volume_name(archive_path.name):
                archive_path = local(str(resolve_volume_entry(archive_path)))
            candidates, sources = _password_candidates(settings, archive_path, password, resource_name)
            default_dest = archive_path.parent / archive_core.suggest_dest_name(archive_path)
            dest_path = create_output(dest, default_dest)

            def password_provider(path) -> list[str]:
                return _password_candidates(settings, path, resource_name=resource_name)[0]

            report = archive_core.extract_archive(
                archive_path,
                dest_path,
                passwords=candidates,
                recurse=recurse if locked_root is None else False,
                seven_zip_path=seven_path,
                password_provider=password_provider,
                progress=progress,
                resolve_volume=resolve_volume,
                allow_password_api=False,
            )
            if locked_root is not None:
                if report.get("errors"):
                    raise RuntimeError("解压结果含失败项，保留批次归档副本: " + "; ".join(report["errors"]))
                removed_sources = [archive_path, *(report.get("source_parts") or [])]
                removed = clear_batch_archives([Path(item) for item in removed_sources])
                report["removed_batch_archives"] = removed
                if progress:
                    progress("已清理批次归档副本: " + ", ".join(removed))
            report["password_sources"] = sources
            payload = compact_report(report)
            if locked_root is None:
                payload["report_file"] = save_report(settings, "extract", report)
            return to_json(payload)
        except Exception as exc:
            return to_json(error_payload(exc, path=str(path)))

    @tool
    def extract_archive_group(paths: list[str], dest: str = "", password: str = "") -> str:
        """验证编号候选组为分卷后，从临时标准首卷解压一层；监控批次会在成功后清理批次副本。"""
        try:
            availability = sevenzip.status(settings)
            if not availability.get("available"):
                return to_json({"ok": False, "error": "7-Zip 不可用", "seven_zip": availability})
            resolved = [local(item) for item in paths]
            if not resolved:
                raise ValueError("paths 不能为空")
            group = numbered_name_group(resolved[0])
            requested = {item.resolve() for item in resolved}
            if group is None or {Path(item).resolve() for item in group["parts"]} != requested:
                raise ValueError("路径不构成一致的编号候选组")
            candidates, sources = _password_candidates(settings, resolved[0], password, resource_name)

            def password_provider(path) -> list[str]:
                return _password_candidates(settings, path, resource_name=resource_name)[0]

            default_dest = resolved[0].parent / group["base"]
            dest_path = create_output(dest, default_dest)
            report = archive_core.extract_numbered_group(
                group["parts"], group["numbers"], group["base"], dest_path,
                passwords=candidates, seven_zip_path=availability.get("path") or settings.seven_zip_path,
                progress=progress, password_provider=password_provider,
                recurse=locked_root is None,
            )
            if locked_root is not None:
                if report.get("errors"):
                    raise RuntimeError("解压结果含失败项，保留批次分卷副本: " + "; ".join(report["errors"]))
                removed = clear_batch_archives([Path(item) for item in group["parts"]])
                report["removed_batch_archives"] = removed
                if progress:
                    progress("已清理批次分卷副本: " + ", ".join(removed))
            report["password_sources"] = sources
            payload = compact_report(report)
            if locked_root is None:
                payload["report_file"] = save_report(settings, "extract-group", report)
            return to_json(payload)
        except Exception as exc:
            return to_json(error_payload(exc))

    @tool
    def list_files(path: str = "", limit: int = 200) -> str:
        """列出目录内的文件与子目录（相对路径和大小），用于检查解压结果或上传来源。
        path 为空时列出工作目录；limit 控制最多返回的条目数。"""
        try:
            base = local(path or ".")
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

    return [find_archives, inspect_archive_group, inspect_archive, extract_archive, extract_archive_group, list_files]


def make_unpack_tools(
    settings: Settings,
    progress: Callable[[str], None] | None = None,
    locked_root: Path | None = None,
    resource_name: str = "",
) -> list:
    return make_analysis_tools(settings, locked_root, resource_name) + make_archive_tools(
        settings, progress=progress, locked_root=locked_root, resource_name=resource_name,
    )
