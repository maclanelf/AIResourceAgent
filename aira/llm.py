from __future__ import annotations

from langchain_openai import ChatOpenAI

from aira.config import Settings, get_settings


class LLMNotConfiguredError(RuntimeError):
    pass


def build_llm(settings: Settings | None = None, require_key: bool = True) -> ChatOpenAI:
    settings = settings or get_settings()
    api_key = settings.openai_api_key.strip()
    if not api_key:
        if require_key:
            raise LLMNotConfiguredError(
                "未配置 LLM。请在项目根目录 .env 中设置 OPENAI_API_KEY，"
                "并可按需设置 OPENAI_BASE_URL 与 MODEL。"
            )
        api_key = "sk-offline-selftest"

    return ChatOpenAI(
        model=settings.model,
        api_key=api_key,
        base_url=settings.openai_base_url,
        temperature=0,
        timeout=settings.llm_timeout,
        max_retries=settings.llm_max_retries,
    )
