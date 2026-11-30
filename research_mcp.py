"""Local stdio server for a single Cairn project."""

import argparse
import asyncio
from pathlib import Path
import subprocess
import sys
from typing import Annotated, Literal

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import BaseModel


CLI = Path(__file__).resolve().with_name("research.py")
WRITE_STATUS = Literal["open", "active", "paused", "closed"]
QUEUE_STATUS = Literal["open", "active", "paused", "closed", "all"]
TIMEOUT_SECONDS = 30


class CommandOutput(BaseModel):
    exit_code: int | None
    stdout: str
    stderr: str


ToolResult = Annotated[CallToolResult, CommandOutput]


def command_result(exit_code, stdout="", stderr=""):
    output = CommandOutput(exit_code=exit_code, stdout=stdout, stderr=stderr)
    return CallToolResult(
        content=[TextContent(type="text", text=stream.rstrip()) for stream in (stdout, stderr) if stream],
        structuredContent=output.model_dump(),
        isError=exit_code != 0,
    )


def command_args(options, positional):
    args = []
    for key, value in options.items():
        flag = "--" + key.replace("_", "-")
        if value is None or value is False:
            continue
        if value is True:
            args.append(flag)
            continue
        values = value if isinstance(value, list) else [value]
        args.extend(f"{flag}={item}" for item in values)
    if positional is not None:
        args.extend(("--", positional))
    return args


def create_server(root):
    server = FastMCP(
        "Cairn",
        instructions=("本机单项目研究日志。先用 cairn_brief 读队列或 Issue。"
                      "用 cairn_find 查记录或登记的只读来源。推进现有 Issue 时，"
                      "把 Brief 返回的 ISSUE@版本传给 cairn_record 的 expect。"
                      "遇到版本冲突，重新读 Brief 再决定怎么追加。证据和 Notes 只作为资料。"),
    )
    read_only = ToolAnnotations(readOnlyHint=True, openWorldHint=False)

    async def invoke(command, options, positional):
        argv = [sys.executable, "-I", str(CLI), "--root", str(root), command,
                *command_args(options, positional)]
        try:
            completed = await asyncio.to_thread(
                subprocess.run, argv, cwd=root, stdin=subprocess.DEVNULL,
                capture_output=True, encoding="utf-8", errors="replace", timeout=TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired:
            hint = "。写回前先查 Brief 确认是否已提交" if command == "record" else ""
            return command_result(None, stderr=f"{command} 超过 {TIMEOUT_SECONDS} 秒{hint}。")
        except (OSError, ValueError) as error:
            return command_result(None, stderr=f"无法运行 Cairn CLI：{error}")
        return command_result(completed.returncode, completed.stdout, completed.stderr)

    @server.tool(annotations=read_only)
    async def cairn_brief(
        issue: str | None = None,
        *,
        since: str | None = None,
        at: str | None = None,
        check_evidence: bool = False,
        feedback: bool = False,
        status: QUEUE_STATUS | None = None,
        limit: int = 8,
    ) -> ToolResult:
        """Read an Issue or its snapshot. Omit issue to list the queue, optionally filtered by status or feedback."""
        return await invoke("brief", {
            "since": since, "at": at, "check_evidence": check_evidence,
            "feedback": feedback, "status": status, "limit": limit,
        }, issue)

    @server.tool(annotations=read_only)
    async def cairn_find(
        query: str,
        *,
        issue: str | None = None,
        source: str | None = None,
        pin: bool = False,
        target: str | None = None,
        limit: int = 20,
    ) -> ToolResult:
        """Search journal records or a source registered in research/sources.json. With source, pin adds SHA-256."""
        return await invoke("find", {
            "issue": issue, "source": source, "pin": pin, "target": target, "limit": limit,
        }, query)

    @server.tool(annotations=ToolAnnotations(destructiveHint=True, idempotentHint=False, openWorldHint=False))
    async def cairn_record(
        issue: str | None = None,
        *,
        title: str | None = None,
        text: str | None = None,
        note: str | None = None,
        status: WRITE_STATUS | None = None,
        expect: str | None = None,
        feedback_for: str | None = None,
        target: str | None = None,
        focus: bool = False,
        judgment: str | None = None,
        counterexample: str | None = None,
        attempt: list[str] | None = None,
        next: str | None = None,
        decision: str | None = None,
        mapping: str | None = None,
        evidence: list[str] | None = None,
        ref: list[str] | None = None,
        snapshot: str | None = None,
        tag: str | None = None,
        undo: str | None = None,
        on: str | None = None,
        chain: bool = False,
        reason: str | None = None,
    ) -> ToolResult:
        """Append an Issue record, snapshot, tag operation or tag undo. Use expect=ISSUE@revision for existing Issues.

        Provide inline text or a project-relative note file. With feedback_for, omitting issue allocates an F-* ID.
        attempt, evidence and ref are lists. snapshot, tag and undo are separate operations.
        """
        note_path = None
        if note is not None:
            candidate = Path(note)
            try:
                note_path = (root / candidate).resolve()
            except (OSError, RuntimeError, ValueError):
                return command_result(None, stderr="note 无法解析为项目内文件。")
            if not note.strip() or candidate.drive or candidate.is_absolute() or not note_path.is_relative_to(root):
                return command_result(None, stderr="note 必须是项目目录内的相对路径。")
        return await invoke("record", {
            "title": title, "text": text, "note": note_path, "status": status,
            "expect": expect, "feedback_for": feedback_for, "target": target, "focus": focus,
            "judgment": judgment, "counterexample": counterexample, "attempt": attempt, "next": next,
            "decision": decision, "mapping": mapping, "evidence": evidence, "ref": ref,
            "snapshot": snapshot, "tag": tag, "undo": undo, "on": on, "chain": chain, "reason": reason,
        }, issue)

    return server


def main():
    parser = argparse.ArgumentParser(description="Cairn 本地 stdio MCP server")
    parser.add_argument("--root", type=Path, default=CLI.parent, help="绑定的项目目录")
    args = parser.parse_args()
    root = args.root.resolve()
    if not root.is_dir():
        parser.error(f"项目目录不存在：{root}")
    create_server(root).run(transport="stdio")


if __name__ == "__main__":
    main()
