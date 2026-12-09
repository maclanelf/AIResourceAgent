from __future__ import annotations

import re
import subprocess
from pathlib import Path

from aira.sevenzip import hidden_process_options
from aira.sevenzip import resolve_7z

TAR_SUFFIXES = (
    ".tar.gz",
    ".tgz",
    ".tar.bz2",
    ".tbz2",
    ".tbz",
    ".tar.xz",
    ".txz",
    ".tar",
)
ARCHIVE_SUFFIXES = (".zip", ".rar", ".7z", ".gz", ".bz2", ".xz") + TAR_SUFFIXES

VOLUME_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    ("rar_part", "rar", re.compile(r"^(?P<base>.+)\.part(?P<num>\d+)\.rar$", re.IGNORECASE)),
    ("rar_part", "rar", re.compile(r"^(?P<base>.+)\.part(?P<num>\d+)\.exe$", re.IGNORECASE)),
    ("rar_part", "rar", re.compile(r"^(?P<base>.+)\.part(?P<num>\d+)\.[^.]+$", re.IGNORECASE)),
    ("rar_old", "rar", re.compile(r"^(?P<base>.+)\.r(?P<num>\d{2,3})$", re.IGNORECASE)),
    ("split_7z", "7z", re.compile(r"^(?P<base>.+)\.7z\.(?P<num>\d{3,})$", re.IGNORECASE)),
    ("split_zip", "zip", re.compile(r"^(?P<base>.+)\.zip\.(?P<num>\d{3,})$", re.IGNORECASE)),
    ("zip_old", "zip", re.compile(r"^(?P<base>.+)\.z(?P<num>\d{2,3})$", re.IGNORECASE)),
    ("split_generic", "", re.compile(r"^(?P<base>.+)\.(?P<num>\d{3,})$", re.IGNORECASE)),
)

_MAGIC_SIGNATURES = (
    (b"Rar!\x1a\x07\x01\x00", "rar"),
    (b"Rar!\x1a\x07\x00", "rar"),
    (b"7z\xbc\xaf\x27\x1c", "7z"),
    (b"PK\x03\x04", "zip"),
    (b"PK\x05\x06", "zip"),
    (b"PK\x07\x08", "zip"),
    (b"\x1f\x8b", "gz"),
    (b"BZh", "bz2"),
    (b"\xfd7zXZ\x00", "xz"),
)
_FORMAT_PROBE_CACHE: dict[tuple[str, int, int, str], str] = {}


def is_archive_name(name: str) -> bool:
    lower = name.lower()
    if any(lower.endswith(suffix) for suffix in ARCHIVE_SUFFIXES):
        return True
    return match_volume(name) is not None


def detect_format(path: str | Path) -> str:
    lower = Path(path).name.lower()
    if any(lower.endswith(suffix) for suffix in TAR_SUFFIXES):
        return "tar"
    if lower.endswith(".zip"):
        return "zip"
    if lower.endswith(".rar"):
        return "rar"
    if lower.endswith(".7z"):
        return "7z"
    if lower.endswith(".gz"):
        return "gz"
    if lower.endswith(".bz2"):
        return "bz2"
    if lower.endswith(".xz"):
        return "xz"
    return "unknown"


def archive_stem(path: str | Path) -> str:
    name = Path(path).name
    volume = match_volume(name)
    if volume is not None:
        name = volume["base"]
    lower = name.lower()
    for suffix in TAR_SUFFIXES:
        if lower.endswith(suffix):
            return name[: -len(suffix)]
    stem = Path(name).stem
    return stem or "extracted"


def suggest_dest_name(path: str | Path) -> str:
    return archive_stem(path) or "extracted"


def match_volume(name: str) -> dict | None:
    for kind, family, pattern in VOLUME_PATTERNS:
        match = pattern.match(name)
        if match is None:
            continue
        return {
            "kind": kind,
            "family": family,
            "base": match.group("base"),
            "num": int(match.group("num")),
            "ext": Path(name).suffix.lower(),
        }
    return None


def is_volume_name(name: str) -> bool:
    return match_volume(name) is not None


def volume_format(name: str) -> str:
    volume = match_volume(name)
    if volume is None:
        return "unknown"
    return volume["family"] or "unknown"


def sniff_format(path: str | Path, peek: int = 4096) -> str:
    try:
        with open(path, "rb") as handle:
            head = handle.read(peek)
    except OSError:
        return "unknown"
    if not head:
        return "unknown"
    for signature, fmt in _MAGIC_SIGNATURES:
        if head.startswith(signature):
            return fmt
    if len(head) >= 265 and head[257:262] == b"ustar":
        return "tar"
    if head.startswith(b"MZ"):
        return "pe"
    return "unknown"


def format_info(path: str | Path) -> dict:
    path = Path(path)
    extension_format = detect_format(path)
    sniffed_format = sniff_format(path)
    volume = match_volume(path.name)
    renamed = False

    if extension_format == "tar" and sniffed_format in {"gz", "bz2", "xz"}:
        effective = "tar"
    elif sniffed_format in {"zip", "rar", "7z", "tar", "gz", "bz2", "xz"}:
        effective = sniffed_format
        if extension_format != sniffed_format:
            renamed = extension_format != "unknown" or volume is None
    elif extension_format != "unknown":
        effective = extension_format
    elif volume is not None and volume["family"]:
        effective = volume["family"]
        renamed = True
    else:
        effective = "unknown"

    if volume is not None and extension_format == "unknown":
        renamed = False

    return {
        "extension_format": extension_format,
        "sniffed_format": sniffed_format,
        "effective_format": effective,
        "renamed": renamed,
        "volume": volume,
    }


def probe_archive_format(path: str | Path, seven_zip_path: str = "", timeout: int = 8) -> str:
    """Ask 7-Zip to identify a file whose name and header are inconclusive."""
    try:
        seven = resolve_7z(seven_zip_path)
        if not seven:
            return "unknown"
        source = Path(path).resolve()
        stat = source.stat()
        key = (str(source).casefold(), stat.st_size, stat.st_mtime_ns, seven.casefold())
        if key in _FORMAT_PROBE_CACHE:
            return _FORMAT_PROBE_CACHE[key]
        proc = subprocess.run(
            [seven, "l", "-slt", str(source)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout,
            check=False,
            **hidden_process_options(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    output = proc.stdout.decode("utf-8", "replace")
    match = re.search(r"^Type = (.+)$", output, re.MULTILINE)
    if not match or proc.returncode not in (0, 1):
        return "unknown"
    detected = match.group(1).strip().lower()
    if len(_FORMAT_PROBE_CACHE) >= 4096:
        _FORMAT_PROBE_CACHE.clear()
    _FORMAT_PROBE_CACHE[key] = detected
    return detected


def effective_format(path: str | Path) -> str:
    return format_info(path)["effective_format"]
