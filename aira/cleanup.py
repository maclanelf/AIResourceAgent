from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from aira.formats import format_info
from aira.passwords import PASSWORD_KEY_RE, decode_text_file

SKIP_DIR_NAMES = {
    ".aira",
    "__pycache__",
    ".git",
    ".svn",
    ".idea",
    ".vscode",
    "node_modules",
    "$recycle.bin",
    "system volume information",
}
HARD_JUNK_NAMES = {"desktop.ini", "thumbs.db", ".ds_store", "folder.ini"}
HARD_JUNK_SUFFIXES = {
    ".url",
    ".website",
    ".webloc",
    ".lnk",
    ".htm",
    ".html",
    ".mht",
    ".mhtml",
}
IMAGE_SUFFIXES = {
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".bmp",
    ".webp",
    ".ico",
    ".tif",
    ".tiff",
    ".heic",
}
EXECUTABLE_SUFFIXES = {".apk", ".exe", ".msi", ".scr", ".pif"}
MEDIA_SUFFIXES = {
    ".mp4",
    ".mkv",
    ".avi",
    ".mov",
    ".wmv",
    ".flv",
    ".webm",
    ".ts",
    ".m2ts",
    ".mp3",
    ".flac",
    ".wav",
    ".ape",
    ".aac",
    ".m4a",
    ".ogg",
}
DOCUMENT_SUFFIXES = {
    ".pdf",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".ppt",
    ".pptx",
    ".epub",
    ".mobi",
    ".azw3",
    ".djvu",
    ".chm",
}
TEXT_LIKE_SUFFIXES = {".txt", ".md", ".nfo", ".url", ".html", ".htm", ".mht", ".mhtml", ".log", ".ini"}
STRONG_PROMO_KEYWORDS = (
    "官网",
    "官方网站",
    "网址",
    "网址大全",
    "网站",
    "更多资源",
    "更多精彩",
    "更多软件",
    "资源站",
    "资源网",
    "资源下载",
    "下载站",
    "下载地址",
    "高速下载",
    "免费下载",
    "立即下载",
    "点击下载",
    "点击访问",
    "微信",
    "微信公众号",
    "公众号",
    "扫码",
    "扫一扫",
    "二维码",
    "关注",
    "加群",
    "QQ群",
    "qq群",
    "交流群",
    "客服",
    "联系方式",
    "广告",
    "推广",
    "赞助",
    "捐赠",
    "打赏",
    "淘宝",
    "拼多多",
    "破解",
    "破解版",
    "注册机",
    "激活工具",
    "激活码",
    "序列号",
    "绿色版",
    "免安装",
    "免责声明",
    "版权",
    "侵权",
)
SOFT_KEYWORDS = (
    "说明",
    "教程",
    "必看",
    "注意",
    "提示",
    "安装",
    "下载",
    "使用",
    "更新",
    "readme",
    "help",
)
URL_RE = re.compile(
    r"(https?://|www\.|[a-z0-9][a-z0-9-]*\.(?:com|net|org|cn|cc|vip|top|xyz|me|info|io|tv|app)\b)",
    re.IGNORECASE,
)
LARGE_FILE_BYTES = 20 * 1024 * 1024
MAX_CANDIDATE_BYTES = 64 * 1024 * 1024
PREVIEW_MAX_BYTES = 128 * 1024
CANDIDATE_THRESHOLD = 20


def _skip_dir(name: str) -> bool:
    lowered = name.casefold()
    return lowered in SKIP_DIR_NAMES or lowered.startswith(".aira-")


