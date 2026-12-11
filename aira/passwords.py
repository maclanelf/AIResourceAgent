from __future__ import annotations

import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Iterable

from aira.config import Settings

TEXT_SUFFIXES = {
    ".txt",
    ".md",
    ".nfo",
    ".url",
    ".html",
    ".htm",
    ".json",
    ".log",
    ".ini",
    ".csv",
    ".tsv",
    ".xml",
    ".yaml",
    ".yml",
    ".docx",
}

PASSWORD_KEY_RE = re.compile(
    r"(pass(word)?|passwd|pwd|密码|密碼|解压码|解壓碼|提取码|提取碼|访问码|訪問碼|口令)",
    re.IGNORECASE,
)
PASSWORD_LABEL_RE = re.compile(
    r"(?:解压|解壓|压缩|壓縮|访问|訪問|提取|文件)?"
    r"(?:密码|密碼|口令|password|passwd|pwd)"
    r"(?:\s|[:：=]|是|为|為|-|>)*"
    r"[\[\【\(（\"'“”「」]?\s*"
    r"([^\s\[\【\(（\"'“”「」【】\]\)，,。;；|、]{2,80})",
    re.IGNORECASE,
)
STOP_HINTS = {
    "如下",
    "见附件",
    "见附件。",
    "见说明",
    "见说明文件",
    "见压缩包注释",
    "见群公告",
    "见下载页",
    "无",
    "没有",
    "未知",
    "错误",
    "不对",
    "不正确",
    "请输入",
    "请查看",
    "请下载",
    "请咨询",
}

_BOOK_CACHE: dict[tuple[str, int, int, int], list[str]] = {}


def _decode_bytes(data: bytes) -> str:
    for encoding in ("utf-8-sig", "gb18030", "gbk", "utf-16", "latin-1"):
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", "replace")


def decode_text_file(path: str | Path, max_bytes: int = 262144) -> str:
    path = Path(path)
    if path.suffix.lower() == ".docx":
        try:
            with zipfile.ZipFile(path) as document:
                info = document.getinfo("word/document.xml")
                if info.file_size > max_bytes * 4:
                    return ""
                content = document.read("word/document.xml")
            root = ET.fromstring(content)
            text = "\n".join(
                "".join(node.text or "" for node in paragraph.iter()
                        if node.tag.endswith("}t"))
                for paragraph in root.iter()
                if paragraph.tag.endswith("}p")
            )
            return text[:max_bytes]
        except (OSError, KeyError, zipfile.BadZipFile, ET.ParseError):
            return ""
    try:
        with open(path, "rb") as handle:
            data = handle.read(max_bytes)
    except OSError:
        return ""
    return _decode_bytes(data)


def _clean_hint(value: str) -> str:
    value = value.strip().strip("\"'“”「」【】[]()（）<>《》")
    value = value.strip(" \t\r\n:：=，,。;；")
    if not value or len(value) < 2 or len(value) > 120:
        return ""
    if value in STOP_HINTS:
        return ""
    lowered = value.lower()
    if lowered in {item.lower() for item in STOP_HINTS}:
        return ""
    return value


def hints_from_text(text: str) -> list[str]:
    if not text:
        return []
    hints: list[str] = []
    for match in PASSWORD_LABEL_RE.finditer(text):
        hint = _clean_hint(match.group(1))
        if hint and hint not in hints:
            hints.append(hint)
    return hints


def read_password_book(path: str | Path) -> list[str]:
    book = Path(path).expanduser()
    if not book.is_file():
        return []
    try:
        stat = book.stat()
        cache_key = (str(book), stat.st_mtime_ns, stat.st_size, 0)
        if cache_key in _BOOK_CACHE:
            return list(_BOOK_CACHE[cache_key])
    except OSError:
        cache_key = None

    try:
        text = _decode_bytes(book.read_bytes())
    except OSError:
        return []
    passwords: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip().lstrip("\ufeff")
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        variants = [line]
        for separator in ("----", "\t", "|"):
            if separator in line:
                variants.append(line.rsplit(separator, 1)[-1].strip())
        variants.extend(hints_from_text(line))
        for variant in variants:
            variant = variant.strip().strip("\"'")
            if not variant or len(variant) > 128:
                continue
            if variant not in passwords:
                passwords.append(variant)
    if cache_key is not None:
        _BOOK_CACHE[cache_key] = list(passwords)
    return passwords


