from __future__ import annotations

import json
from typing import Any

from langchain_core.messages import BaseMessage, ToolMessage


def message_text(message: BaseMessage) -> str:
    content: Any = getattr(message, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                if block.get("type") == "text":
                    parts.append(str(block.get("text", "")))
                elif "text" in block:
                    parts.append(str(block["text"]))
        return "\n".join(part for part in parts if part)
    return str(content)


def summarize_worker_result(
    result: dict[str, Any],
    max_tool_results: int = 4,
    max_chars: int = 12000,
) -> str:
    messages = result.get("messages", [])
    final = message_text(messages[-1]) if messages else ""
    evidence: list[dict[str, Any]] = []
    for message in reversed(messages):
        if len(evidence) >= max_tool_results:
            break
        if isinstance(message, ToolMessage):
            text = message_text(message)
            if text.strip():
                evidence.append(
                    {"tool": getattr(message, "name", "tool"), "result": text[:2500]}
                )
    evidence.reverse()
    payload = {"agent_report": final, "tool_results": evidence}
    text = json.dumps(payload, ensure_ascii=False, default=str)
    if len(text) > max_chars:
        text = text[:max_chars] + "...[truncated]"
    return text
