"""把本会话计划写成版本化 Markdown，并持久化审批快照。"""

from __future__ import annotations

import re
import uuid
from pathlib import Path

from ...config import ROOT_DIR
from .base import BaseTool

_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
_REVISION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,100}$")

PLAN_BLOCKED_TOOLS = frozenset({
    "write_file",
    "run_command",
    "run_python_script",
})

PLAN_MODE_PROMPT = (
    "\n\n## 规划模式\n"
    "你当前处于规划模式。本轮只能调研并提交计划，不能改数据文件、不能跑命令或脚本、不能委派。\n"
    "用户用命令式口吻要求立刻执行时，仍然只完善计划。命令式口吻不能结束规划。\n"
    "计划必须能直接交给下一轮执行，写清：目标、明确不做的事、要用的数据和技能、有序步骤、验收标准。"
    "执行轮不再重新做设计决定。\n"
    "调研完成后调用 propose_plan 提交计划，然后停止。\n"
)

READ_ONLY_MODE_PROMPT = (
    "\n\n## 只读调研模式\n"
    "你当前只负责为群聊规划提供调研结论。只能读取、检索和分析已有资料，"
    "不能改文件、执行命令或脚本、委派 Subagent，也不能提交最终计划。"
    "请给出可直接用于规划的事实、数据缺口、建议步骤和验收要点。\n"
)


def plan_relpath(session_id: str, revision_id: str | None = None) -> str:
    """返回会话计划路径；新计划使用版本目录，省略版本时保留旧路径语义。"""
    if not _SESSION_ID_RE.match(session_id or ""):
        raise ValueError("invalid session id")
    if revision_id is not None:
        if not _REVISION_ID_RE.match(revision_id or ""):
            raise ValueError("invalid plan revision id")
        return f"data/plans/{session_id}/{revision_id}.md"
    return f"data/plans/{session_id}.md"


def plan_file_path(session_id: str, revision_id: str | None = None) -> Path:
    """解析并校验计划文件的绝对路径。"""
    path = (ROOT_DIR / plan_relpath(session_id, revision_id)).resolve()
    plans_dir = (ROOT_DIR / "data" / "plans").resolve()
    session_dir = (plans_dir / session_id).resolve()
    if path.parent not in {plans_dir, session_dir}:
        raise ValueError("invalid plan path")
    return path


def approve_plan_message(plan: dict) -> str:
    """批准后显示的简短用户消息；完整快照在上下文准备阶段注入。"""
    version = plan.get("version")
    plan_id = str(plan.get("id") or "")
    label = f"v{version}" if version else plan_id[:8]
    return (
        f"已批准计划 {label}，按本轮注入的不可变计划快照执行。"
        "计划里没写的内容不要做。"
    )


class ProposePlanTool(BaseTool):
    name = "propose_plan"
    description = (
        "提交本会话的执行计划并结束规划。"
        "plan 必须包含目标、不做的事、数据和技能、有序步骤、验收标准。"
        "调用后不要再调用其他工具。"
    )
    risk_level = 1

    def __init__(
        self,
        session_id: str,
        *,
        storage=None,
        run_task_id: str | None = None,
        source_user_message_id: str | None = None,
    ):
        self.session_id = session_id
        self.storage = storage
        self.run_task_id = run_task_id
        self.source_user_message_id = source_user_message_id

    @property
    def schema(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": {
                "type": "object",
                "properties": {
                    "overview": {
                        "type": "string",
                        "description": "一两句话说明这份计划要完成什么",
                    },
                    "plan": {
                        "type": "string",
                        "description": "完整 Markdown 计划：目标、不做的事、数据和技能、有序步骤、验收标准",
                    },
                },
                "required": ["overview", "plan"],
            },
        }

    async def run(self, overview: str = "", plan: str = "") -> str:
        overview = str(overview or "").strip()
        body = str(plan or "").strip()
        if not overview or not body:
            return "错误: overview 和 plan 都不能为空"
        if not body.startswith("#"):
            body = f"# {overview}\n\n{body}"
        revision_id = self.run_task_id or uuid.uuid4().hex
        try:
            path = plan_file_path(self.session_id, revision_id)
            rel = plan_relpath(self.session_id, revision_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8")
            if self.storage is None:
                raise RuntimeError("plan storage is unavailable")
            saved = await self.storage.save_plan(
                session_id=self.session_id,
                plan_kind="single",
                overview=overview,
                steps=[],
                markdown=body,
                markdown_path=rel,
                run_task_id=self.run_task_id,
                source_user_message_id=self.source_user_message_id,
            )
        except Exception as e:  # noqa: BLE001
            try:
                path.unlink(missing_ok=True)
            except (OSError, UnboundLocalError):
                pass
            return f"错误: {e}"
        return (
            f"已写入计划: {rel}\n"
            f"plan_id={saved['id']}\n"
            f"version={saved['version']}\n"
            "plan_kind=single"
        )
