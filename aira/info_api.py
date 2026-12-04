from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

import requests

from aira.config import Settings
from aira.passwords import PASSWORD_KEY_RE, hints_from_mapping

_CACHE: dict[tuple[str, str], dict[str, Any]] = {}
_CACHE_LIMIT = 128

RECORD_LIST_KEYS = (
    "records",
    "items",
    "list",
    "rows",
    "data",
    "result",
    "results",
    "payload",
)
META_KEYS = {
    "code",
    "status",
    "success",
    "msg",
    "message",
    "total",
    "count",
    "page",
    "pages",
    "timestamp",
    "time",
}
INSTRUCTION_KEY_RE = re.compile(
    r"(说明|教程|备注|注意|提示|描述|步骤|流程|指南|内容|详情|"
    r"ai|instruction|note|remark|desc|description|hint|guide|content|answer)",
    re.IGNORECASE,
)
INSTRUCTION_VALUE_WORDS = ("解压", "密码", "分卷", "改名", "重命名", "提取", "压缩包")


class InfoAPIError(RuntimeError):
    pass


def _cache_set(key: tuple[str, str], value: dict[str, Any]) -> None:
    if len(_CACHE) >= _CACHE_LIMIT:
        _CACHE.clear()
    _CACHE[key] = value


def _request_url(url: str, name: str) -> str:
    if "{name}" in url:
        return url.replace("{name}", quote(name, safe=""))
    parts = urlsplit(url)
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key != "name"
    ]
    query.append(("name", name))
    return urlunsplit(
        (
            parts.scheme,
            parts.netloc,
            parts.path,
            urlencode(query, doseq=True),
            parts.fragment,
        )
    )


