from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

from aira.config import Settings


def resolve_local(settings: Settings, path: str, locked_root: Path | None = None) -> Path:
    text = (path or "").strip().strip('"').strip("'")
    expanded = Path(text if locked_root is not None else os.path.expandvars(text)).expanduser()
    if not expanded.is_absolute():
        expanded = (locked_root or settings.workdir_path) / expanded
    resolved = expanded.resolve()
    if locked_root is not None:
        batch_root = locked_root.expanduser().resolve()
        try:
            within_batch = os.path.commonpath((str(batch_root), str(resolved))) == str(batch_root)
        except ValueError:
            within_batch = False
        if not within_batch:
            raise ValueError(f"路径超出当前资源批次: {path}")
    return resolved


def to_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, default=str)


def error_payload(exc: Exception, **extra: Any) -> dict[str, Any]:
    payload = {"ok": False, "error": str(exc), "error_type": type(exc).__name__}
    payload.update(extra)
    return payload


def save_report(settings: Settings, kind: str, data: dict[str, Any]) -> str:
    report_dir = settings.workdir_path / ".aira" / "reports"
    report_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    source = data.get("archive") or data.get("local_dir") or data.get("local") or "report"
    stem = Path(str(source)).stem or "report"
    safe_stem = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff._-]+", "_", stem)[:60] or "report"
    path = report_dir / f"{stamp}-{kind}-{safe_stem}.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return str(path)


def compact_report(report: dict[str, Any], limit: int = 60, depth: int = 0) -> dict[str, Any]:
    data = dict(report)
    for key in ("files", "uploaded", "skipped", "failed", "names"):
        value = data.get(key)
        if isinstance(value, list) and len(value) > limit:
            data[key] = value[:limit]
            data[f"{key}_truncated"] = True
    nested = data.get("nested")
    if isinstance(nested, list):
        if depth >= 4:
            data["nested"] = []
            data["nested_truncated"] = True
        else:
            data["nested"] = [
                compact_report(item, limit=min(limit, 20), depth=depth + 1)
                for item in nested[:20]
            ]
            if len(nested) > 20:
                data["nested_truncated"] = True
    return data
