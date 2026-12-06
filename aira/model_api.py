from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import requests


class ModelListError(RuntimeError):
    pass


def fetch_available_models(
    base_url: str,
    api_key: str,
    timeout: float = 15.0,
) -> list[str]:
    base = (base_url or "").strip().rstrip("/")
    key = (api_key or "").strip()
    if not base:
        raise ModelListError("Base URL 不能为空")
    if not key:
        raise ModelListError("API Key 不能为空")

    # Users may paste either the API root or a chat/completions URL copied
    # from provider documentation. Model discovery always targets /models.
    parsed = urlsplit(base)
    path = parsed.path.rstrip("/")
    query = parsed.query
    fragment = parsed.fragment
    for suffix in ("/chat/completions", "/completions", "/responses"):
        if path.lower().endswith(suffix):
            path = path[: -len(suffix)].rstrip("/")
            break
    normalized_base = urlunsplit((parsed.scheme, parsed.netloc, path, query, fragment)).rstrip("/")
    if normalized_base.lower().endswith("/v1"):
        urls = [normalized_base + "/models"]
    else:
        urls = [normalized_base + "/v1/models", normalized_base + "/models"]

    headers = {
        "Authorization": f"Bearer {key}",
        "Accept": "application/json",
        "User-Agent": "AIResourceAgent/0.1",
    }

    last_error = ""
    for url in urls:
        try:
            response = requests.get(url, headers=headers, timeout=timeout)
        except requests.RequestException as exc:
            last_error = f"{url}: {exc}"
            continue
        if response.status_code == 404 and len(urls) > 1:
            last_error = f"{url}: HTTP 404"
            continue
        if response.status_code >= 400:
            last_error = f"{url}: HTTP {response.status_code} {response.text[:200]}"
            continue
        try:
            payload = response.json()
        except json.JSONDecodeError:
            last_error = f"{url}: 返回不是 JSON"
            continue
        models = _extract_model_ids(payload)
        if models:
            return models
        last_error = f"{url}: 返回中没有模型列表"

    raise ModelListError(last_error or "无法获取模型列表")


def _extract_model_ids(payload: Any) -> list[str]:
    items: Any = payload
    if isinstance(payload, dict):
        for key in ("data", "models", "items", "result"):
            value = payload.get(key)
            if isinstance(value, (list, dict)):
                items = value
                break
    if isinstance(items, dict):
        items = list(items.values())

    models: list[str] = []
    if not isinstance(items, list):
        return models
    for item in items:
        if isinstance(item, str):
            model_id = item.strip()
        elif isinstance(item, dict):
            model_id = str(
                item.get("id")
                or item.get("model")
                or item.get("name")
                or item.get("model_name")
                or ""
            ).strip()
        else:
            continue
        if model_id and model_id not in models:
            models.append(model_id)
    return models
