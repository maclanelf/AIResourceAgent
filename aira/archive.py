from __future__ import annotations

import bz2
import gzip
import lzma
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import threading
import zipfile
from pathlib import Path
from typing import Any, Callable, Iterable

from aira.formats import (
    format_info,
    is_archive_name,
    is_volume_name,
    suggest_dest_name,
    volume_format,
)
from aira.naming import resolve_volume_entry
from aira.sevenzip import hidden_process_options, resolve_7z


class ArchiveError(RuntimeError):
    pass


class UnsupportedArchiveError(ArchiveError):
    pass


class ArchivePasswordError(ArchiveError):
    pass


def find_7z(explicit: str = "") -> str | None:
    return resolve_7z(explicit)


def find_archives(root: str | Path, recursive: bool = True) -> list[dict[str, Any]]:
    root_path = Path(root).expanduser().resolve()
    if not root_path.exists():
        raise FileNotFoundError(f"路径不存在: {root_path}")

    iterator: Iterable[Path]
    if root_path.is_file():
        iterator = [root_path]
    elif recursive:
        iterator = root_path.rglob("*")
    else:
        iterator = root_path.glob("*")

    results = []
    for path in iterator:
        if not path.is_file():
            continue
        info = format_info(path)
        fmt = info["effective_format"]
        if fmt == "unknown" and is_volume_name(path.name):
            fmt = volume_format(path.name)
        if fmt == "unknown":
            continue
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        results.append(
            {
                "path": str(path),
                "name": path.name,
                "format": fmt,
                "renamed": bool(info["renamed"]) or (not is_archive_name(path.name)),
                "size": size,
            }
        )
    results.sort(key=lambda item: item["path"].lower())
    return results


def _decode_output(data: bytes) -> str:
    for encoding in ("utf-8", "mbcs", "gbk", "cp936"):
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", "replace")