def _relative(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def _promo_hits(text: str, keywords: tuple[str, ...]) -> list[str]:
    lowered = text.casefold()
    hits: list[str] = []
    for keyword in keywords:
        if keyword.casefold() in lowered and keyword not in hits:
            hits.append(keyword)
            if len(hits) >= 8:
                break
    return hits


def _is_archive(path: Path) -> bool:
    try:
        info = format_info(path)
    except Exception:
        return False
    return info["effective_format"] != "unknown" or info["volume"] is not None


def _read_preview(path: Path, size: int, limit: int) -> str:
    if size <= 0 or size > 4 * 1024 * 1024:
        return ""
    text = decode_text_file(path, max_bytes=min(size, PREVIEW_MAX_BYTES))
    if not text:
        return ""
    return " ".join(text.split())[:limit]


def _preview_candidate(record: dict[str, Any]) -> bool:
    if record["suffix"] in TEXT_LIKE_SUFFIXES:
        return True
    stem = record["path"].stem.casefold()
    return any(
        word in stem
        for word in ("readme", "说明", "必看", "密码", "教程", "网址", "广告", "推广", "安装")
    )


def scan_directory(
    root: str | Path,
    max_entries: int = 200,
    preview_chars: int = 200,
) -> dict[str, Any]:
    base = Path(root).expanduser().resolve()
    if not base.is_dir():
        raise NotADirectoryError(f"清理目录不存在或不是目录: {base}")
    preview_limit = max(0, min(int(preview_chars), 1000))

    records: list[dict[str, Any]] = []
    archives: list[dict[str, Any]] = []
    large_files: list[dict[str, Any]] = []
    extension_stats: dict[str, list[int]] = {}
    file_count = 0
    total_bytes = 0
    directory_records: list[dict[str, Any]] = []

    for current, dirs, names in os.walk(base):
        dirs[:] = sorted(name for name in dirs if not _skip_dir(name))
        for dirname in dirs:
            directory = Path(current) / dirname
            relative_dir = _relative(directory, base)
            signals = _promo_hits(dirname, STRONG_PROMO_KEYWORDS)
            if signals:
                directory_records.append({
                    "path": relative_dir,
                    "signals": ["目录名含推广关键字: " + "、".join(signals[:6])],
                })
        for name in sorted(names):
            path = Path(current) / name
            if path.is_symlink():
                continue
            try:
                if not path.is_file():
                    continue
                size = path.stat().st_size
            except OSError:
                continue
            suffix = path.suffix.casefold()
            relative = _relative(path, base)
            parent = Path(relative).parent.as_posix()
            file_count += 1
            total_bytes += size
            bucket = extension_stats.setdefault(suffix or "(无扩展名)", [0, 0])
            bucket[0] += 1
            bucket[1] += size

            if _is_archive(path):
                if len(archives) < 100:
                    archives.append({"path": relative, "size": size})
                continue

            if suffix in MEDIA_SUFFIXES or suffix in DOCUMENT_SUFFIXES or size >= LARGE_FILE_BYTES:
                if len(large_files) < 50:
                    large_files.append(
                        {"path": relative, "size": size, "suffix": suffix}
                    )

            records.append(
                {
                    "path": path,
                    "relative": relative,
                    "parent": parent,
                    "suffix": suffix,
                    "size": size,
                }
            )

    directory_stats: dict[str, dict[str, int]] = {}
    for record in records:
        stats = directory_stats.setdefault(
            record["parent"],
            {"file_count": 0, "image_count": 0, "image_bytes": 0, "total_bytes": 0},
        )
        stats["file_count"] += 1
        stats["total_bytes"] += record["size"]
        if record["suffix"] in IMAGE_SUFFIXES:
            stats["image_count"] += 1
            stats["image_bytes"] += record["size"]

    candidates: list[dict[str, Any]] = []
    candidate_bytes = 0
    for record in records:
        path = record["path"]
        relative = record["relative"]
        parent = record["parent"]
        suffix = record["suffix"]
        size = record["size"]
        stem = path.stem
        score = 0
        signals: list[str] = []

        if path.name.casefold() in HARD_JUNK_NAMES:
            score += 100
            signals.append("系统或目录垃圾文件")
        if suffix in HARD_JUNK_SUFFIXES:
            score += 80
            signals.append(f"推广/网页类后缀 {suffix}")

        name_hits = _promo_hits(stem, STRONG_PROMO_KEYWORDS)
        if name_hits:
            score += 50
            signals.append("文件名含推广关键字: " + "、".join(name_hits[:6]))
        if URL_RE.search(stem):
            score += 50
            signals.append("文件名含网址或域名")
        soft_hits = _promo_hits(stem, SOFT_KEYWORDS)
        if soft_hits:
            score += 15
            signals.append("文件名含说明/安装类关键字: " + "、".join(soft_hits[:4]))

        if parent not in {"", "."}:
            parent_hits = _promo_hits(parent, STRONG_PROMO_KEYWORDS)
            if parent_hits:
                score += 15
                signals.append("所在目录名含推广关键字: " + "、".join(parent_hits[:4]))

        if suffix in TEXT_LIKE_SUFFIXES:
            if size <= 2 * 1024 * 1024:
                score += 30
                signals.append("小型文本/网页类文件")
            else:
                score -= 20
                signals.append("文本文件较大，谨慎处理")
        if suffix in IMAGE_SUFFIXES:
            score += 15
            if size <= 2 * 1024 * 1024:
                score += 10
                signals.append("小型图片")
            if parent in {"", "."}:
                score += 10
                signals.append("位于根目录")
            parent_stats = directory_stats.get(parent) or {}
            if parent_stats.get("image_count", 0) >= 8 and parent_stats.get("image_bytes", 0) >= 4 * 1024 * 1024:
                score -= 35
                signals.append("图片成组出现，可能是资源主体")
        if suffix == ".apk":
            if size <= 20 * 1024 * 1024:
                score += 35
                signals.append("小型 APK 安装包，需判断是资源主体还是推广捆绑")
            else:
                score += 10
                signals.append("APK 安装包，需判断是资源主体还是推广捆绑")
        elif suffix in EXECUTABLE_SUFFIXES:
            if size <= 10 * 1024 * 1024:
                score += 30
                signals.append("小型可执行/安装文件，可能是捆绑推广程序")
            else:
                score += 15
                signals.append("可执行/安装文件，需判断是资源主体还是推广程序")
        if suffix == ".torrent":
            score += 25
            signals.append("种子文件")
        if size == 0:
            score += 20
            signals.append("空文件")
        if 0 < size <= 32 * 1024:
            score += 10
        if size >= LARGE_FILE_BYTES:
            score -= 40
            signals.append("体积较大，谨慎处理")
        if suffix in MEDIA_SUFFIXES:
            score -= 80
        if suffix in DOCUMENT_SUFFIXES:
            score -= 40

        preview = ""
        if _preview_candidate(record):
            preview = _read_preview(path, size, preview_limit)
            if preview:
                if URL_RE.search(preview):
                    score += 20
                    signals.append("文本内容含网址")
                preview_hits = _promo_hits(preview, STRONG_PROMO_KEYWORDS)
                if preview_hits:
                    score += 25
                    signals.append("文本内容含推广关键字: " + "、".join(preview_hits[:6]))
                if PASSWORD_KEY_RE.search(preview):
                    signals.append("文本提到密码/解压信息")

        if score < CANDIDATE_THRESHOLD or size > MAX_CANDIDATE_BYTES:
            continue

        entry: dict[str, Any] = {
            "path": relative,
            "size": size,
            "suffix": suffix,
            "score": score,
            "signals": signals,
        }
        if preview:
            entry["preview"] = preview
        parent_stats = directory_stats.get(parent)
        if parent_stats is not None and parent not in {"", "."}:
            entry["parent"] = {
                "path": parent,
                "file_count": parent_stats["file_count"],
                "image_count": parent_stats["image_count"],
                "total_bytes": parent_stats["total_bytes"],
            }
        candidates.append(entry)
        candidate_bytes += size

    candidates.sort(key=lambda item: (-item["score"], item["size"], item["path"]))
    limit = max(1, min(int(max_entries), 800))
    truncated = len(candidates) > limit
    summary = [
        {"suffix": suffix, "count": values[0], "bytes": values[1]}
        for suffix, values in extension_stats.items()
    ]
    summary.sort(key=lambda item: (-item["bytes"], item["suffix"]))

    return {
        "ok": True,
        "root": str(base),
        "file_count": file_count,
        "total_bytes": total_bytes,
        "candidate_count": len(candidates),
        "candidate_bytes": candidate_bytes,
        "candidates": candidates[:limit],
        "directory_candidates": directory_records[:limit],
        "truncated": truncated,
        "archives": archives,
        "archives_truncated": len(archives) >= 100,
        "large_files": large_files,
        "extension_summary": summary[:30],
        "guidance": [
            "候选分数只是启发式提示，不是删除建议；请结合预览、所在目录和资源类型判断。",
            "压缩包不会出现在候选中，清理工具也会拒绝删除压缩包。",
            "apk/exe 可能本身就是资源，只有明确是推广、捆绑安装器或无关广告时才清理。",
            "成组出现的中大型图片、音视频、文档通常是资源主体，应保留。",
            "不确定用途的文件一律保留。",
        ],
    }


def cleanup_files(
    root: str | Path,
    paths: list[str],
    directories: list[str] | None = None,
    reason: str = "",
) -> dict[str, Any]:
    base = Path(root).expanduser().resolve()
    if not base.is_dir():
        raise NotADirectoryError(f"清理目录不存在或不是目录: {base}")

    result: dict[str, Any] = {
        "ok": True,
        "root": str(base),
        "reason": reason,
        "cleaned": [],
        "cleaned_bytes": 0,
        "skipped": [],
        "failed": [],
        "cleaned_directories": [],
    }

    try:
        from send2trash import send2trash
    except ImportError:
        return {
            "ok": False,
            "root": str(base),
            "reason": reason,
            "error": "缺少 send2trash，无法安全地清理文件。",
            "cleaned": [],
            "cleaned_bytes": 0,
            "skipped": [],
            "failed": [],
        }

    seen: set[str] = set()
    directory_paths: list[Path] = []
    for raw in directories or []:
        candidate = Path(str(raw or "").strip())
        if not str(raw or "").strip():
            continue
        if not candidate.is_absolute():
            candidate = base / candidate
        try:
            resolved = candidate.resolve()
            relative = resolved.relative_to(base)
        except (OSError, ValueError):
            result["skipped"].append({"path": str(raw), "reason": "目录不在清理根目录内"})
            continue
        if resolved == base or resolved.is_symlink() or not resolved.is_dir():
            result["skipped"].append({"path": str(raw), "reason": "不是可清理的普通目录"})
            continue
        if any(part.casefold() in SKIP_DIR_NAMES or part.casefold().startswith(".aira") for part in relative.parts):
            result["skipped"].append({"path": str(raw), "reason": "位于受保护目录"})
            continue
        directory_paths.append(resolved)

    for directory in sorted(set(directory_paths), key=lambda item: len(item.parts), reverse=True):
        if any(parent in directory.parents for parent in directory_paths if parent != directory):
            continue
        try:
            contents = list(directory.rglob("*"))
            files = [item for item in contents if item.is_file()]
            if any(item.is_symlink() for item in contents):
                result["skipped"].append({"path": _relative(directory, base), "reason": "目录中包含符号链接"})
                continue
            if any(_is_archive(item) for item in files):
                result["skipped"].append({"path": _relative(directory, base), "reason": "目录中仍包含压缩包"})
                continue
            size = sum(item.stat().st_size for item in files)
            from send2trash import send2trash

            send2trash(str(directory))
            result["cleaned_directories"].append({"path": _relative(directory, base), "size": size})
            result["cleaned_bytes"] += size
        except Exception as exc:
            result["failed"].append({"path": _relative(directory, base), "error": f"{type(exc).__name__}: {exc}"})

    for raw in paths:
        text = str(raw or "").strip()
        if not text:
            continue
        if any(
            raw_path == resolved or raw_path in resolved.parents
            for raw_path in directory_paths
        ):
            continue
        candidate = Path(text)
        if not candidate.is_absolute():
            candidate = base / candidate
        if candidate.is_symlink():
            result["skipped"].append({"path": text, "reason": "符号链接不清理"})
            continue
        try:
            resolved = candidate.resolve()
        except OSError:
            resolved = candidate
        key = str(resolved).casefold()
        if key in seen:
            continue
        seen.add(key)

        try:
            relative = resolved.relative_to(base)
        except ValueError:
            result["skipped"].append({"path": text, "reason": "不在清理根目录内"})
            continue
        if resolved == base or resolved.is_symlink():
            result["skipped"].append({"path": text, "reason": "不是可清理的普通文件"})
            continue
        if any(
            part.casefold() in SKIP_DIR_NAMES or part.casefold().startswith(".aira-")
            for part in relative.parts[:-1]
        ):
            result["skipped"].append({"path": text, "reason": "位于受保护目录"})
            continue
        try:
            if not resolved.is_file():
                result["skipped"].append({"path": text, "reason": "文件不存在"})
                continue
            size = resolved.stat().st_size
        except OSError as exc:
            result["skipped"].append({"path": text, "reason": f"无法读取: {exc}"})
            continue
        if size > MAX_CANDIDATE_BYTES:
            result["skipped"].append({"path": text, "reason": "文件过大，需人工确认"})
            continue
        if _is_archive(resolved):
            result["skipped"].append({"path": text, "reason": "压缩包受保护"})
            continue
        try:
            send2trash(str(resolved))
        except Exception as exc:
            result["failed"].append(
                {"path": text, "error": f"{type(exc).__name__}: {exc}"}
            )
            continue
        result["cleaned"].append({"path": _relative(resolved, base), "size": size})
        result["cleaned_bytes"] += size

    result["ok"] = not result["failed"]
    return result
