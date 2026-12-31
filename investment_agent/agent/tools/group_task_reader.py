"""Read-only access to completed task outputs in the current group session."""

from __future__ import annotations

import json
from typing import Any

from .base import BaseTool
from .result_formatter import format_tool_result


GROUP_TASK_READER_NAME = "group_task_reader"


class GroupTaskReaderTool(BaseTool):
    """Read group task results without crossing the current group session."""

    name = GROUP_TASK_READER_NAME
    description = (
        "读取当前群聊会话中已完成的成员任务和完整结果。"
        "只能访问本次群聊会话，不能读取其他会话或其他群的任务。"
    )
    risk_level = 0
    trim_max_chars = 60_000
    capability_tags = ("group_task_history", "read_only")

    def __init__(
        self,
        *,
        storage: Any = None,
        session_id: str = "",
        current_task_id: str | None = None,
    ):
        self.storage = storage
        self.session_id = str(session_id or "").strip()
        self.current_task_id = str(current_task_id or "").strip() or None

    @property
    def schema(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["list", "read"],
                        "description": (
                            "list=列出当前群聊已完成的成员任务；"
                            "read=读取指定任务的完整结果"
                        ),
                    },
                    "task_id": {
                        "type": "string",
                        "description": "action=read 时必填，任务 ID",
                    },
                    "offset": {
                        "type": "integer",
                        "minimum": 0,
                        "description": "读取起始字符偏移，默认 0",
                    },
                    "max_chars": {
                        "type": "integer",
                        "minimum": 1000,
                        "maximum": 50000,
                        "description": "单次最多读取字符数，默认 12000",
                    },
                },
                "required": ["action"],
            },
        }

    async def _member_name(self, agent_id: str) -> str:
        if self.storage is None or not agent_id:
            return agent_id
        try:
            row = await self.storage.get_agent_config(agent_id)
        except Exception:  # noqa: BLE001
            return agent_id
        return str((row or {}).get("name") or agent_id)

    async def _list_done_tasks(self) -> list[dict]:
        tasks = await self.storage.list_session_group_tasks(self.session_id)
        return [
            task
            for task in tasks
            if task.get("status") == "done"
            and str(task.get("id") or "") != self.current_task_id
        ]

    async def run(
        self,
        action: str = "list",
        task_id: str | None = None,
        offset: int = 0,
        max_chars: int = 12_000,
    ) -> str:
        if self.storage is None or not self.session_id:
            return "错误: group_task_reader 缺少当前群聊上下文"

        action = str(action or "").strip().lower()
        if action == "list":
            tasks = await self._list_done_tasks()
            items = []
            for task in tasks:
                member_id = str(task.get("assignee_agent_id") or "")
                text = str(task.get("result_text") or "")
                items.append(
                    {
                        "task_id": task.get("id"),
                        "title": task.get("title"),
                        "member_id": member_id,
                        "member_name": await self._member_name(member_id),
                        "round_no": task.get("round_no"),
                        "status": task.get("status"),
                        "result_chars": len(text),
                        "created_at": task.get("created_at"),
                        "finished_at": task.get("finished_at"),
                    }
                )
            return format_tool_result(
                self.name,
                json.dumps(items, ensure_ascii=False, indent=2),
                action="list",
                session_id=self.session_id,
                count=len(items),
                complete=True,
            )

        if action != "read":
            return "错误: action 只能是 list 或 read"

        task_id = str(task_id or "").strip()
        if not task_id:
            return "错误: action=read 时必须提供 task_id"
        task = await self.storage.get_group_task(task_id)
        if not task:
            return f"错误: 当前群聊中不存在任务 {task_id}"
        if str(task.get("session_id") or "") != self.session_id:
            return f"错误: 任务 {task_id} 不属于当前群聊会话"
        if task.get("status") != "done":
            return (
                f"错误: 任务 {task_id} 当前状态为 {task.get('status') or 'unknown'}，"
                "只能读取已完成任务"
            )

        text = str(task.get("result_text") or "")
        if not text:
            return f"错误: 任务 {task_id} 没有可读取的结果文本"

        offset = max(0, int(offset or 0))
        max_chars = min(50_000, max(1_000, int(max_chars or 12_000)))
        if offset >= len(text):
            offset = len(text)
        end = min(len(text), offset + max_chars)
        chunk = text[offset:end]
        next_offset = end if end < len(text) else None
        member_id = str(task.get("assignee_agent_id") or "")
        header = "\n".join(
            [
                f"task_id: {task.get('id')}",
                f"title: {task.get('title') or ''}",
                f"member_id: {member_id}",
                f"member_name: {await self._member_name(member_id)}",
                f"round_no: {task.get('round_no')}",
                f"result_chars: {len(text)}",
                f"start_offset: {offset}",
                f"end_offset: {end}",
                f"next_offset: {next_offset if next_offset is not None else ''}",
            ]
        )
        body = f"{header}\n\n## 任务结果\n{chunk}"
        return format_tool_result(
            self.name,
            body,
            action="read",
            task_id=task_id,
            complete=next_offset is None,
            next_offset=next_offset,
        )


def register_group_runtime_tools(
    *,
    engine: Any,
    tool_names: Any,
    storage: Any,
    session_id: str,
    current_task_id: str | None,
) -> tuple[str, ...]:
    """Attach group-only tools whose handlers need the current group context."""
    names = {str(name) for name in (tool_names or ())}
    registered: list[str] = []
    if GROUP_TASK_READER_NAME in names:
        tool = GroupTaskReaderTool(
            storage=storage,
            session_id=session_id,
            current_task_id=current_task_id,
        )
        engine.register_tool(
            tool.schema,
            tool.run,
            risk_level=tool.risk_level,
        )
        registered.append(tool.name)
    return tuple(registered)
