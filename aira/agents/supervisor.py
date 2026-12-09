from __future__ import annotations

from aira.agents.runtime import summarize_worker_result
from aira.agents.worker import build_cleanup_agent, build_unpack_agent, build_upload_agent
from aira.config import Settings, get_settings
from aira.llm import build_llm
from aira.prompts import SUPERVISOR_PROMPT
from aira.tools.archive_tools import make_archive_tools
from langchain.agents import create_agent
from langchain_core.tools import tool


def make_delegate_tools(settings: Settings, require_key: bool = True) -> list:
    agents: dict[str, object] = {}

    def get_unpack():
        if "unpack" not in agents:
            agents["unpack"] = build_unpack_agent(settings, require_key=require_key)
        return agents["unpack"]

    def get_upload():
        if "upload" not in agents:
            agents["upload"] = build_upload_agent(settings, require_key=require_key)
        return agents["upload"]

    def get_cleanup():
        if "cleanup" not in agents:
            agents["cleanup"] = build_cleanup_agent(settings, require_key=require_key)
        return agents["cleanup"]

    @tool
    def delegate_to_unpack_agent(instruction: str) -> str:
        """把解压任务委派给「解压专家」子 Agent。
        instruction 必须自包含：压缩包绝对路径或工作目录相对路径、输出目录（可选）、
        密码提示（可选）、是否需要递归解压。子 Agent 会扫描、检查并解压，返回结果摘要。"""
        agent = get_unpack()
        result = agent.invoke(
            {"messages": [("user", instruction)]},
            config={"recursion_limit": 80},
        )
        return summarize_worker_result(result)

    @tool
    def delegate_to_upload_agent(instruction: str) -> str:
        """把上传任务委派给「WebDAV 上传专家」子 Agent。
        instruction 必须自包含：本地文件或目录路径、远端目录（相对于 WEBDAV_ROOT）、
        是否需要覆盖。子 Agent 会检查连接、创建目录并上传，返回结果摘要。"""
        agent = get_upload()
        result = agent.invoke(
            {"messages": [("user", instruction)]},
            config={"recursion_limit": 80},
        )
        return summarize_worker_result(result)

    @tool
    def delegate_to_cleanup_agent(instruction: str) -> str:
        """把资源目录清理任务委派给「资源清理专家」子 Agent。
        instruction 必须包含已完成解压的本地资源目录路径及清理范围。
        子 Agent 会先扫描候选杂乱文件，只清理明确无关的文件并汇报结果。"""
        agent = get_cleanup()
        result = agent.invoke(
            {"messages": [("user", instruction)]},
            config={"recursion_limit": 80},
        )
        return summarize_worker_result(result)

    return [delegate_to_unpack_agent, delegate_to_upload_agent, delegate_to_cleanup_agent]


def build_supervisor(settings: Settings | None = None, require_key: bool = True, checkpointer=None):
    settings = settings or get_settings()
    llm = build_llm(settings, require_key=require_key)
    tools = make_delegate_tools(settings, require_key=require_key)
    inspection_tools = [
        item
        for item in make_archive_tools(settings)
        if item.name in ("find_archives", "list_files")
    ]
    tools = tools + inspection_tools
    prompt = SUPERVISOR_PROMPT.format(
        workdir=settings.workdir_path,
        webdav_ready="已配置" if settings.webdav_ready else "未配置",
    )
    return create_agent(
        llm,
        tools,
        system_prompt=prompt,
        checkpointer=checkpointer,
        name="resource_supervisor",
    )