def _safe_join(root: Path, name: str) -> Path:
    normalized = name.replace("\\", "/").lstrip("/")
    parts = [part for part in normalized.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise ValueError("包含路径穿越片段")
    root_resolved = root.resolve()
    target = (root_resolved.joinpath(*parts)).resolve()
    if target != root_resolved and root_resolved not in target.parents:
        raise ValueError("目标路径超出解压目录")
    return target


def _zip_name(info: zipfile.ZipInfo) -> str:
    if info.flag_bits & 0x800:
        return info.filename
    try:
        raw = info.filename.encode("cp437")
    except UnicodeEncodeError:
        return info.filename
    for encoding in ("gbk", "utf-8", "big5"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return info.filename


def _password_variants(passwords: Iterable[str]) -> list[bytes]:
    variants: list[bytes] = []
    for password in passwords:
        for encoding in ("utf-8", "gbk"):
            try:
                raw = password.encode(encoding)
            except UnicodeEncodeError:
                continue
            if raw not in variants:
                variants.append(raw)
    return variants


def _merge_tree(source: Path, dest: Path) -> None:
    for item in source.iterdir():
        target = dest / item.name
        if item.is_dir():
            shutil.copytree(item, target, dirs_exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)


def _seven_zip_extract(
    seven: str,
    archive: Path,
    dest: Path,
    passwords: list[str],
    progress: Callable[[str], None] | None = None,
) -> tuple[int, list[str], bool]:
    candidates: list[str | None] = [None] + passwords
    errors: list[str] = []
    dest.parent.mkdir(parents=True, exist_ok=True)

    for index, password in enumerate(candidates):
        tmp_root = Path(tempfile.mkdtemp(prefix=".aira-7z-", dir=str(dest.parent)))
        output_parts: list[bytes] = []
        last_percent = -1
        try:
            command = [
                seven,
                "x",
                str(archive),
                f"-o{tmp_root}",
                "-y",
                "-bso0",
                "-bse1",
                "-bsp1",
                "-bb1",
            ]
            if password:
                command.append(f"-p{password}")
            proc = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                **hidden_process_options(),
            )

            def reader() -> None:
                nonlocal last_percent
                buffer = b""

                def emit(line: str) -> None:
                    nonlocal last_percent
                    line = line.strip()
                    if not line or progress is None:
                        return
                    match = re.search(r"(\d{1,3})%", line)
                    if match:
                        percent = int(match.group(1))
                        if percent == last_percent:
                            return
                        last_percent = percent
                        message = f"7z 进度 {percent}%: {line}"
                    elif "Scan" in line:
                        message = "7z 正在扫描压缩包..."
                    else:
                        return
                    try:
                        progress(message)
                    except Exception:
                        pass

                while True:
                    data = proc.stdout.read(1024) if proc.stdout is not None else b""
                    if not data:
                        break
                    output_parts.append(data)
                    if progress is None:
                        continue
                    buffer += data
                    while True:
                        positions = [
                            position
                            for position in (buffer.find(b"\r"), buffer.find(b"\n"))
                            if position >= 0
                        ]
                        if not positions:
                            break
                        cut = min(positions)
                        segment = buffer[:cut]
                        buffer = buffer[cut + 1 :]
                        emit(_decode_output(segment))
                emit(_decode_output(buffer))

            reader_thread = threading.Thread(target=reader, daemon=True)
            reader_thread.start()
            try:
                returncode = proc.wait(timeout=3600)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                errors.append(f"7z 解压超时: {archive.name}")
                continue
            finally:
                reader_thread.join(timeout=5)
            output = _decode_output(b"".join(output_parts)).strip()
            if returncode in (0, 1):
                _merge_tree(tmp_root, dest)
                warnings = [output[-1000:]] if returncode == 1 and output else []
                attempts = max(index, 0)
                return attempts, warnings, True
            errors.append(output[-2000:] if output else f"7z 退出码 {returncode}")
        finally:
            shutil.rmtree(tmp_root, ignore_errors=True)

    last_error = errors[-1] if errors else ""
    lowered = last_error.lower()
    password_hint = any(token in lowered for token in ("password", "encrypted", "密码", "口令"))
    if passwords:
        raise ArchivePasswordError(
            f"已尝试 {len(passwords)} 个密码仍无法解压 {archive.name}。最后错误: {last_error}"
        )
    if password_hint:
        raise ArchivePasswordError(
            f"{archive.name} 似乎已加密。请在密码本（PASSWORD_BOOK_PATH）中配置密码，"
            f"或在任务中告知密码。最后错误: {last_error}"
        )
    raise ArchiveError(f"7z 解压失败: {archive.name}。{last_error}")


def _zip_module():
    try:
        import pyzipper

        return pyzipper.AESZipFile
    except ImportError:
        return zipfile.ZipFile


def _extract_zip(
    archive: Path,
    dest: Path,
    passwords: list[str],
    errors: list[str],
    progress: Callable[[str], None] | None = None,
) -> int:
    opener = _zip_module()
    with opener(str(archive)) as zf:
        infos = zf.infolist()
        encrypted = any(info.flag_bits & 0x1 for info in infos)
        if encrypted:
            variants = _password_variants(passwords)
            if not variants:
                raise ArchivePasswordError(
                    f"{archive.name} 已加密。请在密码本（PASSWORD_BOOK_PATH）中配置密码，或在任务中告知密码。"
                )
            test_info = next((info for info in infos if not info.is_dir()), None)
            validated = False
            for password in variants:
                try:
                    if test_info is not None:
                        with zf.open(test_info, pwd=password) as handle:
                            handle.read(32)
                    zf.setpassword(password)
                    validated = True
                    break
                except Exception:
                    continue
            if not validated:
                raise ArchivePasswordError(f"{archive.name} 的密码不正确，已尝试 {len(variants)} 种编码。")

        extracted = 0
        total = len(infos)
        for index, info in enumerate(infos, 1):
            name = _zip_name(info)
            try:
                target = _safe_join(dest, name)
                if info.is_dir() or name.endswith("/"):
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as source, open(target, "wb") as output:
                    shutil.copyfileobj(source, output)
                extracted += 1
            except ValueError as exc:
                errors.append(f"跳过不安全路径 {name}: {exc}")
            except Exception as exc:
                errors.append(f"{name}: {exc}")
            if progress is not None and (index == total or index % 50 == 0):
                try:
                    progress(f"解压 {archive.name}: {index}/{total} 个条目")
                except Exception:
                    pass
        return extracted


def _extract_7z(archive: Path, dest: Path, passwords: list[str], errors: list[str]) -> int:
    import py7zr

    candidates: list[str | None] = [None] + passwords
    last_error: Exception | None = None
    for password in candidates:
        tmp_root = Path(tempfile.mkdtemp(prefix=".aira-py7z-", dir=str(dest.parent)))
        try:
            with py7zr.SevenZipFile(str(archive), mode="r", password=password) as zf:
                zf.extractall(path=tmp_root)
            _merge_tree(tmp_root, dest)
            return 1
        except Exception as exc:
            last_error = exc
        finally:
            shutil.rmtree(tmp_root, ignore_errors=True)
    if last_error is not None:
        message = str(last_error)
        if "password" in message.lower() or "crypto" in message.lower():
            raise ArchivePasswordError(
                f"无法解密 {archive.name}，已尝试 {len(passwords)} 个密码。最后错误: {message}"
            ) from last_error
        raise ArchiveError(f"7z 解压失败: {archive.name}: {message}") from last_error
    return 0


def _extract_rar(
    archive: Path,
    dest: Path,
    passwords: list[str],
    errors: list[str],
    progress: Callable[[str], None] | None = None,
) -> int:
    try:
        import rarfile
    except ImportError as exc:
        raise ArchiveError("缺少 rarfile 依赖，无法解压 RAR。") from exc

    try:
        rf = rarfile.RarFile(str(archive))
    except rarfile.RarCannotExec as exc:
        raise ArchiveError(
            "解压 RAR 需要安装 7-Zip 或 UnRAR，并确保可在 PATH 中访问。"
        ) from exc

    with rf:
        if rf.needs_password():
            if not passwords:
                raise ArchivePasswordError(
                    f"{archive.name} 已加密。请在密码本（PASSWORD_BOOK_PATH）中配置密码，或在任务中告知密码。"
                )
            infos = [info for info in rf.infolist() if not info.isdir()]
            validated = False
            last_error: Exception | None = None
            for password in passwords:
                try:
                    rf.setpassword(password)
                    if infos:
                        with rf.open(infos[0]) as handle:
                            handle.read(32)
                    validated = True
                    break
                except Exception as exc:
                    last_error = exc
            if not validated:
                raise ArchivePasswordError(
                    f"{archive.name} 的密码不正确，已尝试 {len(passwords)} 个密码。"
                ) from last_error

        extracted = 0
        infos = rf.infolist()
        total = len(infos)
        for index, info in enumerate(infos, 1):
            try:
                target = _safe_join(dest, info.filename)
                if info.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with rf.open(info) as source, open(target, "wb") as output:
                    shutil.copyfileobj(source, output)
                extracted += 1
            except ValueError as exc:
                errors.append(f"跳过不安全路径 {info.filename}: {exc}")
            except Exception as exc:
                errors.append(f"{info.filename}: {exc}")
            if progress is not None and (index == total or index % 50 == 0):
                try:
                    progress(f"解压 {archive.name}: {index}/{total} 个条目")
                except Exception:
                    pass
        return extracted


def _extract_tar(
    archive: Path,
    dest: Path,
    errors: list[str],
    progress: Callable[[str], None] | None = None,
) -> int:
    extracted = 0
    processed = 0
    with tarfile.open(str(archive), mode="r:*") as tf:
        for member in tf:
            processed += 1
            try:
                target = _safe_join(dest, member.name)
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                if not member.isfile():
                    errors.append(f"跳过链接或特殊文件: {member.name}")
                    continue
                source = tf.extractfile(member)
                if source is None:
                    errors.append(f"无法读取: {member.name}")
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with source, open(target, "wb") as output:
                    shutil.copyfileobj(source, output)
                try:
                    os.utime(target, (member.mtime, member.mtime))
                except OSError:
                    pass
                extracted += 1
            except ValueError as exc:
                errors.append(f"跳过不安全路径 {member.name}: {exc}")
            except (OSError, tarfile.TarError) as exc:
                errors.append(f"{member.name}: {exc}")
            if progress is not None and processed % 50 == 0:
                try:
                    progress(f"解压 {archive.name}: 已处理 {processed} 个条目")
                except Exception:
                    pass
    return extracted


def _extract_single(archive: Path, dest: Path, fmt: str) -> int:
    name = archive.name
    suffix = f".{fmt}"
    output_name = name[: -len(suffix)] if name.lower().endswith(suffix) else f"{name}.out"
    target = _safe_join(dest, output_name)
    target.parent.mkdir(parents=True, exist_ok=True)

    opener = {"gz": gzip.open, "bz2": bz2.open, "xz": lzma.open}[fmt]
    with opener(str(archive), "rb") as source, open(target, "wb") as output:
        shutil.copyfileobj(source, output)
    return 1


def _collect_files(root: Path) -> list[dict[str, Any]]:
    files: list[dict[str, Any]] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        files.append({"path": path.relative_to(root).as_posix(), "size": size})
    files.sort(key=lambda item: item["path"])
    return files


def extract_archive(
    archive: str | Path,
    dest: str | Path | None = None,
    passwords: list[str] | None = None,
    recurse: bool = True,
    max_depth: int | None = None,
    seven_zip_path: str = "",
    max_files: int = 500,
    password_provider: Callable[[Path], Iterable[str]] | None = None,
    progress: Callable[[str], None] | None = None,
    resolve_volume: bool = True,
) -> dict[str, Any]:
    requested = Path(archive).expanduser().resolve()
    if not requested.is_file():
        raise FileNotFoundError(f"压缩包不存在: {requested}")

    src = requested
    resolved_volume = False
    if resolve_volume and is_volume_name(requested.name):
        candidate = resolve_volume_entry(requested).expanduser().resolve()
        if candidate != requested and candidate.is_file():
            src = candidate
            resolved_volume = True

    info = format_info(src)
    fmt = info["effective_format"]
    seven = resolve_7z(seven_zip_path)
    if fmt == "unknown":
        if seven is None:
            raise UnsupportedArchiveError(f"不支持的压缩格式: {src.name}")
        fmt = "auto"

    dest_path = Path(dest).expanduser().resolve() if dest else src.parent / suggest_dest_name(src)
    dest_path.mkdir(parents=True, exist_ok=True)
    if progress is not None:
        try:
            progress(f"开始解压: {src.name} -> {dest_path}")
        except Exception:
            pass

    before = {path.resolve() for path in dest_path.rglob("*") if path.is_file()}
    password_list = [item for item in (passwords or []) if item]
    errors: list[str] = []
    warnings: list[str] = []
    tool = "python"
    passwords_tried = 0

    if password_provider is not None:
        try:
            for item in password_provider(src) or []:
                item = (item or "").strip()
                if item and item not in password_list:
                    password_list.append(item)
        except Exception as exc:
            warnings.append(f"查询解压信息失败: {type(exc).__name__}: {exc}")

    if seven:
        tool = f"7z ({seven})"
        passwords_tried, seven_warnings, _ = _seven_zip_extract(
            seven, src, dest_path, password_list, progress=progress
        )
        warnings.extend(seven_warnings)
    elif fmt == "zip":
        _extract_zip(src, dest_path, password_list, errors, progress=progress)
    elif fmt == "7z":
        _extract_7z(src, dest_path, password_list, errors)
    elif fmt == "rar":
        _extract_rar(src, dest_path, password_list, errors, progress=progress)
    elif fmt == "tar":
        _extract_tar(src, dest_path, errors, progress=progress)
    elif fmt in {"gz", "bz2", "xz"}:
        _extract_single(src, dest_path, fmt)
    else:
        raise UnsupportedArchiveError(f"不支持的压缩格式: {src.name}")

    nested: list[dict[str, Any]] = []
    if recurse and (max_depth is None or max_depth > 0):
        candidates: list[Path] = []
        for path in dest_path.rglob("*"):
            if not path.is_file() or path.resolve() in before:
                continue
            if is_archive_name(path.name):
                candidates.append(path)
                continue
            if format_info(path)["effective_format"] != "unknown":
                candidates.append(path)

        extracted_inputs: set[str] = set()
        for inner in candidates:
            entry = inner
            if resolve_volume and is_volume_name(inner.name):
                volume_entry = resolve_volume_entry(inner)
                if volume_entry.resolve() != inner.resolve():
                    continue
                entry = volume_entry.resolve()
            entry_key = str(entry).lower()
            if entry_key in extracted_inputs:
                continue
            extracted_inputs.add(entry_key)
            nested_passwords = list(password_list)
            if password_provider is not None:
                try:
                    for item in password_provider(entry) or []:
                        item = (item or "").strip()
                        if item and item not in nested_passwords:
                            nested_passwords.append(item)
                except Exception as exc:
                    errors.append(
                        f"嵌套目录信息查询失败 {entry.name}: {type(exc).__name__}: {exc}"
                    )
            try:
                report = extract_archive(
                    entry,
                    entry.parent / suggest_dest_name(entry),
                    passwords=nested_passwords,
                    recurse=True,
                    max_depth=max_depth - 1 if max_depth is not None else None,
                    seven_zip_path=seven_zip_path,
                    max_files=max_files,
                    password_provider=password_provider,
                    progress=progress,
                    resolve_volume=resolve_volume,
                )
                nested.append(report)
            except Exception as exc:
                errors.append(f"嵌套解压失败 {inner.name}: {exc}")

    files = _collect_files(dest_path)
    if progress is not None:
        try:
            progress(f"解压完成: {src.name}，共 {len(files)} 个文件")
        except Exception:
            pass
    result = {
        "ok": True,
        "archive": str(src),
        "format": fmt,
        "dest": str(dest_path),
        "tool": tool,
        "renamed": info["renamed"],
        "resolved_volume": resolved_volume,
        "passwords_tried": passwords_tried,
        "count": len(files),
        "files": files[:max_files],
        "files_truncated": len(files) > max_files,
        "nested": nested,
        "errors": errors,
        "warnings": warnings,
    }
    if src != requested:
        result["requested"] = str(requested)
    return result


def inspect_archive(
    archive: str | Path,
    passwords: list[str] | None = None,
    seven_zip_path: str = "",
    max_names: int = 50,
    resolve_volume: bool = True,
) -> dict[str, Any]:
    requested = Path(archive).expanduser().resolve()
    if not requested.is_file():
        raise FileNotFoundError(f"压缩包不存在: {requested}")
    src = requested
    resolved_volume = False
    if resolve_volume and is_volume_name(requested.name):
        candidate = resolve_volume_entry(requested).expanduser().resolve()
        if candidate != requested and candidate.is_file():
            src = candidate
            resolved_volume = True

    info = format_info(src)
    fmt = info["effective_format"]
    if fmt == "unknown" and resolve_7z(seven_zip_path) is None:
        raise UnsupportedArchiveError(f"不支持的压缩格式: {src.name}")

    password_list = [item for item in (passwords or []) if item]
    names: list[str] = []
    encrypted = False
    errors: list[str] = []

    if fmt == "zip":
        try:
            opener = _zip_module()
            with opener(str(src)) as zf:
                infos = zf.infolist()
                encrypted = any(info.flag_bits & 0x1 for info in infos)
                names = [_zip_name(info) for info in infos if not info.is_dir()]
        except Exception as exc:
            errors.append(str(exc))
    elif fmt == "rar":
        try:
            import rarfile

            with rarfile.RarFile(str(src)) as rf:
                encrypted = rf.needs_password()
                names = [info.filename for info in rf.infolist() if not info.isdir()]
        except Exception as exc:
            errors.append(str(exc))
    elif fmt == "7z":
        try:
            import py7zr

            try:
                with py7zr.SevenZipFile(str(src), mode="r") as zf:
                    encrypted = zf.needs_password()
                    names = [name for name in zf.getnames() if not name.endswith("/")]
            except Exception as exc:
                if password_list:
                    opened = False
                    for password in password_list:
                        try:
                            with py7zr.SevenZipFile(str(src), mode="r", password=password) as zf:
                                encrypted = True
                                names = [name for name in zf.getnames() if not name.endswith("/")]
                            opened = True
                            break
                        except Exception:
                            continue
                    if not opened:
                        errors.append(str(exc))
                else:
                    encrypted = True
                    errors.append(str(exc))
        except ImportError as exc:
            errors.append(str(exc))
    elif fmt == "tar":
        try:
            with tarfile.open(str(src), mode="r:*") as tf:
                names = [member.name for member in tf.getmembers() if not member.isdir()]
        except Exception as exc:
            errors.append(str(exc))
    elif fmt in {"gz", "bz2", "xz"}:
        output_name = src.name[: -len(f".{fmt}")]
        names = [output_name]

    if not names:
        seven = resolve_7z(seven_zip_path)
        if seven:
            candidates: list[str | None] = [None] + password_list
            for password in candidates:
                command = [seven, "l", "-slt", str(src)]
                if password:
                    command.append(f"-p{password}")
                try:
                    proc = subprocess.run(
                        command,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        timeout=120,
                        check=False,
                        **hidden_process_options(),
                    )
                except subprocess.TimeoutExpired:
                    break
                output = _decode_output(proc.stdout) + "\n" + _decode_output(proc.stderr)
                if proc.returncode in (0, 1):
                    lines = [line[7:].strip() for line in output.splitlines() if line.startswith("Path = ")]
                    names = lines[1:] if lines else []
                    encrypted = encrypted or "Encrypted = +" in output
                    break
                if "password" in output.lower() or "密码" in output:
                    encrypted = True

    return {
        "ok": not errors or bool(names),
        "archive": str(src),
        "format": fmt,
        "renamed": info["renamed"],
        "resolved_volume": resolved_volume,
        "size": src.stat().st_size,
        "encrypted": encrypted,
        "count": len(names),
        "names": names[:max_names],
        "truncated": len(names) > max_names,
        "errors": errors,
    }
