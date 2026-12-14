from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from aira import archive as archive_core
from aira import cleanup as cleanup_core
from aira.agents.supervisor import build_supervisor
from aira.agents.worker import build_cleanup_agent, build_unpack_agent, build_upload_agent
from aira.config import Settings
from aira.formats import probe_archive_format
from aira.naming import analyze_directory, resolve_volume_entry
from aira.sevenzip import ensure_7z, resolve_7z
from aira.tools.archive_tools import make_unpack_tools
from aira.webdav import WebDAVClient


class _InfoHandler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def do_GET(self) -> None:
        name = parse_qs(urlparse(self.path).query).get("name", [""])[0]
        if name == "inner_resource":
            records = [
                {
                    "id": 10,
                    "directory": name,
                    "password": "nested-pass",
                    "ai说明": "嵌套包使用 nested-pass",
                }
            ]
        else:
            records = [
                {
                    "id": 1,
                    "directory": name,
                    "password": "api-pass",
                    "ai说明": "第一条说明：使用 api-pass 解压",
                },
                {
                    "id": 2,
                    "directory": name,
                    "password": "api-alt",
                    "ai_note": "第二条说明：失败时尝试 api-alt",
                },
            ]
        payload = {"code": 0, "message": "ok", "data": records}
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _check(name: str, func: Callable[[], str]) -> bool:
    try:
        detail = func()
        print(f"[PASS] {name}" + (f": {detail}" if detail else ""))
        return True
    except Exception as exc:
        print(f"[FAIL] {name}: {type(exc).__name__}: {exc}")
        return False


def _make_encrypted_7z(path: Path, password: str, content: str = "secret", name: str = "secret.txt") -> None:
    import py7zr

    with py7zr.SevenZipFile(str(path), "w", password=password) as zf:
        zf.writestr(content, name)


