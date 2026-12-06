from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from aira.formats import format_info, is_archive_name, match_volume, suggest_dest_name
from aira.passwords import (
    PASSWORD_KEY_RE,
    TEXT_SUFFIXES,
    decode_text_file,
    hints_from_archive_context,
    hints_from_text,
)

SKIP_DIRS = {".aira", "__pycache__", ".git", ".svn", ".idea", ".vscode"}
NOTE_KEY_RE = PASSWORD_KEY_RE
PART_NAME_RE = re.compile(r"^(?P<base>.+)\.part(?P<num>\d+)\.(?P<ext>[^.]+)$", re.IGNORECASE)


def _iter_files(root: Path, recursive: bool, max_files: int) -> tuple[list[Path], bool]:
    files: list[Path] = []
    truncated = False
    if root.is_file():
        return [root], False

    if not recursive:
        for item in root.iterdir():
            if item.is_file():
                files.append(item)
                if len(files) >= max_files:
                    return files, True
        return files, False

    for current, dirs, names in os.walk(root):
        dirs[:] = [
            directory
            for directory in dirs
            if directory not in SKIP_DIRS and not directory.startswith(".aira-")
        ]
        for name in names:
            files.append(Path(current) / name)
            if len(files) >= max_files:
                truncated = True
                return files, truncated
    return files, truncated


def _record(path: Path) -> dict[str, Any]:
    info = format_info(path)
    try:
        size = path.stat().st_size
    except OSError:
        size = 0
    return {
        "path": str(path),
        "name": path.name,
        "size": size,
        "extension_format": info["extension_format"],
        "sniffed_format": info["sniffed_format"],
        "effective_format": info["effective_format"],
        "renamed": info["renamed"],
        "volume": info["volume"],
        "is_archive": info["effective_format"] != "unknown" or info["volume"] is not None,
    }


def _part_name_candidates(files: list[Path]) -> list[dict[str, Any]]:
    possible: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for path in files:
        match = PART_NAME_RE.match(path.name)
        if match is None:
            continue
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        info = format_info(path)
        key = (str(path.parent).lower(), match.group("base").lower(), match.group("ext").lower())
        possible.setdefault(key, []).append(
            {
                "path": str(path),
                "name": path.name,
                "part_number": int(match.group("num")),
                "size": size,
                "detected_format": info["effective_format"],
                "sniffed_format": info["sniffed_format"],
            }
        )

    candidates = []
    for parts in possible.values():
        if len(parts) < 2:
            continue
        parts.sort(key=lambda item: item["part_number"])
        candidates.append(
            {
                "reason": "文件名具有相同主体和 .partNN 后缀；仅为待判断候选，不代表确认是分卷压缩包。",
                "parts": parts,
            }
        )
    return candidates


def _select_primary(records: list[dict[str, Any]], base_file: Path | None, kind: str) -> Path | None:
    if base_file is not None:
        return base_file
    if not records:
        return None

    def sort_key(record: dict[str, Any]) -> tuple[int, int]:
        volume = record["volume"]
        number = volume["num"] if volume else 0
        if kind == "rar_part":
            suffix_rank = 0 if record["name"].lower().endswith(".rar") else 1
        else:
            suffix_rank = 0
        return (number, suffix_rank)

    return Path(sorted(records, key=sort_key)[0]["path"])


def _missing_parts(kind: str, numbers: list[int], base_exists: bool) -> tuple[bool, list]:
    if not numbers:
        return not base_exists, ["unknown"]
    if kind in {"rar_old", "zip_old"}:
        expected = set(range(0 if kind == "rar_old" else 1, max(numbers) + 1))
        missing: list = sorted(expected - set(numbers))
        if not base_exists:
            missing.insert(0, base_file_label(kind))
    else:
        expected = set(range(1, max(numbers) + 1))
        missing = sorted(expected - set(numbers))
    return not missing, missing


def base_file_label(kind: str) -> str:
    return "缺少 .rar 主文件" if kind == "rar_old" else "缺少 .zip 主文件"


def _group_hints(primary: Path) -> tuple[list[str], list[str]]:
    hints, sources = hints_from_archive_context(primary)
    try:
        directory_hints = hints_from_text(primary.parent.name)
    except Exception:
        directory_hints = []
    for hint in directory_hints:
        if hint not in hints:
            hints.append(hint)
    return hints, sources


