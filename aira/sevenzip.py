from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import requests

from aira.config import Settings

DOWNLOAD_PAGE = "https://www.7-zip.org/download.html"
SEVEN_ZR_URL = "https://www.7-zip.org/a/7zr.exe"
EXTRA_URL_RE = re.compile(r'href="([^"]*?7z(\d+)-extra\.7z)"', re.IGNORECASE)
FALLBACK_EXTRA_URLS = [
    "https://www.7-zip.org/a/7z2301-extra.7z",
    "https://www.7-zip.org/a/7z1900-extra.7z",
]
VERSION_RE = re.compile(r"(\d+\.\d+)")
USER_AGENT = "AIResourceAgent/0.1"

_VERSION_CACHE: dict[tuple[str, int, int], str] = {}


def hidden_process_options() -> dict[str, Any]:
    if os.name != "nt":
        return {}
    startup_info = subprocess.STARTUPINFO()
    startup_info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup_info.wShowWindow = subprocess.SW_HIDE
    return {"startupinfo": startup_info, "creationflags": subprocess.CREATE_NO_WINDOW}


class SevenZipError(RuntimeError):
    pass


def default_install_dir() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "AIResourceAgent" / "7zip"
    return Path.home() / ".aira" / "7zip"


def _exe_names() -> tuple[str, ...]:
    return ("7z.exe", "7za.exe", "7z", "7za")


def _scan_dir(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    found: list[Path] = []
    for name in _exe_names():
        candidate = directory / name
        if candidate.is_file():
            found.append(candidate)
    for sub in ("x64", "x32"):
        nested = directory / sub
        if nested.is_dir():
            for name in ("7z.exe", "7za.exe"):
                candidate = nested / name
                if candidate.is_file():
                    found.append(candidate)
    return found


def resolve_7z(explicit: str = "", configured_dir: str = "") -> str | None:
    candidates: list[Path] = []
    if explicit.strip():
        explicit_path = Path(explicit.strip().strip('"')).expanduser()
        if explicit_path.is_dir():
            candidates.extend(_scan_dir(explicit_path))
        elif explicit_path.is_file():
            candidates.append(explicit_path)

    for name in ("7z", "7za"):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))

    for env_name in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
        base = os.environ.get(env_name)
        if base:
            candidates.extend(_scan_dir(Path(base) / "7-Zip"))
    candidates.extend(_scan_dir(Path(r"C:\Program Files\7-Zip")))
    candidates.extend(_scan_dir(Path(r"C:\Program Files (x86)\7-Zip")))

    install_dirs: list[Path] = []
    if configured_dir.strip():
        install_dirs.append(Path(configured_dir.strip().strip('"')).expanduser())
    install_dirs.append(default_install_dir())
    for directory in install_dirs:
        candidates.extend(_scan_dir(directory))

    seen: set[str] = set()
    for candidate in candidates:
        try:
            normalized = os.path.normcase(os.path.abspath(candidate))
        except OSError:
            continue
        if normalized in seen:
            continue
        seen.add(normalized)
        if candidate.is_file():
            return str(candidate)

    return None


