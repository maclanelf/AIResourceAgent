from __future__ import annotations

from pathlib import Path
from typing import Callable

from aira.config import Settings
from aira.llm import build_llm
from aira.prompts import CLEANUP_PROMPT, UNPACK_PROMPT, UPLOAD_PROMPT
from aira.tools.archive_tools import make_unpack_tools
from aira.tools.cleanup_tools import make_cleanup_tools
from aira.tools.webdav_tools import make_upload_tools
from langchain.agents import create_agent


def build_unpack_agent(
    settings: Settings,
    require_key: bool = True,
    progress: Callable[[str], None] | None = None,
    locked_root: Path | None = None,
    resource_name: str = "",
):
    llm = build_llm(settings, require_key=require_key)
    tools = make_unpack_tools(settings, progress=progress, locked_root=locked_root, resource_name=resource_name)
    prompt = UNPACK_PROMPT.format(workdir=settings.workdir_path)
    return create_agent(llm, tools, system_prompt=prompt, name="unpack_agent")


def build_upload_agent(settings: Settings, require_key: bool = True):
    llm = build_llm(settings, require_key=require_key)
    tools = make_upload_tools(settings)
    return create_agent(llm, tools, system_prompt=UPLOAD_PROMPT, name="upload_agent")


def build_cleanup_agent(
    settings: Settings,
    require_key: bool = True,
    locked_root: str | None = None,
):
    llm = build_llm(settings, require_key=require_key)
    tools = make_cleanup_tools(settings, locked_root=locked_root)
    prompt = CLEANUP_PROMPT.format(workdir=settings.workdir_path)
    return create_agent(llm, tools, system_prompt=prompt, name="cleanup_agent")