def _collect_text_notes(files: list[Path], root: Path, max_files: int = 30, max_notes: int = 20) -> list[dict[str, Any]]:
    notes: list[dict[str, Any]] = []
    candidates = []
    for path in files:
        suffix = path.suffix.lower()
        if suffix not in TEXT_SUFFIXES:
            continue
        name_lower = path.name.lower()
        if suffix in {".txt", ".md", ".nfo", ".url"} or any(
            word in name_lower for word in ("readme", "说明", "密码", "解压", "教程", "注意")
        ):
            candidates.append(path)
    for path in candidates[:max_files]:
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if size > 512 * 1024:
            continue
        text = decode_text_file(path)
        if not text:
            continue
        for line in text.splitlines():
            line = line.strip()
            if not line or not NOTE_KEY_RE.search(line):
                continue
            snippet = line[:240]
            entry = {
                "file": _relative(path, root),
                "snippet": snippet,
                "password_hints": hints_from_text(snippet),
            }
            if entry not in notes:
                notes.append(entry)
            if len(notes) >= max_notes:
                return notes
    return notes


def _relative(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def suggest_dest_for(path: str | Path) -> str:
    path = Path(path)
    return str(path.parent / suggest_dest_name(path))


def resolve_volume_entry(path: str | Path) -> Path:
    source = Path(path).expanduser()
    volume = match_volume(source.name)
    if volume is None:
        return source
    parent = source.parent
    try:
        siblings = [item for item in parent.iterdir() if item.is_file()]
    except OSError:
        return source

    same_kind: list[tuple[dict, Path]] = []
    base_file: Path | None = None
    base = volume["base"].lower()
    for item in siblings:
        match = match_volume(item.name)
        if match is not None and match["base"].lower() == base and match["kind"] == volume["kind"]:
            same_kind.append((match, item))
        if volume["kind"] == "rar_old" and item.suffix.lower() == ".rar" and item.stem.lower() == base:
            base_file = item
        if volume["kind"] == "zip_old" and item.suffix.lower() == ".zip" and item.stem.lower() == base:
            base_file = item

    if volume["kind"] in {"rar_old", "zip_old"} and base_file is not None:
        return base_file
    if same_kind:
        records = [
            {"path": str(item), "name": item.name, "volume": match}
            for match, item in same_kind
        ]
        primary = _select_primary(records, None, volume["kind"])
        if primary is not None:
            return primary
    return source


def volume_group_info(path: str | Path) -> dict[str, Any] | None:
    source = Path(path).expanduser()
    volume = match_volume(source.name)
    if volume is None:
        return None
    parent = source.parent
    try:
        siblings = [item for item in parent.iterdir() if item.is_file()]
    except OSError:
        return None

    base = volume["base"].lower()
    same_kind: list[tuple[dict, Path]] = []
    base_file: Path | None = None
    for item in siblings:
        match = match_volume(item.name)
        if match is not None and match["base"].lower() == base and match["kind"] == volume["kind"]:
            same_kind.append((match, item))
        if volume["kind"] == "rar_old" and item.suffix.lower() == ".rar" and item.stem.lower() == base:
            base_file = item
        if volume["kind"] == "zip_old" and item.suffix.lower() == ".zip" and item.stem.lower() == base:
            base_file = item

    records = [
        {"path": str(item), "name": item.name, "volume": match}
        for match, item in same_kind
    ]
    numbers = sorted({match["num"] for match, _ in same_kind})
    complete, missing = _missing_parts(volume["kind"], numbers, base_file is not None)
    primary = _select_primary(records, base_file, volume["kind"])
    part_paths: list[str] = []
    if base_file is not None:
        part_paths.append(str(base_file))
    for _, item in same_kind:
        if str(item) not in part_paths:
            part_paths.append(str(item))

    fmt = "unknown"
    if primary is not None:
        info = format_info(primary)
        fmt = info["effective_format"]
    if fmt == "unknown":
        fmt = volume["family"] or "unknown"

    return {
        "kind": volume["kind"],
        "base": volume["base"],
        "primary": str(primary) if primary is not None else None,
        "parts": part_paths,
        "complete": complete,
        "missing_parts": missing,
        "format": fmt,
    }


def analyze_directory(
    root: str | Path,
    recursive: bool = True,
    max_files: int = 2000,
    max_parts: int = 100,
) -> dict[str, Any]:
    root_path = Path(root).expanduser().resolve()
    if not root_path.exists():
        raise FileNotFoundError(f"路径不存在: {root_path}")

    files, truncated = _iter_files(root_path if root_path.is_dir() else root_path, recursive, max_files)
    records: list[dict[str, Any]] = []
    volume_records: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    base_lookup: dict[tuple[str, str, str], Path] = {}
    attached_bases: set[str] = set()
    other_files = 0

    for path in files:
        if not is_archive_name(path.name):
            info = format_info(path)
            if info["effective_format"] not in {"zip", "rar", "7z", "tar", "gz", "bz2", "xz"}:
                other_files += 1
                continue
            record = _record(path)
            records.append(record)
            continue
        record = _record(path)
        volume = record["volume"]
        if volume is None:
            records.append(record)
            continue
        key = (str(path.parent).lower(), volume["kind"], volume["base"].lower())
        volume_records.setdefault(key, []).append(record)
        if volume["kind"] == "rar_old" and path.suffix.lower() == ".rar":
            base_lookup[key] = path

    for path in files:
        if path.suffix.lower() not in {".rar", ".zip"}:
            continue
        for kind in ("rar_old", "zip_old"):
            key = (str(path.parent).lower(), kind, path.stem.lower())
            if key in volume_records:
                base_lookup[key] = path
                attached_bases.add(str(path))

    groups: list[dict[str, Any]] = []

    for key, group_records in volume_records.items():
        volume = group_records[0]["volume"]
        base_file = base_lookup.get(key)
        numbers = sorted({record["volume"]["num"] for record in group_records})
        primary = _select_primary(group_records, base_file, volume["kind"])
        complete, missing = _missing_parts(volume["kind"], numbers, base_file is not None)
        effective = next(
            (
                record["effective_format"]
                for record in group_records
                if record["effective_format"] != "unknown"
            ),
            volume["family"] or "unknown",
        )
        primary_path = primary or Path(group_records[0]["path"])
        primary_record = (
            _record(primary_path)
            if base_file is not None and primary_path == base_file
            else next(
                (record for record in group_records if record["path"] == str(primary_path)),
                group_records[0],
            )
        )
        hints, hint_sources = _group_hints(primary_path)
        all_paths: list[str] = []
        if base_file is not None:
            all_paths.append(str(base_file))
        for record in group_records:
            if record["path"] not in all_paths:
                all_paths.append(record["path"])
        total_size = sum(record["size"] for record in group_records)
        if base_file is not None:
            try:
                total_size += base_file.stat().st_size
            except OSError:
                pass
        groups.append(
            {
                "id": f"{volume['kind']}:{volume['base']}",
                "kind": volume["kind"],
                "format": effective,
                "primary": str(primary_path),
                "dest_suggestion": suggest_dest_for(primary_path),
                "renamed": bool(primary_record["renamed"]),
                "complete": complete,
                "missing_parts": missing,
                "part_count": len(all_paths),
                "parts": all_paths[:max_parts],
                "parts_truncated": len(all_paths) > max_parts,
                "size": total_size,
                "password_hints": hints,
                "hint_sources": hint_sources,
            }
        )

    for record in records:
        path = Path(record["path"])
        if record["volume"] is not None or str(path) in attached_bases:
            continue
        hints, hint_sources = _group_hints(path)
        groups.append(
            {
                "id": f"single:{path.name}",
                "kind": "single",
                "format": record["effective_format"],
                "primary": str(path),
                "dest_suggestion": suggest_dest_for(path),
                "renamed": record["renamed"],
                "complete": True,
                "missing_parts": [],
                "part_count": 1,
                "parts": [str(path)],
                "parts_truncated": False,
                "size": record["size"],
                "password_hints": hints,
                "hint_sources": hint_sources,
            }
        )

    groups.sort(key=lambda group: group["primary"].lower())
    text_notes = _collect_text_notes(files, root_path if root_path.is_dir() else root_path.parent)
    all_hints: list[str] = []
    for group in groups:
        for hint in group["password_hints"]:
            if hint not in all_hints:
                all_hints.append(hint)
    for entry in text_notes:
        for hint in entry.get("password_hints") or []:
            if hint not in all_hints:
                all_hints.append(hint)
    for hint in hints_from_text(root_path.name):
        if hint not in all_hints:
            all_hints.append(hint)

    return {
        "ok": True,
        "root": str(root_path),
        "recursive": recursive,
        "file_count": len(files),
        "truncated": truncated,
        "other_file_count": other_files,
        "groups": groups,
        "possible_part_sets": _part_name_candidates(files),
        "password_hints": all_hints[:40],
        "text_notes": text_notes,
        "summary": {
            "archive_groups": len(groups),
            "renamed_archives": sum(1 for group in groups if group["renamed"]),
            "incomplete_groups": sum(1 for group in groups if not group["complete"]),
            "volume_groups": sum(1 for group in groups if group["kind"] != "single"),
            "password_hint_count": len(all_hints),
        },
    }
