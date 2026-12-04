from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from langchain_core.messages import AIMessage, ToolMessage
from langgraph.checkpoint.memory import MemorySaver

from aira import __version__
from aira.agents.runtime import message_text
from aira.agents.supervisor import build_supervisor, make_delegate_tools
from aira.config import Settings, get_settings
from aira.llm import LLMNotConfiguredError


def _settings_with_workdir(workdir: str | None) -> Settings:
    settings = get_settings()
    if workdir:
        settings = settings.model_copy(update={"workdir": Path(workdir)})
    settings.ensure_workdir()
    (settings.workdir_path / ".aira" / "reports").mkdir(parents=True, exist_ok=True)
    return settings


def _build(settings: Settings, checkpointer=None):
    try:
        return build_supervisor(settings, checkpointer=checkpointer), 0
    except LLMNotConfiguredError as exc:
        print(f"配置错误: {exc}")
        print("提示: 复制 .env.example 为 .env，并填写 OPENAI_API_KEY。")
        return None, 2
    except Exception as exc:
        print(f"Agent 初始化失败: {type(exc).__name__}: {exc}")
        return None, 1


def _short(text: str, limit: int = 400) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:limit] + "..."


def _stream_task(agent, task: str, config: dict, verbose: bool) -> str:
    final = ""
    for chunk in agent.stream(
        {"messages": [("user", task)]}, config=config, stream_mode="updates"
    ):
        for node, update in chunk.items():
            if not isinstance(update, dict):
                continue
            for message in update.get("messages") or []:
                if isinstance(message, AIMessage):
                    text = message_text(message).strip()
                    if message.tool_calls:
                        names = ", ".join(call.get("name", "?") for call in message.tool_calls)
                        print(f"  [{node}] 调用工具: {names}")
                    elif text:
                        final = text
                elif isinstance(message, ToolMessage) and verbose:
                    print(f"  [{node}] {message.name} 返回: {_short(message_text(message))}")
    return final


def cmd_run(args: argparse.Namespace) -> int:
    settings = _settings_with_workdir(args.workdir)
    agent, code = _build(settings)
    if agent is None:
        return code

    thread_id = args.thread or f"run-{int(time.time())}"
    config = {"configurable": {"thread_id": thread_id}, "recursion_limit": 120}
    print(f"任务: {args.task}\n")
    try:
        final = _stream_task(agent, args.task, config, args.verbose)
    except KeyboardInterrupt:
        print("\n已中断。")
        return 130
    except Exception as exc:
        print(f"\n执行失败: {type(exc).__name__}: {exc}")
        return 1

    print("\n最终结果:")
    print(final or "(模型没有给出最终文本，请加 --verbose 查看工具调用结果)")
    return 0


def cmd_chat(args: argparse.Namespace) -> int:
    settings = _settings_with_workdir(args.workdir)
    agent, code = _build(settings, checkpointer=MemorySaver())
    if agent is None:
        return code

    thread_id = args.thread or f"chat-{int(time.time())}"
    config = {"configurable": {"thread_id": thread_id}, "recursion_limit": 120}
    print("进入对话模式，输入 exit 退出。")
    while True:
        try:
            task = input("\n你> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not task:
            continue
        if task.lower() in {"exit", "quit", "q"} or task in {"退出", "结束"}:
            break
        try:
            final = _stream_task(agent, task, config, args.verbose)
        except KeyboardInterrupt:
            print("\n已中断当前任务。")
            continue
        except Exception as exc:
            print(f"\n执行失败: {type(exc).__name__}: {exc}")
            continue
        if final:
            print(f"\nAgent> {final}")
    return 0


def cmd_tools(args: argparse.Namespace) -> int:
    from aira.tools.archive_tools import make_archive_tools, make_unpack_tools
    from aira.tools.cleanup_tools import make_cleanup_tools
    from aira.tools.webdav_tools import make_upload_tools

    settings = get_settings()
    groups = [
        ("总管：委派工具", make_delegate_tools(settings)),
        (
            "总管：只读辅助工具",
            [item for item in make_archive_tools(settings) if item.name in ("find_archives", "list_files")],
        ),
        ("解压子 Agent", make_unpack_tools(settings)),
        ("清理子 Agent", make_cleanup_tools(settings)),
        ("上传子 Agent", make_upload_tools(settings)),
    ]
    for title, tools in groups:
        print(f"\n{title}:")
        for item in tools:
            description = (item.description or "").strip().splitlines()
            print(f"  - {item.name}: {description[0] if description else ''}")
    return 0


def cmd_selftest(args: argparse.Namespace) -> int:
    from aira.selftest import run_selftest

    return run_selftest()


def cmd_gui(args: argparse.Namespace) -> int:
    from aira.gui.app import main as gui_main

    gui_main()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="aira",
        description="LangGraph 智能资源 Agent：自动解压 + WebDAV 上传",
    )
    parser.add_argument("--version", action="version", version=f"aira {__version__}")
    subparsers = parser.add_subparsers(dest="command")

    run_parser = subparsers.add_parser("run", help="执行一次性自然语言任务")
    run_parser.add_argument("task", help="任务描述，例如：解压 downloads 下的压缩包并上传到 resources/2026")
    run_parser.add_argument("--workdir", default=None, help="覆盖工作目录")
    run_parser.add_argument("--thread", default="", help="会话线程 ID")
    run_parser.add_argument("--verbose", action="store_true", help="打印工具返回摘要")
    run_parser.set_defaults(func=cmd_run)

    chat_parser = subparsers.add_parser("chat", help="进入多轮对话模式")
    chat_parser.add_argument("--workdir", default=None, help="覆盖工作目录")
    chat_parser.add_argument("--thread", default="", help="会话线程 ID")
    chat_parser.add_argument("--verbose", action="store_true", help="打印工具返回摘要")
    chat_parser.set_defaults(func=cmd_chat)

    tools_parser = subparsers.add_parser("tools", help="列出所有可用工具")
    tools_parser.set_defaults(func=cmd_tools)

    selftest_parser = subparsers.add_parser("selftest", help="离线自测解压与 Agent 图编译")
    selftest_parser.set_defaults(func=cmd_selftest)

    gui_parser = subparsers.add_parser("gui", help="启动桌面窗口")
    gui_parser.set_defaults(func=cmd_gui)

    return parser


def _configure_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def main(argv: list[str] | None = None) -> int:
    _configure_stdout()
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 1
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
