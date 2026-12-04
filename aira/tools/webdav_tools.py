from __future__ import annotations

from aira.config import Settings
from aira.tools.common import compact_report, error_payload, resolve_local, save_report, to_json
from aira.webdav import WebDAVClient
from langchain_core.tools import tool


def make_upload_tools(settings: Settings) -> list:
    def make_client() -> WebDAVClient:
        return WebDAVClient.from_settings(settings)

    def not_configured() -> str:
        return to_json(
            {
                "ok": False,
                "error": "WebDAV 未配置。请先在 .env 中设置 WEBDAV_URL、WEBDAV_USERNAME、WEBDAV_PASSWORD。",
            }
        )

    @tool
    def webdav_check() -> str:
        """检查 WebDAV 配置与连通性，返回服务地址与根目录（不包含密码）。上传前应先调用。"""
        if not settings.webdav_ready:
            return not_configured()
        try:
            return to_json(make_client().check())
        except Exception as exc:
            return to_json(error_payload(exc))

    @tool
    def webdav_list(remote_dir: str = "") -> str:
        """列出 WebDAV 远端目录内容。remote_dir 相对于 WEBDAV_ROOT，根目录传空字符串。"""
        if not settings.webdav_ready:
            return not_configured()
        try:
            entries = make_client().list_dir(remote_dir)
            return to_json(
                {
                    "ok": True,
                    "remote_dir": remote_dir or "/",
                    "count": len(entries),
                    "entries": entries[:200],
                    "truncated": len(entries) > 200,
                }
            )
        except Exception as exc:
            return to_json(error_payload(exc))

    @tool
    def webdav_mkdir(remote_dir: str) -> str:
        """在 WebDAV 上递归创建远端目录。remote_dir 相对于 WEBDAV_ROOT。"""
        if not settings.webdav_ready:
            return not_configured()
        try:
            make_client().ensure_dir(remote_dir)
            return to_json({"ok": True, "remote_dir": remote_dir})
        except Exception as exc:
            return to_json(error_payload(exc))

    @tool
    def webdav_upload_file(local_path: str, remote_path: str, overwrite: bool = True) -> str:
        """上传单个文件到 WebDAV。
        local_path: 本地文件路径（绝对路径或相对工作目录）。
        remote_path: 远端文件路径（相对于 WEBDAV_ROOT）。
        overwrite: 为 false 时远端已存在则跳过；默认跳过已存在且大小相同的文件。"""
        if not settings.webdav_ready:
            return not_configured()
        try:
            local = resolve_local(settings, local_path)
            result = make_client().upload_file(local, remote_path, overwrite=overwrite)
            return to_json(result)
        except Exception as exc:
            return to_json(error_payload(exc, local_path=str(local_path), remote_path=str(remote_path)))

    @tool
    def webdav_upload_directory(local_dir: str, remote_dir: str, overwrite: bool = True) -> str:
        """把本地目录完整上传到 WebDAV 远端目录，保持相对目录结构，自动创建远端目录并并发上传。
        local_dir: 本地目录（绝对路径或相对工作目录）。
        remote_dir: 远端目标目录（相对于 WEBDAV_ROOT），例如 resources/2026。
        overwrite: 为 false 时跳过所有已存在的远端文件。
        返回成功、跳过、失败数量与明细。"""
        if not settings.webdav_ready:
            return not_configured()
        try:
            local = resolve_local(settings, local_dir)
            result = make_client().upload_directory(
                local,
                remote_dir,
                overwrite=overwrite,
                max_workers=settings.webdav_max_workers,
            )
            report_file = save_report(settings, "upload", result)
            payload = compact_report(result)
            payload["report_file"] = report_file
            return to_json(payload)
        except Exception as exc:
            return to_json(error_payload(exc, local_dir=str(local_dir), remote_dir=str(remote_dir)))

    return [
        webdav_check,
        webdav_list,
        webdav_mkdir,
        webdav_upload_file,
        webdav_upload_directory,
    ]