def password_book_info(settings: Settings) -> dict[str, Any]:
    book = Path(settings.password_book_path).expanduser()
    if not book.is_file():
        return {
            "path": str(book),
            "exists": False,
            "candidate_count": 0,
        }
    passwords = read_password_book(book)
    return {
        "path": str(book),
        "exists": True,
        "candidate_count": len(passwords),
    }


def hints_from_mapping(data: Any) -> list[str]:
    hints: list[str] = []

    def add(value: str) -> None:
        hint = _clean_hint(value)
        if hint and hint not in hints:
            hints.append(hint)

    def walk(item: Any, password_context: bool = False) -> None:
        if isinstance(item, dict):
            for key, value in item.items():
                key_text = str(key)
                walk(value, password_context or bool(PASSWORD_KEY_RE.search(key_text)))
        elif isinstance(item, (list, tuple, set)):
            for value in item:
                walk(value, password_context)
        elif isinstance(item, (str, int, float)) and not isinstance(item, bool):
            text = str(item).strip()
            if not text:
                return
            if password_context:
                for line in text.splitlines() or [text]:
                    add(line)
            for hint in hints_from_text(text):
                add(hint)

    walk(data)
    return hints[:20]


def hints_from_archive_context(
    archive: str | Path, max_files: int = 8, recursive: bool = False
) -> tuple[list[str], list[str]]:
    archive_path = Path(archive).expanduser()
    hints: list[str] = []
    sources: list[str] = []

    def add(values: Iterable[str], source: str) -> None:
        added = False
        for value in values:
            if value and value not in hints:
                hints.append(value)
                added = True
        if added:
            sources.append(source)

    add(hints_from_text(archive_path.name), archive_path.name)
    parent = archive_path.parent
    if not parent.is_dir():
        return hints, sources

    add(hints_from_text(parent.name), parent.name)

    text_files: list[Path] = []
    try:
        if recursive:
            text_files_all = (
                item for item in parent.rglob("*")
                if item.is_file() and not any(part.startswith(".aira") for part in item.relative_to(parent).parts[:-1])
            )
        else:
            text_files_all = iter(parent.iterdir())
        siblings = list(text_files_all)
    except OSError:
        return hints, sources

    for item in siblings:
        if not item.is_file() or item.resolve() == archive_path.resolve():
            continue
        suffix = item.suffix.lower()
        if suffix not in TEXT_SUFFIXES:
            continue
        try:
            size = item.stat().st_size
        except OSError:
            continue
        if size > 512 * 1024:
            continue
        name_hint = bool(PASSWORD_KEY_RE.search(item.name)) or any(
            word in item.name.lower()
            for word in ("readme", "说明", "解压", "密码", "教程", "注意", "url")
        )
        if name_hint:
            text_files.insert(0, item)
        else:
            text_files.append(item)

    for item in text_files[:max_files]:
        text = decode_text_file(item)
        if not text:
            continue
        add(hints_from_text(text), item.relative_to(parent).as_posix())

    return hints[:20], sources


def build_password_candidates(
    settings: Settings,
    explicit_password: str | Iterable[str] | None = None,
    archive_path: str | Path | None = None,
    extra_passwords: Iterable[str] | None = None,
    include_book: bool = True,
    include_hints: bool = True,
    recursive_hints: bool = False,
) -> tuple[list[str], dict[str, int]]:
    candidates: list[str] = []
    sources = {"explicit": 0, "extra": 0, "hints": 0, "book": 0}

    def add(value: str, source: str) -> None:
        value = (value or "").strip()
        if not value or len(value) > 256:
            return
        if value in candidates:
            return
        candidates.append(value)
        sources[source] += 1

    if isinstance(explicit_password, str):
        add(explicit_password, "explicit")
    elif explicit_password:
        for item in explicit_password:
            add(item, "explicit")

    for item in extra_passwords or []:
        add(item, "extra")

    if include_hints and archive_path is not None:
        context_hints, _ = hints_from_archive_context(archive_path, recursive=recursive_hints)
        for item in context_hints:
            add(item, "hints")

    if include_book:
        for item in read_password_book(
            settings.password_book_path
        ):
            add(item, "book")

    return candidates, sources