def probe_version(path: str) -> str:
    try:
        stat = os.stat(path)
    except OSError:
        stat = None
    cache_key = (path, getattr(stat, "st_mtime_ns", 0), getattr(stat, "st_size", 0))
    if cache_key in _VERSION_CACHE:
        return _VERSION_CACHE[cache_key]
    try:
        proc = subprocess.run(
            [path],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=20,
            check=False,
            **hidden_process_options(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    output = _decode(proc.stdout)
    match = VERSION_RE.search(output)
    version = match.group(1) if match else (output.splitlines()[0].strip()[:80] if output else "")
    _VERSION_CACHE[cache_key] = version
    return version


def _decode(data: bytes) -> str:
    for encoding in ("utf-8", "mbcs", "gbk", "cp936"):
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", "replace")


def status(settings: Settings) -> dict[str, Any]:
    path = resolve_7z(settings.seven_zip_path)
    if not path:
        return {
            "available": False,
            "path": None,
            "version": "",
            "install_dir": str(default_install_dir()),
        }
    return {"available": True, "path": path, "version": probe_version(path)}


def ensure_7z(settings: Settings, install_if_missing: bool = True) -> dict[str, Any]:
    path = resolve_7z(settings.seven_zip_path)
    if path:
        return {
            "ok": True,
            "available": True,
            "installed_now": False,
            "path": path,
            "version": probe_version(path),
        }

    if not install_if_missing:
        return {
            "ok": False,
            "available": False,
            "installed_now": False,
            "error": "未检测到 7-Zip。请安装 7-Zip，或调用 ensure_7z 自动下载安装。",
        }

    if os.name != "nt":
        return {
            "ok": False,
            "available": False,
            "installed_now": False,
            "error": "自动安装目前仅支持 Windows。请先手动安装 7-Zip 或 p7zip。",
        }

    target = default_install_dir()
    try:
        installed = install_7z(target)
    except Exception as exc:
        return {
            "ok": False,
            "available": False,
            "installed_now": False,
            "error": f"7-Zip 自动安装失败: {type(exc).__name__}: {exc}",
            "install_dir": str(target),
        }

    if not settings.seven_zip_path.strip():
        settings.seven_zip_path = installed
    return {
        "ok": True,
        "available": True,
        "installed_now": True,
        "path": installed,
        "version": probe_version(installed),
        "install_dir": str(target),
        "source": "https://www.7-zip.org/",
    }


def install_7z(target: Path, download_url: str = "") -> str:
    target.mkdir(parents=True, exist_ok=True)
    urls = [download_url.strip()] if download_url.strip() else discover_extra_urls()
    errors: list[str] = []

    for url in urls:
        try:
            with tempfile.TemporaryDirectory(
                prefix="aira-7z-download-", ignore_cleanup_errors=True
            ) as tmp:
                extra_file = Path(tmp) / "7z-extra.7z"
                _download(url, extra_file)
                return _install_from_extra(extra_file, target)
        except Exception as exc:
            errors.append(f"{url}: {type(exc).__name__}: {exc}")

    detail = "；".join(errors[-3:]) if errors else "没有可用的下载地址"
    raise SevenZipError(f"下载或安装 7-Zip 失败：{detail}")


def _install_from_extra(extra_file: Path, target: Path) -> str:
    target.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix="aira-7z-extract-", ignore_cleanup_errors=True
    ) as tmp:
        extract_root = Path(tmp)
        extracted = _extract_extra_with_7zr(extra_file, extract_root, target)
        if not extracted:
            try:
                import py7zr

                with py7zr.SevenZipFile(str(extra_file), mode="r") as archive:
                    archive.extractall(path=extract_root)
            except Exception as exc:
                raise SevenZipError(f"解压 7-Zip 安装包失败: {exc}") from exc

        machine = platform.machine().lower()
        preferred = extract_root / "x64" / "7za.exe" if machine in {"amd64", "x86_64"} else None
        candidates = [
            preferred,
            extract_root / "7za.exe",
            extract_root / "x64" / "7za.exe",
            extract_root / "7z.exe",
        ]
        source = next((item for item in candidates if item is not None and item.is_file()), None)
        if source is None:
            raise SevenZipError("7-Zip 安装包中未找到 7za.exe")

        destination = target / "7za.exe"
        shutil.copy2(source, destination)
        if not destination.is_file():
            raise SevenZipError("复制 7za.exe 失败")
        return str(destination)


def _extract_extra_with_7zr(extra_file: Path, extract_root: Path, target: Path) -> bool:
    seven_zr = target / "7zr.exe"
    if not seven_zr.is_file() or seven_zr.stat().st_size < 100 * 1024:
        try:
            _download(SEVEN_ZR_URL, seven_zr)
        except Exception:
            return False
    try:
        proc = subprocess.run(
            [str(seven_zr), "x", str(extra_file), f"-o{extract_root}", "-y", "-bso0", "-bse1"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=600,
            check=False,
            **hidden_process_options(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode in (0, 1)


def discover_extra_urls() -> list[str]:
    urls: list[str] = []
    try:
        response = requests.get(
            DOWNLOAD_PAGE,
            headers={"User-Agent": USER_AGENT},
            timeout=(15, 45),
        )
        response.raise_for_status()
        matches: list[tuple[int, int, str]] = []
        for match in EXTRA_URL_RE.finditer(response.text):
            href = match.group(1)
            version = int(match.group(2))
            if href.lower().startswith("http"):
                url = href
            elif href.startswith("a/"):
                url = "https://www.7-zip.org/" + href
            else:
                url = "https://www.7-zip.org/" + href.lstrip("/")
            official = 1 if "www.7-zip.org" in url.lower() else 0
            matches.append((0 if official else 1, -version, url))
        matches.sort()
        urls.extend(item[2] for item in matches)
    except requests.RequestException:
        pass

    urls.extend(FALLBACK_EXTRA_URLS)
    return list(dict.fromkeys(urls))


def discover_extra_url() -> str:
    urls = discover_extra_urls()
    if not urls:
        raise SevenZipError("未能获取 7-Zip Extra 安装包地址")
    return urls[0]


def _download(url: str, destination: Path) -> None:
    if not url.lower().startswith(("http://", "https://")):
        raise SevenZipError(f"不支持的下载地址: {url}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        with requests.get(
            url,
            headers={"User-Agent": USER_AGENT},
            stream=True,
            timeout=(15, 180),
        ) as response:
            response.raise_for_status()
            with open(destination, "wb") as handle:
                for chunk in response.iter_content(chunk_size=256 * 1024):
                    if chunk:
                        handle.write(chunk)
    except requests.RequestException as exc:
        raise SevenZipError(f"下载 7-Zip 安装包失败: {exc}") from exc
    if not destination.is_file() or destination.stat().st_size == 0:
        raise SevenZipError("下载的 7-Zip 安装包为空")