def query_unpack_info(settings: Settings, directory_name: str = "") -> dict[str, Any]:
    url = settings.unpack_info_api_url.strip()
    if not url:
        return {
            "ok": False,
            "configured": False,
            "error": "未配置 UNPACK_INFO_API_URL，无法查询解压信息。",
        }

    name = (directory_name or "").strip()
    if "/" in name or "\\" in name:
        name = Path(name.rstrip("/\\")).name
    if not name:
        name = settings.workdir_path.name
    cache_key = (url, name)
    if cache_key in _CACHE:
        return dict(_CACHE[cache_key])

    headers = {
        "Accept": "application/json, text/plain, */*",
        "User-Agent": "AIResourceAgent/0.1",
    }

    request_url = _request_url(url, name)
    try:
        response = requests.get(
            request_url,
            headers=headers,
            timeout=settings.unpack_info_api_timeout,
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        result = {
            "ok": False,
            "configured": True,
            "directory_name": name,
            "request_url": request_url,
            "error": f"解压信息接口请求失败: {type(exc).__name__}: {exc}",
        }
        _cache_set(cache_key, result)
        return result

    text = _decode_response(response)
    try:
        data: Any = json.loads(text)
    except json.JSONDecodeError:
        data = {"raw_text": text[:20000]}

    result = {
        "ok": True,
        "configured": True,
        "directory_name": name,
        "request_url": request_url,
        "status_code": response.status_code,
        "content_type": response.headers.get("Content-Type", ""),
        "data": data,
        "password_hints": hints_from_mapping(data),
    }
    _cache_set(cache_key, result)
    return result


def _decode_response(response: requests.Response) -> str:
    raw = response.content
    candidates: list[str] = []
    encoding = response.encoding
    if encoding and encoding.lower() not in {"iso-8859-1", "latin-1"}:
        candidates.append(encoding)
    candidates.extend(["utf-8-sig", "gb18030", "gbk", "latin-1"])
    for candidate in candidates:
        try:
            return raw.decode(candidate)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", "replace")


def _dict_records(value: Any) -> list[dict]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _find_record_list(data: Any) -> list[dict] | None:
    if isinstance(data, list):
        records = _dict_records(data)
        if records:
            return records
        for item in data:
            if isinstance(item, (list, dict)):
                found = _find_record_list(item)
                if found:
                    return found
        return None
    if isinstance(data, dict):
        for key in RECORD_LIST_KEYS:
            if key not in data:
                continue
            value = data[key]
            records = _dict_records(value)
            if records:
                return records
            if isinstance(value, (list, dict)):
                found = _find_record_list(value)
                if found:
                    return found
        for value in data.values():
            if isinstance(value, (list, dict)):
                found = _find_record_list(value)
                if found:
                    return found
    return None


def _recordish(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    for key, item in value.items():
        if str(key).lower() in META_KEYS:
            continue
        if isinstance(item, (str, int, float, bool)):
            return True
    return False


def _find_single_record(data: Any) -> dict | None:
    if isinstance(data, dict):
        for key in RECORD_LIST_KEYS:
            value = data.get(key)
            if isinstance(value, dict) and _recordish(value):
                return value
        if _recordish(data):
            return data
        for value in data.values():
            if isinstance(value, dict):
                found = _find_single_record(value)
                if found:
                    return found
    return None


def extract_records(data: Any) -> list[dict]:
    if isinstance(data, dict) and _recordish(data):
        return [data]
    records = _find_record_list(data)
    if records:
        return records
    single = _find_single_record(data)
    return [single] if single else []


def _flatten_record(record: dict, max_fields: int = 80) -> dict[str, str]:
    fields: dict[str, str] = {}

    def walk(value: Any, prefix: str, depth: int) -> None:
        if len(fields) >= max_fields:
            return
        if depth > 4:
            text = _stringify(value)
            if text:
                fields[prefix or "value"] = text[:2000]
            return
        if isinstance(value, dict):
            for key, item in value.items():
                walk(item, f"{prefix}.{key}" if prefix else str(key), depth + 1)
        elif isinstance(value, (list, tuple)):
            if all(not isinstance(item, (dict, list, tuple)) for item in value):
                text = "；".join(_stringify(item) for item in value if _stringify(item))
                if text:
                    fields[prefix or "value"] = text[:2000]
            else:
                for index, item in enumerate(value[:20]):
                    walk(item, f"{prefix}[{index}]" if prefix else f"[{index}]", depth + 1)
        else:
            text = _stringify(value)
            if text:
                fields[prefix or "value"] = text[:2000]

    walk(record, "", 0)
    return fields


def _stringify(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list, tuple)):
        try:
            return json.dumps(value, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            return str(value)
    text = str(value).strip()
    return "" if text.lower() in {"none", "null"} else text


def _instruction_fields(fields: dict[str, str]) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []
    for key, value in fields.items():
        text = value.strip()
        if not text:
            continue
        if PASSWORD_KEY_RE.search(key) and len(text) <= 80:
            continue
        key_hit = INSTRUCTION_KEY_RE.search(key) is not None
        value_hit = len(text) >= 12 and any(word in text for word in INSTRUCTION_VALUE_WORDS)
        if key_hit or value_hit:
            results.append({"field": key, "text": text[:3000]})
    return results


def _normalize_info(info: dict[str, Any]) -> dict[str, Any]:
    data = info.get("data")
    records = extract_records(data)
    normalized_records: list[dict[str, Any]] = []
    instructions: list[dict[str, Any]] = []
    password_hints: list[str] = []

    def add_hint(value: str) -> None:
        value = (value or "").strip()
        if value and value not in password_hints:
            password_hints.append(value)

    for hint in info.get("password_hints") or []:
        add_hint(str(hint))

    for index, record in enumerate(records[:50], 1):
        fields = _flatten_record(record)
        record_hints = hints_from_mapping(record)
        for hint in record_hints:
            add_hint(hint)
        normalized_records.append(
            {
                "index": index,
                "fields": fields,
                "password_hints": record_hints,
            }
        )
        for item in _instruction_fields(fields):
            instructions.append(
                {"record": index, "field": item["field"], "text": item["text"]}
            )

    payload: dict[str, Any] = {
        "ok": info.get("ok", True),
        "configured": info.get("configured", True),
        "directory_name": info.get("directory_name"),
        "request_url": info.get("request_url"),
        "status_code": info.get("status_code"),
        "content_type": info.get("content_type"),
        "record_count": len(records),
        "records": normalized_records,
        "instructions": instructions[:100],
        "password_hints": password_hints[:50],
    }
    if info.get("error"):
        payload["error"] = info["error"]
    if len(records) > 50:
        payload["records_truncated"] = True
    if len(instructions) > 100:
        payload["instructions_truncated"] = True

    if not records:
        if isinstance(data, dict) and data.get("raw_text"):
            payload["raw"] = str(data["raw_text"])[:20000]
        elif data is not None:
            try:
                payload["raw"] = json.dumps(data, ensure_ascii=False, default=str)[:20000]
            except (TypeError, ValueError):
                payload["raw"] = str(data)[:20000]
    return payload


def compact_info(info: dict[str, Any], max_chars: int = 30000) -> dict[str, Any]:
    payload = _normalize_info(info)
    text = json.dumps(payload, ensure_ascii=False, default=str)
    if len(text) <= max_chars:
        return payload

    for record in payload.get("records") or []:
        fields = record.get("fields") or {}
        record["fields"] = {
            key: (value[:400] + "…" if len(value) > 400 else value)
            for key, value in fields.items()
        }
    for item in payload.get("instructions") or []:
        if len(item.get("text") or "") > 800:
            item["text"] = item["text"][:800] + "…"
    payload["truncated"] = True
    if len(json.dumps(payload, ensure_ascii=False, default=str)) <= max_chars:
        return payload

    while payload.get("records") and len(
        json.dumps(payload, ensure_ascii=False, default=str)
    ) > max_chars:
        payload["records"].pop()
        payload["records_truncated"] = True
    kept = {record["index"] for record in payload.get("records") or []}
    payload["instructions"] = [
        item for item in payload.get("instructions") or [] if item.get("record") in kept
    ]
    while payload.get("instructions") and len(
        json.dumps(payload, ensure_ascii=False, default=str)
    ) > max_chars:
        payload["instructions"].pop()
        payload["instructions_truncated"] = True

    if len(json.dumps(payload, ensure_ascii=False, default=str)) > max_chars:
        return {
            "ok": payload.get("ok"),
            "configured": payload.get("configured"),
            "directory_name": payload.get("directory_name"),
            "request_url": payload.get("request_url"),
            "record_count": payload.get("record_count"),
            "password_hints": payload.get("password_hints"),
            "records_truncated": True,
            "truncated": True,
            "note": "接口返回内容过大，已省略部分字段；密码线索已保留。",
        }
    return payload
