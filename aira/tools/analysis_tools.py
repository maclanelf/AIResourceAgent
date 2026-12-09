from __future__ import annotations

from pathlib import Path

from aira import sevenzip
from aira.config import Settings
from aira.info_api import compact_info
from aira.info_api import query_unpack_info as query_info
from aira.naming import analyze_directory
from aira.passwords import TEXT_SUFFIXES, decode_text_file, hints_from_text, password_book_info
from aira.tools.common import error_payload, resolve_local, to_json
from langchain_core.tools import tool


def _advice(analysis: dict) -> list[str]:
    tips: list[str] = []
    if analysis.get("truncated"):
        tips.append("目录文件数量超过扫描上限，分析可能不完整；建议缩小到具体资源目录后重新分析。")

    seven = analysis.get("seven_zip") or {}
    if not seven.get("available"):
        tips.append("7-Zip 当前不可用：先调用 ensure_7z 自动下载安装。")

    info_api = analysis.get("info_api") or {}
    if info_api.get("configured") and not info_api.get("ok"):
        tips.append(f"解压信息接口查询失败：{info_api.get('error', '未知错误')}；可继续用密码本和环境密码尝试。")

    groups = analysis.get("groups") or []
    if not groups:
        tips.append("目录中未发现可识别压缩包；检查路径，或先查看是否使用了未知扩展名。")

    incomplete = [group for group in groups if not group.get("complete", True)]
    if incomplete:
        names = "、".join(group.get("primary", "") for group in incomplete[:3])
        tips.append(f"存在分卷不完整的分组（{names}），缺卷通常无法解压，应先向用户确认补卷。")

    renamed = [group for group in groups if group.get("renamed")]
    if renamed:
        tips.append(
            "存在改名压缩包：renamed=true 的组可按实际 format 直接解压，"
            "extract_archive 会按文件真实内容识别，不需要改回原后缀。"
        )

    volume_groups = [group for group in groups if group.get("kind") != "single"]
    if volume_groups:
        tips.append("仅对已确认的标准分卷组解压 primary；possible_part_sets 是文件名线索，必须结合格式和上下文判断。")

    if analysis.get("possible_part_sets"):
        tips.append("发现 .partNN 同名文件候选；这只是名称线索，不会自动合并。结合文件头、inspect_archive、编号/大小和说明判断是否真为分卷。")

    hints = analysis.get("password_hints") or []
    info = analysis.get("info_api") or {}
    api_hints = info.get("password_hints") or []
    if hints or api_hints:
        tips.append("存在密码线索（名称/说明/信息接口）：优先使用信息接口返回的密码，其次说明文本中的密码。")
    else:
        tips.append("没有显式密码线索：extract_archive 会自动尝试接口、名称/说明线索和密码本。")

    if len(groups) > 1:
        tips.append("目录含多个压缩包：逐个解压，每个包可传入不同 password。")

    if analysis.get("text_notes"):
        tips.append("目录中存在说明文本，可结合 text_notes 理解解压顺序、密码或分卷要求。")

    return tips


def _layer_inventory(root: Path, limit: int = 500) -> dict:
    entries = []
    truncated = False
    iterator = root.rglob("*")
    for item in iterator:
        if any(part.startswith(".aira") for part in item.relative_to(root).parts[:-1]):
            continue
        if item.is_dir():
            entries.append({"path": item.relative_to(root).as_posix() + "/", "is_dir": True})
        elif item.is_file():
            try:
                size = item.stat().st_size
            except OSError:
                size = 0
            entry = {"path": item.relative_to(root).as_posix(), "is_dir": False, "size": size}
            if item.suffix.lower() in TEXT_SUFFIXES and size <= 512 * 1024:
                text = decode_text_file(item)
                hints = hints_from_text(text)
                if hints:
                    entry["password_hints"] = hints
                if any(token in item.name.lower() for token in ("readme", "说明", "密码", "解压", "教程")):
                    entry["note_preview"] = " ".join(text.split())[:500]
            entries.append(entry)
        if len(entries) >= limit:
            truncated = True
            break
    return {"entries": entries, "truncated": truncated}


def make_analysis_tools(settings: Settings, locked_root: Path | None = None, resource_name: str = "") -> list:
    @tool
    def ensure_7z(install_if_missing: bool = True) -> str:
        """确认解压工具 7-Zip 是否可用。系统中不存在时，会从 7-zip.org 官方地址下载
        便携版并安装到当前用户目录（无需管理员权限）。处理任何压缩包前都应先调用。
        install_if_missing 为 false 时只检测、不下载。"""
        try:
            return to_json(
                sevenzip.ensure_7z(settings, install_if_missing=install_if_missing)
            )
        except Exception as exc:
            return to_json(error_payload(exc))

    @tool
    def analyze_unpack_directory(path: str = "", recursive: bool = True) -> str:
        """全面分析准备解压的目录，专门处理分卷、改名、嵌套、多密码等复杂情况。
        返回：
        - groups: 压缩包分组，含 primary 入口文件、实际 format、renamed、分卷完整性、parts、密码线索；
        - possible_part_sets: 按 .partNN 名称聚合的待判断候选，不能据此直接按分卷解压；
        - text_notes/password_hints: 说明文本与密码线索；
        - seven_zip/password_book: 工具与密码本状态；
        - info_api: 按目录名查询到的解压密码/说明信息（若配置了接口）；
        - advice: 建议的处理顺序。
        path 为空时分析工作目录；recursive 控制是否递归子目录。
        分析后只对确认的分卷组 primary 调用 extract_archive。"""
        try:
            root = resolve_local(settings, path or ".", locked_root)
            analysis = analyze_directory(root, recursive=recursive)
            if root.is_dir():
                analysis["layer_inventory"] = _layer_inventory(root)
            analysis["seven_zip"] = sevenzip.status(settings)
            analysis["password_book"] = password_book_info(settings)
            if settings.unpack_info_api_url.strip():
                lookup_name = resource_name or (root.name if root.is_dir() else root.parent.name)
                info = query_info(settings, lookup_name)
                analysis["info_api"] = compact_info(info)
            else:
                analysis["info_api"] = {"configured": False}
            analysis["advice"] = _advice(analysis)
            return to_json(analysis)
        except Exception as exc:
            return to_json(error_payload(exc))

    @tool
    def query_unpack_info(directory_name: str = "") -> str:
        """按目录名查询解压信息接口（GET），实际请求为 UNPACK_INFO_API_URL?name=目录名。
        接口可能返回多条记录，每条记录多个字段、多条 AI 解压说明；工具会把所有记录、字段、
        说明与密码线索整理成 records/instructions/password_hints。
        directory_name 留空时使用工作目录名；也接受目录完整路径（自动取最后一级目录名）。
        嵌套解压时可对每个内部目录分别调用本工具。"""
        try:
            info = query_info(settings, resource_name or directory_name)
            return to_json(compact_info(info))
        except Exception as exc:
            return to_json(error_payload(exc))

    return [ensure_7z, analyze_unpack_directory, query_unpack_info]