def run_selftest() -> int:
    results: list[bool] = []
    with tempfile.TemporaryDirectory(prefix="aira-selftest-") as tmp:
        root = Path(tmp)
        settings = Settings(
            openai_api_key="",
            workdir=root / "workspace",
            webdav_url="",
            password_book_path=root / "workspace" / "password.txt",
            unpack_info_api_url="",
        )
        settings.ensure_workdir()

        def test_extract() -> str:
            sample = root / "sample"
            (sample / "sub").mkdir(parents=True)
            (sample / "说明.txt").write_text("hello aira", encoding="utf-8")
            (sample / "sub" / "data.bin").write_bytes(b"\x00\x01" * 256)
            with zipfile.ZipFile(sample / "inner.zip", "w") as zf:
                zf.writestr("深层/嵌套文件.txt", "nested")
            outer = root / "资源包.zip"
            with zipfile.ZipFile(outer, "w") as zf:
                for path in sorted(sample.rglob("*")):
                    zf.write(path, path.relative_to(sample).as_posix())
            progress = []
            report = archive_core.extract_archive(
                outer,
                root / "out",
                passwords=[],
                recurse=True,
                max_depth=2,
                progress=progress.append,
            )
            assert (root / "out" / "说明.txt").is_file(), "外层文件缺失"
            assert (root / "out" / "inner" / "深层" / "嵌套文件.txt").is_file(), "嵌套文件缺失"
            assert report["count"] >= 4, f"文件计数异常: {report['count']}"
            assert progress, "未产生解压进度事件"
            return f"{report['count']} 个文件，tool={report['tool']}，进度事件 {len(progress)} 个"

        results.append(_check("解压与嵌套解压", test_extract))

        def test_inspect() -> str:
            info = archive_core.inspect_archive(root / "资源包.zip")
            assert info["format"] == "zip"
            assert info["count"] >= 3
            return f"格式={info['format']}，文件数={info['count']}"

        results.append(_check("压缩包检查", test_inspect))

        def test_unknown_extension_archive_probe() -> str:
            case = root / "unknown_extension"
            case.mkdir()
            archive = case / "20260527_004.wim"
            with zipfile.ZipFile(archive, "w") as zf:
                zf.writestr("probe.txt", "detected through 7-Zip")

            def run(command, **kwargs):
                assert command[1:3] == ["l", "-slt"]
                assert command[-1] == str(archive.resolve())
                output = b"Type = 7z\r\nPhysical Size = 123\r\n\r\nPath = 20260527_004.wim\r\n"
                return subprocess.CompletedProcess(command, 0, output)

            with patch("aira.formats.resolve_7z", return_value="7z"), patch(
                "aira.formats.subprocess.run", side_effect=run
            ):
                detected = probe_archive_format(archive)
            assert detected == "7z", detected
            assert archive.suffix == ".wim", "探测不得改动源名称"
            return f"unknown extension detected as {detected} without renaming source"

        results.append(_check("未知扩展名归档探测", test_unknown_extension_archive_probe))

        def test_encrypted() -> str:
            encrypted = root / "encrypted.7z"
            _make_encrypted_7z(encrypted, "secret")
            report = archive_core.extract_archive(
                encrypted, root / "enc_out", passwords=["wrong", "secret"]
            )
            assert (root / "enc_out" / "secret.txt").is_file(), "加密包解压失败"
            return f"passwords_tried={report['passwords_tried']}"

        results.append(_check("密码压缩包解压", test_encrypted))

        def test_analysis_rename() -> str:
            case = root / "analysis_case"
            case.mkdir()
            original = case / "原版.zip"
            with zipfile.ZipFile(original, "w") as zf:
                zf.writestr("inside.txt", "renamed zip")
            renamed = case / "伪装文件.dat"
            original.rename(renamed)

            analysis = analyze_directory(case)
            group = next(
                group
                for group in analysis["groups"]
                if Path(group["primary"]).resolve() == renamed.resolve()
            )
            assert group["format"] == "zip", group
            assert group["renamed"] is True, group

            found = archive_core.find_archives(case)
            assert any(item["renamed"] for item in found), found

            report = archive_core.extract_archive(renamed, case / "renamed_out")
            assert (case / "renamed_out" / "inside.txt").is_file(), "改名压缩包解压失败"
            return f"识别为 {report['format']}"

        results.append(_check("改名压缩包分析", test_analysis_rename))

        def test_split_volume() -> str:
            seven = resolve_7z()
            if not seven:
                return "跳过（未安装 7z）"
            case = root / "split_case"
            case.mkdir()
            payload = case / "payload.bin"
            payload.write_bytes(os.urandom(60 * 1024))
            proc = subprocess.run(
                [seven, "a", "-t7z", "-v16k", str(case / "bundle.7z"), str(payload)],
                cwd=case,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )
            assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
            payload.unlink()

            analysis = analyze_directory(case)
            group = next(group for group in analysis["groups"] if group["kind"] == "split_7z")
            assert group["complete"] is True, group
            assert group["primary"].lower().endswith(".7z.001"), group["primary"]

            entry = resolve_volume_entry(case / "bundle.7z.002")
            assert entry.name == "bundle.7z.001", entry.name

            report = archive_core.extract_archive(case / "bundle.7z.002", case / "split_out")
            assert report["resolved_volume"] is True
            assert (case / "split_out" / "payload.bin").is_file(), "分卷解压失败"
            return f"{group['part_count']} 卷，入口自动定位"

        results.append(_check("分卷分析与解压", test_split_volume))

        def test_annotated_split_7z_probe() -> str:
            case = root / "annotated_split_7z_case"
            case.mkdir()
            parts = [
                case / "2.7z.001删除中文",
                case / "2.7z.002",
                case / "2.7z.003",
            ]
            for index, path in enumerate(parts):
                path.write_bytes(b"7z\xbc\xaf\x27\x1cfixture" if index == 0 else b"continuation")

            def run(command, **kwargs):
                assert Path(command[-1]).name == "2.7z.001"
                assert Path(command[-1]).with_name("2.7z.002").is_file()
                assert Path(command[-1]).with_name("2.7z.003").is_file()
                if command[1] == "l":
                    return subprocess.CompletedProcess(command, 0, b"Type = 7z\r\nVolumes = 3\r\n")
                return subprocess.CompletedProcess(command, 0, b"Everything is Ok")

            from aira.naming import numbered_name_group

            group = numbered_name_group(parts[0])
            assert group is not None
            assert [Path(path) for path in group["parts"]] == [path.resolve() for path in parts], group
            with patch.object(archive_core, "resolve_7z", return_value="7z"), patch.object(
                archive_core.subprocess, "run", side_effect=run
            ):
                report = archive_core.inspect_numbered_group(group["parts"], group["numbers"], group["base"])
            assert report["can_extract"], report

            def extract_group(paths, numbers, base, dest, **kwargs):
                assert [Path(item).name for item in paths] == [path.name for path in parts]
                assert numbers == [1, 2, 3] and base == "2"
                assert Path(dest).name == "2"
                return {"ok": True}

            with patch.object(archive_core, "resolve_7z", return_value="7z"), patch.object(
                archive_core, "inspect_numbered_group",
                return_value={"can_extract": True, "format": "7z", "reason": "通过"},
            ), patch.object(archive_core, "extract_numbered_group", side_effect=extract_group) as extract:
                report = archive_core.extract_archive(parts[0], passwords=["candidate"])
            assert report["ok"] and extract.called
            return "尾注首卷经联合验证后自动路由到分卷解压"

        results.append(_check("尾注 7z 分卷验证", test_annotated_split_7z_probe))

        def test_apk_part_candidate() -> str:
            case = root / "apk_split_case"
            case.mkdir()
            first = case / "vyVlNAZj.part01.apk"
            second = case / "vyVlNAZj.part02.apk"
            first.write_bytes(b"PK\x03\x04first")
            second.write_bytes(b"second")

            analysis = analyze_directory(case)
            assert all(group["kind"] == "single" for group in analysis["groups"]), analysis["groups"]
            candidates = analysis["possible_part_sets"]
            assert len(candidates) == 1, candidates
            assert len(candidates[0]["parts"]) == 2, candidates
            assert resolve_volume_entry(second) == second
            return "保留独立项并提供名称候选"

        results.append(_check("APK 分卷名称候选", test_apk_part_candidate))

        def test_encrypted_renamed_volume_probe() -> str:
            case = root / "encrypted_renamed_volume"
            case.mkdir()
            parts = [case / f"bundle.part{number:02d}.apk" for number in (1, 2)]
            for path in parts:
                path.write_bytes(b"fixture")

            def probe(test_output: bytes, exit_code: int = 2, volumes: int = 2):
                def run(command, **kwargs):
                    if command[1] == "t":
                        assert Path(command[-1]).name == "bundle.part01.rar"
                        assert Path(command[-1]).with_name("bundle.part02.rar").is_file()
                        return subprocess.CompletedProcess(command, exit_code, test_output)
                    output = f"Type = Rar5\r\nVolumes = {volumes}\r\n".encode()
                    return subprocess.CompletedProcess(command, 0, output)

                with patch.object(archive_core, "resolve_7z", return_value="7z"), patch.object(
                    archive_core.subprocess, "run", side_effect=run
                ):
                    return archive_core.inspect_numbered_group(parts, [1, 2], "bundle")

            locked = probe(b"Enter password (will not be echoed):\r\nBreak signaled", 255)
            assert locked["confirmed_volume"] and locked["can_extract"], locked
            assert locked["password_required"] and not locked["content_verified"], locked
            missing = probe(b"Enter password", volumes=3)
            assert missing["missing_parts"] == [3] and not missing["can_extract"], missing
            damaged = probe(b"Unexpected end of archive\r\nEnter password")
            assert not damaged["can_extract"], damaged
            failed = probe(b"Data Error")
            assert failed["confirmed_volume"] and not failed["can_extract"], failed
            passed = probe(b"Everything is Ok", 0)
            assert passed["content_verified"] and passed["can_extract"], passed

            password_case = root / "probe_password_case"
            password_case.mkdir()
            password_parts = [password_case / f"bundle.7z.{number:03d}" for number in (1, 2)]
            for path in password_parts:
                path.write_bytes(b"7z\xbc\xaf\x27\x1cfixture" if path == password_parts[0] else b"fixture")
            from aira.naming import numbered_name_group

            group = numbered_name_group(password_parts[0])
            assert group and group["base"] == "bundle", group
            commands = []

            def password_run(command, **kwargs):
                commands.append(command)
                if command[1] == "l":
                    if "-pfixture-pass" in command:
                        return subprocess.CompletedProcess(command, 0, b"Type = 7z\r\nVolumes = 2\r\n")
                    return subprocess.CompletedProcess(command, 2, b"Enter password")
                if "-pfixture-pass" in command:
                    return subprocess.CompletedProcess(command, 0, b"Everything is Ok")
                return subprocess.CompletedProcess(command, 2, b"Enter password")

            with patch.object(archive_core, "resolve_7z", return_value="7z"), patch.object(
                archive_core.subprocess, "run", side_effect=password_run
            ):
                checked = archive_core.inspect_numbered_group(
                    group["parts"], group["numbers"], group["base"], passwords=["fixture-pass"]
                )
                rejected = archive_core.inspect_numbered_group(
                    group["parts"], group["numbers"], group["base"], passwords=["wrong-fixture"]
                )
            assert checked["content_verified"] and checked["can_extract"], checked
            assert rejected["password_required"] and not rejected["can_extract"], rejected
            assert any("-pfixture-pass" in command for command in commands), commands

            def extract(path, dest, **kwargs):
                assert path.name == "bundle.part01.rar"
                assert path.with_name("bundle.part02.rar").is_file()
                assert kwargs["passwords"] == ["api-fixture", "book-fixture"]
                return {"ok": True}

            with patch.object(archive_core, "inspect_numbered_group", return_value=locked), patch.object(
                archive_core, "extract_archive", side_effect=extract
            ):
                report = archive_core.extract_numbered_group(
                    parts, [1, 2], "bundle", case / "out", passwords=["api-fixture", "book-fixture"]
                )
            assert report["ok"] and all(path.is_file() for path in parts)
            return "加密提示放行到首卷，缺卷和损坏不放行"

        results.append(_check("改名分卷密码阻塞", test_encrypted_renamed_volume_probe))

        def test_monitor_dispatch() -> str:
            from types import SimpleNamespace

            from aira.gui.monitor_tab import MonitorTab
            from aira.gui.watcher import ArchiveWatcher

            watch_dir = root / "monitor_case"
            resource = watch_dir / "resource"
            resource.mkdir(parents=True)
            sub = resource / "sub"
            sub.mkdir()
            source = sub / "sample.zip"
            source.write_bytes(b"fixture")
            logs = []
            submitted = []
            cancelled = threading.Event()
            tab = SimpleNamespace(
                detected=0,
                _post=lambda callback: callback(), _update_stats=lambda: None,
                log=lambda level, text: logs.append((level, text)),
                _pipeline=SimpleNamespace(submit=lambda path, *_: submitted.append(path) or True),
            )
            watcher = ArchiveWatcher(
                directory=watch_dir,
                on_ready=lambda path: MonitorTab._archive_ready(tab, path, settings, cancelled, watcher),
                on_event=lambda level, text: logs.append((level, text)),
            )
            for count in (1, 2):
                with patch("aira.gui.watcher.time.time", return_value=source.stat().st_mtime + 60):
                    watcher.scan_existing()
                    watcher._process_pending()
                assert tab.detected == count, (tab.detected, logs, watcher._pending)
            assert list(sub.iterdir()) == [source]
            assert submitted == [resource.resolve(), resource.resolve()], submitted
            assert source.read_bytes() == b"fixture"
            return "回调只派发直属目录，不直接修改文件"

        results.append(_check("监控目录任务派发", test_monitor_dispatch))

        def test_resource_pipeline() -> str:
            from aira import pipeline

            resource = root / "pipeline_case" / "1"
            sub = resource / "sub"
            sub.mkdir(parents=True)
            inner = root / "inner-fixture.7z"
            _make_encrypted_7z(inner, "agent-fixture", "nested", "nested/output.txt")
            outer = sub / "outer.dat"
            with zipfile.ZipFile(outer, "w") as archive:
                archive.write(inner, "密码提示/inner.7z")
                archive.writestr("dir/output.txt", "outer")
            (resource / "output.txt").write_text("original", encoding="utf-8")
            (resource / "bad.zip").write_bytes(b"not a ZIP")
            (resource / "missing.7z.002").write_bytes(b"missing first half")
            book = root / "pipeline-passwords.txt"
            book.write_text("book-fixture\n", encoding="utf-8")
            config = Settings(openai_api_key="", workdir=root, password_book_path=book,
                              unpack_info_api_url="http://unused.test", unpack_info_api_auto=True,
                              recycle_extracted_sources=True, auto_clean_junk=False)
            calls = []
            recycled = []

            def ask(_, task, data):
                calls.append((task, data))
                return {"passwords": ["agent-fixture"]} if task == "tree" and "inner.7z" in data else {}

            def recycle(path):
                recycled.append(path.name)
                if path.is_dir():
                    path.rmdir()
                else:
                    assert (resource / "2-output.txt").exists()
                    path.unlink()

            def lookup(_settings, _directory):
                assert (resource / "outer.zip").is_file()
                assert not sub.exists()
                return {"ok": True, "password_hints": ["api-fixture"]}

            with patch.object(pipeline._Analyzer, "ask", ask), patch.object(pipeline, "_trash", recycle), patch.object(
                pipeline, "query_unpack_info", side_effect=lookup
            ) as query, patch.object(pipeline, "extract_archive", wraps=pipeline.extract_archive) as extract:
                worker = pipeline.ResourcePipeline(lambda *_: None)
                outputs = worker.process(resource, config, *pipeline._inventory(resource))
                query.assert_called_once_with(config, str(resource))
                nested_call = next(call for call in extract.call_args_list if call.args[0].name == "inner.7z")
                assert nested_call.args[0].parent == resource and not nested_call.kwargs["allow_password_api"]
                assert {"agent-fixture", "api-fixture", "book-fixture"} <= set(nested_call.kwargs["passwords"])
            assert [task for task, _ in calls] == ["tree", "rename", "volumes"] * 3
            assert {"sub", "密码提示", "dir", "outer.zip", "nested", "inner.7z"} == set(recycled), recycled
            assert {p.name for p in outputs} == {"output.txt", "2-output.txt", "3-output.txt", "bad.zip", "missing.7z.002"}
            assert [(resource / name).read_text(encoding="utf-8") for name in (
                "output.txt", "2-output.txt", "3-output.txt")] == ["original", "outer", "nested"]
            return "查询前平铺并回收空目录，所有解压层复用资源目录的查询结果"

        results.append(_check("监控资源分层流水线", test_resource_pipeline))

        def test_pipeline_disguised_archives() -> str:
            from aira import pipeline

            seven = resolve_7z(settings.seven_zip_path)
            assert seven, "真实 WIM 回归测试需要完整的 7-Zip"
            case = root / "pipeline_disguised" / "20260527_004"
            case.mkdir(parents=True)
            disguised_zip = case / "20260527_004.wim"
            with zipfile.ZipFile(disguised_zip, "w") as zf:
                zf.writestr("from-zip.txt", "zip")
            payload = root / "from-wim.txt"
            payload.write_text("wim", encoding="utf-8")
            disguised_wim = case / "image.随机后缀"
            subprocess.run([seven, "a", "-twim", str(disguised_wim), str(payload)],
                           check=True, capture_output=True, timeout=30)
            assert probe_archive_format(disguised_wim, seven) == "wim"
            config = Settings(openai_api_key="", workdir=root, seven_zip_path=seven, unpack_info_api_url="",
                              password_book_path=root / "none.txt", recycle_extracted_sources=False,
                              auto_clean_junk=False)
            logs = []

            def ask(_, task, data):
                if task == "rename" and any(item["name"] == disguised_zip.name for item in data):
                    formats = {item["name"]: item["format"] for item in data}
                    assert formats == {disguised_zip.name: "zip", disguised_wim.name: "wim"}
                    return {"suffixes": {disguised_zip.name: ".7z", disguised_wim.name: ".rar"}}
                return {}

            with patch.object(pipeline._Analyzer, "ask", ask):
                worker = pipeline.ResourcePipeline(lambda _, text: logs.append(text))
                worker.process(case, config, *pipeline._inventory(case))
            assert (case / "20260527_004.zip").is_file() and (case / "image.wim").is_file(), logs
            assert not disguised_zip.exists() and not disguised_wim.exists(), logs
            assert (case / "from-zip.txt").read_text(encoding="utf-8") == "zip", logs
            assert (case / payload.name).read_text(encoding="utf-8") == "wim", logs
            assert "失败或未完成 0 项" in logs[-1], logs
            return "伪装成 WIM 的 ZIP 和任意尾缀的真实 WIM 均按工具结果改名并解包"

        results.append(_check("监控任意尾缀归档识别", test_pipeline_disguised_archives))

        def test_pipeline_agent_format_fallback() -> str:
            from aira import pipeline

            case = root / "pipeline_agent_fallback"
            case.mkdir()
            source = case / "payload.临时后缀"
            plain = case / "notes.txt"
            source.write_bytes(b"heuristic fixture")
            plain.write_text("plain text", encoding="utf-8")
            analyzer = pipeline._Analyzer(settings, lambda *_: None)
            with patch.object(analyzer, "ask", side_effect=lambda task, data: {
                "suffixes": {source.name: ".7z"}
            } if task == "rename" else {}):
                paths, formats = pipeline._normalize([source, plain], "", analyzer, lambda *_: None)
                jobs = pipeline._jobs(paths, formats, analyzer)
            renamed = case / "payload.7z"
            assert jobs == [(renamed, [renamed], False, None)], jobs
            assert renamed.is_file() and not source.exists() and plain.is_file()
            return "本地工具无法确认时仅改名 Agent 有依据指出的文件"

        results.append(_check("监控 Agent 归档格式兜底", test_pipeline_agent_format_fallback))

        def test_pipeline_split() -> str:
            from aira import pipeline

            seven = resolve_7z(settings.seven_zip_path)
            assert seven, "分卷回归测试需要 7-Zip"
            case = root / "pipeline_split"
            case.mkdir()
            payload = root / "split-data.bin"
            payload.write_bytes(os.urandom(12000))
            subprocess.run([seven, "a", "-t7z", "-v4k", str(case / "bundle.7z"), str(payload)],
                           check=True, capture_output=True, timeout=30)
            volumes = list(case.glob("bundle.7z.*"))
            assert len(volumes) > 1
            for volume in volumes:
                volume.rename(volume.with_name(volume.name + "-note"))

            def recycle(path):
                assert (case / payload.name).read_bytes() == payload.read_bytes()
                path.unlink()

            config = Settings(openai_api_key="", workdir=root, recycle_extracted_sources=True,
                              unpack_info_api_url="", password_book_path=root / "none.txt", auto_clean_junk=False)
            with patch.object(pipeline, "_trash", side_effect=recycle) as trash:
                worker = pipeline.ResourcePipeline(lambda *_: None)
                worker.process(case, config, *pipeline._inventory(case))
                assert {call.args[0] for call in trash.call_args_list} == set(volumes)
            assert list(case.iterdir()) == [case / payload.name]
            return f"{len(volumes)} 卷恢复标准文件名并从首卷完整解压"

        results.append(_check("监控分卷改名及回收", test_pipeline_split))

        def test_pipeline_standard_7z_names() -> str:
            from aira import pipeline

            case = root / "pipeline_standard_7z"
            case.mkdir()
            first = case / "姝姬.7z.001"
            second = case / "姝姬.7z.002"
            first.write_bytes(b"7z\xbc\xaf\x27\x1c" + b"fixture")
            second.write_bytes(b"continuation")
            analyzer = pipeline._Analyzer(settings, lambda *_: None)
            normalized, formats = pipeline._normalize([first, second], "", analyzer, lambda *_: None)
            assert [item.name for item in normalized] == [first.name, second.name]
            assert formats[first] == formats[second] == "7z"
            return "已有 7z 分卷后缀不会重复追加扩展名"

        results.append(_check("监控标准分卷命名保护", test_pipeline_standard_7z_names))

        def test_agent_volume_suffix_is_authoritative() -> str:
            from aira import pipeline

            case = root / "agent_suffix_case"
            case.mkdir()
            first = case / "姝姬.7z.001"
            second = case / "姝姬.7z.002"
            first.write_bytes(b"7z\xbc\xaf\x27\x1cfixture")
            second.write_bytes(b"continuation")
            analyzer = pipeline._Analyzer(settings, lambda *_: None)
            with patch.object(analyzer, "ask", return_value={"suffixes": {
                first.name: ".7z.001", second.name: ".7z.002"
            }}):
                normalized, _ = pipeline._normalize([first, second], "", analyzer, lambda *_: None)
            assert [item.name for item in normalized] == [first.name, second.name]
            assert all(".7z.7z." not in item.name for item in normalized)
            return "接受 Agent 的分卷后缀建议并规范化为唯一扩展名"

        results.append(_check("Agent 分卷后缀建议", test_agent_volume_suffix_is_authoritative))

        def test_agent_annotated_volume_suffix() -> str:
            from aira import pipeline

            case = root / "agent_annotated_volume_case"
            case.mkdir()
            first = case / "2.7z.001删除中文"
            second = case / "2.7z.002"
            first.write_bytes(b"7z\xbc\xaf\x27\x1cfixture")
            second.write_bytes(b"continuation")
            analyzer = pipeline._Analyzer(settings, lambda *_: None)
            with patch.object(analyzer, "ask", return_value={"suffixes": {
                first.name: ".7z.001", second.name: ".7z.002"
            }}):
                normalized, formats = pipeline._normalize([first, second], "", analyzer, lambda *_: None)
            assert [item.name for item in normalized] == ["2.7z.001", "2.7z.002"]
            assert formats[normalized[0]] == formats[normalized[1]] == "7z"
            return "清除分卷尾部提示后接受 Agent 的完整后缀建议"

        results.append(_check("Agent 尾注分卷建议", test_agent_annotated_volume_suffix))

        def test_resource_queue() -> str:
            from aira import pipeline

            folders = [root / "queue_case" / name for name in ("1", "2")]
            for folder in folders:
                folder.mkdir(parents=True)
                (folder / "file.txt").touch()
            started = threading.Event()
            release = threading.Event()
            ended = threading.Event()
            order = []

            def process(folder, *_):
                order.append(folder.name)
                if folder == folders[0]:
                    started.set()
                    assert release.wait(5)
                else:
                    ended.set()
                return {}

            with patch.object(pipeline.ResourcePipeline, "process", side_effect=process):
                worker = pipeline.ResourcePipeline(lambda *_: None)
                cancelled = threading.Event()
                assert worker.submit(folders[0], settings, cancelled, lambda: False)
                try:
                    assert started.wait(5)
                    assert worker.submit(folders[1], settings, cancelled, lambda: False)
                    assert not worker.submit(folders[1], settings, cancelled, lambda: False)
                    assert order == ["1"]
                finally:
                    release.set()
                assert ended.wait(5)
            assert order == ["1", "2"]
            return "前一目录完成后才开始下一个目录"

        results.append(_check("监控资源串行队列", test_resource_queue))

        def test_password_book() -> str:
            book = root / "password_book.txt"
            book.write_text("wrong\n测试资源----book-pass\n", encoding="utf-8")
            case = root / "book_case"
            case.mkdir()
            archive = case / "book.7z"
            _make_encrypted_7z(archive, "book-pass", "book content", "book.txt")
            tool_settings = Settings(
                openai_api_key="",
                workdir=root,
                password_book_path=book,
                unpack_info_api_url="",
            )
            tools = {item.name: item for item in make_unpack_tools(tool_settings)}
            result = json.loads(tools["extract_archive"].invoke({"path": str(archive)}))
            assert result["ok"], result
            assert result["password_sources"]["book"] >= 1, result["password_sources"]
            assert (case / "book" / "book.txt").read_text(encoding="utf-8") == "book content"
            return f"密码本候选 {result['password_sources']['book']} 个"

        results.append(_check("密码本自动解压", test_password_book))

        def test_info_api() -> str:
            server = ThreadingHTTPServer(("127.0.0.1", 0), _InfoHandler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                port = server.server_address[1]
                case = root / "api_case"
                case.mkdir()
                archive = case / "api.7z"
                _make_encrypted_7z(archive, "api-pass", "api content", "api.txt")
                tool_settings = Settings(
                    openai_api_key="",
                    workdir=root,
                    password_book_path=root / "none.txt",
                    unpack_info_api_url=f"http://127.0.0.1:{port}/info",
                )
                tools = {item.name: item for item in make_unpack_tools(tool_settings)}

                info = json.loads(
                    tools["query_unpack_info"].invoke({"directory_name": "api_case"})
                )
                assert info["ok"], info
                assert info["directory_name"] == "api_case"
                assert "name=api_case" in (info.get("request_url") or "")
                assert info["record_count"] == 2, info
                assert len(info["instructions"]) >= 2, info["instructions"]
                assert "api-pass" in (info.get("password_hints") or []), info
                assert "api-alt" in (info.get("password_hints") or []), info

                result = json.loads(tools["extract_archive"].invoke({"path": str(archive)}))
                assert result["ok"], result
                assert result["password_sources"]["extra"] >= 1, result["password_sources"]
                assert (case / "api" / "api.txt").read_text(encoding="utf-8") == "api content"

                analysis = json.loads(
                    tools["analyze_unpack_directory"].invoke({"path": str(case)})
                )
                assert analysis["info_api"]["ok"] is True, analysis.get("info_api")

                nested_case = root / "nested_case"
                nested_case.mkdir()
                inner = nested_case / "inner.7z"
                _make_encrypted_7z(inner, "nested-pass", "nested content", "inner.txt")
                outer = nested_case / "outer.zip"
                with zipfile.ZipFile(outer, "w") as zf:
                    zf.write(inner, "inner_resource/inner.7z")
                inner.unlink()
                nested_result = json.loads(
                    tools["extract_archive"].invoke(
                        {"path": str(outer), "dest": str(nested_case / "out")}
                    )
                )
                assert nested_result["ok"], nested_result
                target = nested_case / "out" / "inner_resource" / "inner" / "inner.txt"
                assert target.is_file(), f"嵌套接口密码解压失败: {nested_result.get('errors')}"
                return "多记录解析、URL 参数、嵌套接口密码成功"
            finally:
                server.shutdown()
                server.server_close()

        results.append(_check("解压信息接口", test_info_api))

        def test_cleanup_scan() -> str:
            case = root / "cleanup_case"
            case.mkdir()
            (case / "正片.mp4").write_bytes(b"\x00" * 1024 * 1024)
            (case / "更多资源.txt").write_text(
                "更多资源请访问 www.example.com，关注公众号扫码获取", encoding="utf-8"
            )
            (case / "点击访问.url").write_text(
                "[InternetShortcut]\nURL=https://example.com\n", encoding="utf-8"
            )
            (case / "推广图.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 256)
            (case / "说明.txt").write_text(
                "解压密码: abc123\n请阅读说明", encoding="utf-8"
            )
            with zipfile.ZipFile(case / "资源.zip", "w") as zf:
                zf.writestr("data.bin", "x" * 1024)
            report = cleanup_core.scan_directory(case)
            candidates = {item["path"] for item in report["candidates"]}
            assert "更多资源.txt" in candidates, candidates
            assert "点击访问.url" in candidates, candidates
            assert "推广图.png" in candidates, candidates
            assert "正片.mp4" not in candidates, candidates
            assert "资源.zip" not in candidates, candidates
            assert {item["path"] for item in report["archives"]} == {"资源.zip"}, report
            blocked = cleanup_core.cleanup_files(case, [str(case / "资源.zip")])
            assert blocked["skipped"], blocked
            return f"候选 {len(candidates)} 个，压缩包受保护"

        results.append(_check("杂乱资源扫描", test_cleanup_scan))

        def test_seven_zip() -> str:
            result = ensure_7z(settings, install_if_missing=False)
            assert result["ok"], result
            return result.get("version") or result.get("path", "")

        results.append(_check("7-Zip 检测", test_seven_zip))

        def test_supervisor_graph() -> str:
            agent = build_supervisor(settings, require_key=False)
            nodes = set(agent.get_graph().nodes.keys())
            assert {"model", "tools"} <= nodes, nodes
            return "主 Agent 图编译成功"

        results.append(_check("主 Agent 图编译", test_supervisor_graph))

        def test_worker_graphs() -> str:
            unpack = build_unpack_agent(settings, require_key=False)
            upload = build_upload_agent(settings, require_key=False)
            cleanup = build_cleanup_agent(settings, require_key=False)
            assert unpack.get_graph() is not None
            assert upload.get_graph() is not None
            assert cleanup.get_graph() is not None
            return "解压、上传与清理子 Agent 图编译成功"

        results.append(_check("子 Agent 图编译", test_worker_graphs))

        def test_webdav_url() -> str:
            client = WebDAVClient("https://example.com/dav", root="/资源 库")
            url = client._url("测试 文件.txt")
            assert "%E8%B5%84%E6%BA%90%20%E5%BA%93" in url, url
            assert "%E6%B5%8B%E8%AF%95%20%E6%96%87%E4%BB%B6.txt" in url, url
            return url

        results.append(_check("WebDAV URL 编码", test_webdav_url))

    passed = sum(1 for item in results if item)
    print(f"\n自测结果: {passed}/{len(results)} 通过")
    return 0 if passed == len(results) else 1
