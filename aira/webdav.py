from __future__ import annotations

import posixpath
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlparse

import requests

from aira.config import Settings

DAV_NAMESPACE = {"d": "DAV:"}
PROPFIND_BODY = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<d:propfind xmlns:d="DAV:"><d:prop>'
    "<d:getcontentlength/><d:getlastmodified/><d:resourcetype/>"
    "</d:prop></d:propfind>"
)


class WebDAVError(RuntimeError):
    pass


class WebDAVNotConfiguredError(WebDAVError):
    pass


def _clean_remote(path: str) -> str:
    return path.replace("\\", "/").strip("/")


class WebDAVClient:
    def __init__(
        self,
        url: str,
        username: str = "",
        password: str = "",
        root: str = "",
        verify_ssl: bool = True,
        timeout: int = 120,
        skip_existing: bool = True,
    ) -> None:
        raw_url = (url or "").strip()
        if not raw_url:
            raise WebDAVNotConfiguredError(
                "未配置 WebDAV。请在 .env 中设置 WEBDAV_URL、WEBDAV_USERNAME、WEBDAV_PASSWORD。"
            )
        if not raw_url.startswith(("http://", "https://")):
            raw_url = "https://" + raw_url

        self._init_kwargs = {
            "url": raw_url,
            "username": username,
            "password": password,
            "root": root,
            "verify_ssl": verify_ssl,
            "timeout": timeout,
            "skip_existing": skip_existing,
        }
        self.base_url = raw_url.rstrip("/") + "/"
        self.root = _clean_remote(root)
        self.auth = (username, password) if username else None
        self.verify_ssl = verify_ssl
        self.timeout = timeout
        self.skip_existing = skip_existing
        self.session = self._new_session()

    @classmethod
    def from_settings(cls, settings: Settings) -> "WebDAVClient":
        return cls(
            url=settings.webdav_url,
            username=settings.webdav_username,
            password=settings.webdav_password,
            root=settings.webdav_root,
            verify_ssl=settings.webdav_verify_ssl,
            timeout=settings.webdav_timeout,
            skip_existing=settings.webdav_skip_existing,
        )

    def _new_session(self) -> requests.Session:
        session = requests.Session()
        if self.auth:
            session.auth = self.auth
        session.verify = self.verify_ssl
        session.headers.update({"User-Agent": "AIResourceAgent/0.1"})
        return session

    def clone(self) -> "WebDAVClient":
        return WebDAVClient(**self._init_kwargs)

    def _remote_parts(self, remote: str) -> list[str]:
        parts = [part for part in _clean_remote(remote).split("/") if part]
        if self.root:
            parts = [part for part in self.root.split("/") if part] + parts
        return parts

    def _url(self, remote: str) -> str:
        parts = self._remote_parts(remote)
        quoted = "/".join(quote(part, safe="") for part in parts)
        return self.base_url + quoted

    def _request(self, method: str, remote: str = "", **kwargs: Any) -> requests.Response:
        kwargs.setdefault("timeout", self.timeout)
        url = self._url(remote)
        try:
            return self.session.request(method, url, **kwargs)
        except requests.RequestException as exc:
            raise WebDAVError(f"WebDAV {method} 请求失败: {url}: {exc}") from exc

    def ensure_dir(self, remote_dir: str) -> None:
        parts = _clean_remote(remote_dir).split("/")
        parts = [part for part in parts if part]
        if not parts:
            return
        for index in range(1, len(parts) + 1):
            current = "/".join(parts[:index])
            response = self._request("MKCOL", current + "/")
            if response.status_code in (200, 201, 204, 301, 405):
                continue
            if response.status_code == 409:
                raise WebDAVError(f"创建目录失败（父目录不存在）: {current}")
            raise WebDAVError(
                f"创建目录失败 {current}: HTTP {response.status_code} {response.text[:200]}"
            )

    def _propfind(self, remote: str, depth: str) -> requests.Response | None:
        response = self._request(
            "PROPFIND",
            remote,
            headers={"Depth": depth, "Content-Type": "application/xml; charset=utf-8"},
            data=PROPFIND_BODY.encode("utf-8"),
        )
        if response.status_code == 404:
            return None
        if response.status_code in (401, 403):
            raise WebDAVError(f"WebDAV 鉴权失败: HTTP {response.status_code}")
        if response.status_code not in (200, 207):
            raise WebDAVError(
                f"WebDAV PROPFIND 失败: HTTP {response.status_code} {response.text[:200]}"
            )
        return response

    def stat(self, remote: str) -> dict[str, Any] | None:
        response = self._propfind(remote, "0")
        if response is None:
            return None
        try:
            root = ET.fromstring(response.text)
        except ET.ParseError:
            return {"remote": _clean_remote(remote), "is_dir": False, "size": 0}
        entry = root.find("d:response", DAV_NAMESPACE)
        if entry is None:
            return None
        is_dir = entry.find(".//d:resourcetype/d:collection", DAV_NAMESPACE) is not None
        size_text = entry.findtext(".//d:getcontentlength", default="0", namespaces=DAV_NAMESPACE)
        modified = entry.findtext(".//d:getlastmodified", default="", namespaces=DAV_NAMESPACE)
        try:
            size = int(size_text or 0)
        except ValueError:
            size = 0
        return {
            "remote": _clean_remote(remote),
            "is_dir": is_dir,
            "size": size,
            "modified": modified,
        }

    def exists(self, remote: str) -> bool:
        return self.stat(remote) is not None

    def list_dir(self, remote_dir: str = "") -> list[dict[str, Any]]:
        response = self._propfind(remote_dir, "1")
        if response is None:
            raise WebDAVError(f"远端目录不存在: {_clean_remote(remote_dir) or '/'}")
        try:
            root = ET.fromstring(response.text)
        except ET.ParseError as exc:
            raise WebDAVError(f"无法解析 WebDAV 响应: {exc}") from exc

        base_path = urlparse(self.base_url).path
        requested = "/".join(self._remote_parts(remote_dir))
        entries: list[dict[str, Any]] = []
        for item in root.findall("d:response", DAV_NAMESPACE):
            href = item.findtext("d:href", default="", namespaces=DAV_NAMESPACE)
            if not href:
                continue
            href_path = unquote(urlparse(href).path)
            if href_path.startswith(base_path):
                relative = href_path[len(base_path) :]
            else:
                relative = href_path
            relative = relative.strip("/")
            if not relative:
                continue
            if relative == requested:
                continue
            is_dir = item.find(".//d:resourcetype/d:collection", DAV_NAMESPACE) is not None
            size_text = item.findtext(".//d:getcontentlength", default="0", namespaces=DAV_NAMESPACE)
            try:
                size = int(size_text or 0)
            except ValueError:
                size = 0
            name = relative.rsplit("/", 1)[-1]
            entries.append({"name": name, "path": relative, "is_dir": is_dir, "size": size})
        entries.sort(key=lambda entry: (not entry["is_dir"], entry["name"].lower()))
        return entries

    def check(self) -> dict[str, Any]:
        try:
            response = self._propfind("", "0")
            status = response.status_code if response is not None else 404
            return {
                "ok": response is not None,
                "status": status,
                "base_url": self.base_url,
                "root": self.root,
            }
        except WebDAVError as exc:
            return {"ok": False, "error": str(exc), "base_url": self.base_url, "root": self.root}

    def upload_file(
        self,
        local_path: str | Path,
        remote_path: str,
        overwrite: bool = True,
        skip_existing: bool | None = None,
    ) -> dict[str, Any]:
        local = Path(local_path).expanduser().resolve()
        if not local.is_file():
            raise FileNotFoundError(f"本地文件不存在: {local}")
        remote = _clean_remote(remote_path)
        if not remote:
            raise ValueError("远端路径不能为空")

        skip = self.skip_existing if skip_existing is None else skip_existing
        if not overwrite or skip:
            info = self.stat(remote)
            if info is not None:
                if not overwrite:
                    return {
                        "ok": True,
                        "skipped": True,
                        "reason": "远端已存在",
                        "local": str(local),
                        "remote": remote,
                        "size": local.stat().st_size,
                    }
                if skip and not info.get("is_dir") and info.get("size") == local.stat().st_size:
                    return {
                        "ok": True,
                        "skipped": True,
                        "reason": "远端已存在且大小一致",
                        "local": str(local),
                        "remote": remote,
                        "size": local.stat().st_size,
                    }

        parent = posixpath.dirname(remote)
        if parent:
            self.ensure_dir(parent)

        size = local.stat().st_size
        last_error = ""
        for attempt in range(3):
            try:
                with open(local, "rb") as handle:
                    response = self.session.put(
                        self._url(remote),
                        data=handle,
                        headers={"Content-Length": str(size)},
                        timeout=self.timeout,
                    )
                if response.status_code in (200, 201, 204):
                    return {
                        "ok": True,
                        "skipped": False,
                        "local": str(local),
                        "remote": remote,
                        "size": size,
                        "status": response.status_code,
                    }
                if response.status_code in (401, 403):
                    raise WebDAVError(
                        f"上传鉴权失败 {remote}: HTTP {response.status_code}"
                    )
                last_error = f"HTTP {response.status_code}: {response.text[:200]}"
                if response.status_code < 500 and response.status_code != 429:
                    break
            except requests.RequestException as exc:
                last_error = str(exc)
            if attempt < 2:
                time.sleep(1.5 * (attempt + 1))
        raise WebDAVError(f"上传失败 {local} -> {remote}: {last_error}")

    def upload_directory(
        self,
        local_dir: str | Path,
        remote_dir: str,
        overwrite: bool = True,
        max_workers: int | None = None,
    ) -> dict[str, Any]:
        local_root = Path(local_dir).expanduser().resolve()
        if not local_root.is_dir():
            raise NotADirectoryError(f"本地目录不存在: {local_root}")
        remote_root = _clean_remote(remote_dir)

        files = sorted(path for path in local_root.rglob("*") if path.is_file())
        if not files:
            return {
                "ok": True,
                "local_dir": str(local_root),
                "remote_dir": remote_root,
                "total": 0,
                "uploaded": [],
                "skipped": [],
                "failed": [],
                "total_bytes": 0,
            }

        if remote_root:
            self.ensure_dir(remote_root)

        workers = max(1, max_workers or 4)
        thread_state = threading.local()

        def get_client() -> WebDAVClient:
            client = getattr(thread_state, "client", None)
            if client is None:
                client = self.clone()
                thread_state.client = client
            return client

        def upload_one(local: Path) -> dict[str, Any]:
            relative = local.relative_to(local_root).as_posix()
            remote = posixpath.join(remote_root, relative) if remote_root else relative
            result = get_client().upload_file(local, remote, overwrite=overwrite, skip_existing=None)
            result["relative"] = relative
            return result

        uploaded: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []
        total_bytes = 0

        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = {executor.submit(upload_one, path): path for path in files}
            for future in as_completed(futures):
                path = futures[future]
                try:
                    result = future.result()
                except Exception as exc:
                    failed.append(
                        {"path": str(path), "relative": path.relative_to(local_root).as_posix(), "error": str(exc)}
                    )
                    continue
                if result.get("skipped"):
                    skipped.append(
                        {"relative": result["relative"], "remote": result["remote"], "reason": result.get("reason")}
                    )
                else:
                    total_bytes += int(result.get("size") or 0)
                    uploaded.append({"relative": result["relative"], "remote": result["remote"], "size": result.get("size")})

        return {
            "ok": not failed,
            "local_dir": str(local_root),
            "remote_dir": remote_root,
            "total": len(files),
            "uploaded": uploaded,
            "skipped": skipped,
            "failed": failed,
            "total_bytes": total_bytes,
        }
