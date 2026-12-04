from __future__ import annotations

import re
from typing import Iterable

DEFAULT_WATCH_EXCLUDE_KEYWORDS = (
    "crdownload",
    "downloading",
    ".download",
    ".part",
    ".partial",
    ".filepart",
    ".opdownload",
    ".aria2",
    ".!qb",
    ".!ut",
    ".bc!",
    ".tmp",
    ".temp",
    ".dltemp",
    ".dl_tmp",
    ".xltd",
    ".td",
    ".baidupcsdownloading",
    ".baiduyun.downloading",
    ".baiduyun.p.downloading",
    ".115downloading",
    ".115download",
    ".115tmp",
    ".quarkdownloading",
    ".quarkdownload",
    ".qkdownload",
    ".fdmdownload",
    ".idmdownload",
)

_SPLIT_RE = re.compile(r"[,，;；\r\n]+")
_WATCH_DIR_SPLIT_RE = re.compile(r"[;\r\n]+")


def parse_watch_dirs(value: str | Iterable[str] | None) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        items = _WATCH_DIR_SPLIT_RE.split(value)
    else:
        items = []
        for item in value:
            items.extend(_WATCH_DIR_SPLIT_RE.split(str(item)))
    directories: list[str] = []
    seen: set[str] = set()
    for item in items:
        directory = item.strip().strip("\"'")
        if not directory:
            continue
        key = directory.lower()
        if key in seen:
            continue
        seen.add(key)
        directories.append(directory)
    return directories


def parse_exclude_keywords(value: str | Iterable[str] | None) -> list[str]:
    if value is None:
        return list(DEFAULT_WATCH_EXCLUDE_KEYWORDS)
    if isinstance(value, str):
        items = _SPLIT_RE.split(value)
    else:
        items = []
        for item in value:
            items.extend(_SPLIT_RE.split(str(item)))
    keywords: list[str] = []
    for item in items:
        keyword = item.strip().strip("\"'").lower()
        if keyword and keyword not in keywords:
            keywords.append(keyword)
    return keywords


def is_excluded_name(name: str, keywords: Iterable[str]) -> bool:
    lower = name.lower()
    for raw_keyword in keywords:
        keyword = str(raw_keyword).strip().lower()
        if not keyword:
            continue
        if keyword.startswith("."):
            if lower.endswith(keyword):
                return True
            if len(keyword) >= 8 and keyword in lower:
                return True
        elif keyword in lower:
            return True
    return False
