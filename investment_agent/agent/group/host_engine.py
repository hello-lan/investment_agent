"""主持人路由引擎（轮次化）。

主持人不是完整的 ReAct Agent，只做两件事：
1. 读取群时间线 + 当前轮次 → 用 `assign_task` / `ask_bot` 派发受控任务；
2. 或者用 `finish_discussion` 声明讨论结束，可附带最终答复。

同一轮被指派的成员并行独立作答，互相看不到对方输出；需要 B 基于 A 的结论时，
主持人必须通过 `include_task_ids` 显式引用已完成任务。

路由前主持人先按每位成员的职责描述给「用户问题 × 成员」的匹配度打分（0~1），
只有分数严格高于群聊配置的 `route_score_threshold` 才会真正派发；
全员不达标时由主持人不带工具地直接作答。

实现上是一次轻量 LLM 调用（不使用 BaseLoopEngine 的循环），
因此不会消耗步骤预算，也不会触发死循环检测。
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from ..llm.provider import ModelProvider, ToolChoiceUnsupportedError
from ..prompts import has_platform_prompt, platform_prompt_section
from .capabilities import (
    ExecutionRequirements,
    capability_error_text,
    capability_payload_json,
    capability_summary,
    inspect_capability_payload,
    validate_execution_requirements,
)
from .planning import (
    GroupPlan,
    compact_research_text,
    normalize_group_plan,
    parse_group_plan_text,
)

_log = logging.getLogger(__name__)

HANDOFF_TOOL_NAME = "handoff_to"
ASSIGN_TASK_TOOL_NAME = "assign_task"
ASK_BOT_TOOL_NAME = "ask_bot"
FINISH_TOOL_NAME = "finish_discussion"
PROPOSE_GROUP_PLAN_TOOL_NAME = "propose_group_plan"
CAPABILITY_INSPECT_TOOL_NAME = "inspect_member_capabilities"
PLAN_PROPOSAL_MAX_TOKENS = 6000
RESEARCH_BRIEF_MAX_CHARS = 3500
RESEARCH_TOTAL_MAX_CHARS = 12000

DEFAULT_ROUTE_SCORE_THRESHOLD = 0.6

DEFAULT_HOST_PROMPT = (
    "你是投资研究群聊的主持人。你的核心职责是判断当前用户的问题应由哪些成员回答："
    "先按每位成员的职责描述给「用户问题与该成员的匹配度」打分（0~1），"
    "只把得分高于阈值的成员用 assign_task 工具转交；讨论充分后用 finish_discussion 结束。"
    "当没有任何成员达到阈值时，你自己直接回答，不要调用任何工具。"
)

# 主持人复查上一轮输出时的摘要预览长度（完整内容在时间线里）
_PREV_OUTPUT_PREVIEW_CHARS = 1_200


def _fmt_threshold(threshold: float) -> str:
    """阈值展示格式：去掉多余的小数零（0.60 -> 0.6）。"""
    text = f"{float(threshold):.2f}".rstrip("0").rstrip(".")
    return text or "0"


def _host_rules(
    max_rounds: int,
    max_members: int,
    threshold: float = DEFAULT_ROUTE_SCORE_THRESHOLD,
    allow_final_reply: bool = True,
) -> str:
    th = _fmt_threshold(threshold)
    finish_line = (
        "调用 finish_discussion 结束，可用 reply 给出面向用户的最终答复。"
        if allow_final_reply
        else "调用 finish_discussion 结束，reply 必须留空（本群只转发成员发言）。"
    )
    return f"""
## 成员匹配打分
- 派发前先对每位成员打分（0~1），只评估「用户问题与该成员职责描述的匹配度」，不考虑成员数量、轮次、人情。
- 评分标准：0.8~1.0 职责直接覆盖问题核心任务；0.6~0.8 职责相关且能提供增量信息；
  0.3~0.6 仅边缘相关；0~0.3 无关或寒暄。
- 只有 score 严格大于 {th} 的成员才允许派发；多个成员达标就按分数从高到低择优，最多 {max_members} 位。
- 打分要写进 assign_task 的 score 字段，不要只在正文里描述。
- 任务依赖工具、Skill、子 Agent、材料或较大预算时，必须在 requirements 中声明；
  不确定成员能力时先调用 inspect_member_capabilities，不要根据名称猜测。
- input_artifacts 可填工作区相对路径，或由上游步骤 produces 的 artifact 标识。

## 无成员达标时
- 当所有成员得分都不超过 {th}（例如寒暄、询问群成员、通用闲聊、职责完全不覆盖）时，
  不要调用 assign_task，直接用 Markdown 给出面向用户的完整回答。

## 讨论机制
- 每轮最多指派 {max_members} 位成员。同一轮成员并行独立作答，互相看不到对方输出。
- 需要成员 B 基于既有任务 A 的结论继续时，用 include_task_ids 填 A 的任务 ID。
- 要追问某位成员已经完成的任务时使用 ask_bot，并填写该任务的 task_id。
- 每轮结束后你会收到本轮全部任务的 ID、状态和输出摘要。需要下钻就再发起一轮 assign_task。
- 覆盖充分、没有新增信息或轮次将尽时，{finish_line}
- 最多 {max_rounds} 轮。轮次用尽会被强制结束。
- 不要把同一个问题重复派给同一位成员；没有新信息时不要开新轮。
- instruction 要写成给成员的自包含任务指令：说明要回答什么、关注点、期望输出，不要只转发原始用户原话。
- 不要在 instruction 里编造数据或结论。
"""


def build_tools_schema(
    members: list[dict],
    max_members: int = 3,
    threshold: float = DEFAULT_ROUTE_SCORE_THRESHOLD,
    allow_final_reply: bool = True,
) -> list[dict]:
    """构造主持人的受控协调工具，不暴露通用 ReAct 工具。"""
    th = _fmt_threshold(threshold)
    catalog = "\n".join(
        f"- {m.get('name', '')}（id: {m.get('id', '')}）"
        + (f"：{m.get('description')}" if m.get("description") else "")
        for m in members
    )
    return [
        {
            "name": ASSIGN_TASK_TOOL_NAME,
            "description": (
                "给一位群成员分派一个明确任务。一次调用代表一个本轮任务，"
                "同轮成员并行独立执行、互相不可见。需要多位成员时请在同一轮发起多个调用，"
                f"单轮最多 {max_members} 位。\n"
                f"必须填写 score（0~1 的匹配分）：低于阈值 {th} 的派发会被系统丢弃。\n\n"
                f"可选成员：\n{catalog}"
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "member": {
                        "type": "string",
                        "description": "成员 ID 或成员名称，必须是可选成员之一",
                    },
                    "score": {
                        "type": "number",
                        "description": (
                            f"该成员与用户问题的匹配分（0~1，保留两位小数）。"
                            f"只有严格大于 {th} 才会真正派发。"
                        ),
                    },
                    "title": {
                        "type": "string",
                        "description": "简短任务标题，用于任务列表和去重",
                    },
                    "instruction": {
                        "type": "string",
                        "description": "给该成员的自包含任务指令，说明要回答什么、关注点与期望输出",
                    },
                    "expected_output": {
                        "type": "string",
                        "description": "可选。期望的输出形式（如：结论 + 数据依据）",
                    },
                    "include_task_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "可选。需要该成员参考的既有群任务 ID 列表。"
                            "只能使用上下文任务列表中已经完成的任务。"
                        ),
                    },
                    "requirements": _requirements_schema(),
                },
                "required": ["member", "score", "title", "instruction"],
            },
        },
        {
            "name": ASK_BOT_TOOL_NAME,
            "description": (
                "基于一个已完成任务，向原负责人发起一次受控追问。"
                "追问会自动带上该任务的结果。每轮每位成员最多被追问一次。"
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "member": {
                        "type": "string",
                        "description": "成员 ID 或唯一成员名称",
                    },
                    "task_id": {
                        "type": "string",
                        "description": "已完成群任务的 ID",
                    },
                    "question": {
                        "type": "string",
                        "description": "需要该成员补充回答的问题",
                    },
                },
                "required": ["member", "task_id", "question"],
            },
        },
        {
            "name": FINISH_TOOL_NAME,
            "description": (
                "声明本轮讨论结束，不再派发新成员。"
                + (
                    "可在 reply 中给出面向用户的最终答复；reply 留空时由系统根据成员发言生成总结。"
                    if allow_final_reply
                    else "本群已关闭主持人最终答复，reply 会被系统丢弃，请直接留空调用。"
                )
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "reply": {
                        "type": "string",
                        "description": (
                            "可选。面向用户的最终答复（Markdown），留空则自动总结"
                            if allow_final_reply
                            else "无需填写。本群只转发成员发言，填写也会被丢弃"
                        ),
                    },
                    "reason": {
                        "type": "string",
                        "description": "可选。结束原因，仅用于日志与可观测性",
                    },
                },
                "required": [],
            },
        },
    ]


def _requirements_schema() -> dict:
    return {
        "type": "object",
        "description": (
            "可选。声明能力、输入产物、最低预算和是否属于大上下文任务。"
            "未声明能力不代表可以假设任何工具或材料可用。"
        ),
        "properties": {
            "capabilities": {
                "type": "array",
                "items": {"type": "string"},
                "description": "能力快照中列出的能力标识",
            },
            "input_artifacts": {
                "type": "array",
                "items": {"type": "string"},
                "description": "现有工作区路径，或上游步骤 produces 的 artifact 标识",
            },
            "min_token_budget": {
                "type": "integer",
                "minimum": 0,
                "description": "该步骤至少需要的 Token 预算；无法判断时填 0",
            },
            "large_context": {
                "type": "boolean",
                "description": "步骤是否需要处理大段材料并要求上下文压缩",
            },
        },
    }


def build_capability_inspect_tool_schema(members: list[dict]) -> dict:
    return {
        "name": CAPABILITY_INSPECT_TOOL_NAME,
        "description": (
            "查看单个群成员脱敏后的工具、Skill、子 Agent、预算和上下文能力。"
            "不确定成员是否适合任务时先调用此工具。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "member": {
                    "type": "string",
                    "description": "成员 ID 或唯一名称",
                },
            },
            "required": ["member"],
        },
    }


def build_group_plan_tool_schema(members: list[dict]) -> dict:
    """Schema for the one structured plan proposal accepted in plan mode."""
    catalog = "\n".join(
        f"- {m.get('name', '')}（id: {m.get('id', '')}）"
        for m in members
    )
    return {
        "name": PROPOSE_GROUP_PLAN_TOOL_NAME,
        "description": (
            "提交群聊结构化执行计划。计划必须覆盖用户目标，并由本群成员执行。"
            "每个步骤写清负责人、任务、依赖、期望输出和验收标准。"
            "必须声明 requirements；需要产出供下游使用的文件时填写 produces。"
            f"\n可用成员：\n{catalog}"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "overview": {
                    "type": "string",
                    "description": "一两句话说明计划目标",
                },
                "steps": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 12,
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {
                                "type": "string",
                                "description": "稳定短 ID，只能包含字母、数字、下划线或连字符",
                            },
                            "title": {"type": "string"},
                            "assignee_agent_id": {
                                "type": "string",
                                "description": "本群成员 ID",
                            },
                            "instruction": {"type": "string"},
                            "depends_on": {
                                "type": "array",
                                "items": {"type": "string"},
                            },
                            "expected_output": {"type": "string"},
                            "acceptance": {"type": "string"},
                            "requirements": _requirements_schema(),
                            "produces": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": (
                                    "可选。本步骤产出的 artifact 标识或工作区相对路径。"
                                ),
                            },
                        },
                        "required": [
                            "id", "title", "assignee_agent_id", "instruction",
                            "depends_on", "expected_output", "acceptance",
                            "requirements", "produces",
                        ],
                    },
                },
            },
            "required": ["overview", "steps"],
        },
    }


def build_handoff_tool_schema(
    members: list[dict],
    threshold: float = DEFAULT_ROUTE_SCORE_THRESHOLD,
) -> dict:
    """兼容旧调用：返回 assign_task 的 schema。"""
    return build_tools_schema(members, threshold=threshold)[0]


@dataclass
class PlanResult:
    """主持人一次 planning 的产出。"""

    handoffs: list[dict] = field(default_factory=list)
    dropped: list[dict] = field(default_factory=list)
    finish: bool = False
    requested_finish: bool = False
    reply: str = ""
    text: str = ""
    finish_reason: str = ""
    response: Any = None

    @property
    def has_handoffs(self) -> bool:
        return bool(self.handoffs)

    @property
    def low_score_only(self) -> bool:
        """模型发起过派发，但所有派发都因分数不达标被丢弃。"""
        return bool(self.dropped) and not self.handoffs


@dataclass
class PlanProposalResult:
    """主持人一次结构化计划提案。"""

    plan: GroupPlan | None = None
    response: Any = None
    text: str = ""
    error: str = ""
    error_code: str = ""
    diagnostics: list[dict] = field(default_factory=list)
    responses: list[Any] = field(default_factory=list)


class HostRouter:
    """主持人轮次化路由与总结。"""

    def __init__(
        self,
        provider: ModelProvider,
        members: list[dict],
        host_name: str = "主持人",
        host_prompt: str = "",
        max_tokens: int = 1600,
        temperature: float = 0.3,
        max_rounds: int = 3,
        max_members_per_round: int = 3,
        route_score_threshold: float = DEFAULT_ROUTE_SCORE_THRESHOLD,
        allow_final_reply: bool = True,
    ):
        self.provider = provider
        self.members = members or []
        self.host_name = host_name or "主持人"
        self.host_prompt = (host_prompt or "").strip() or DEFAULT_HOST_PROMPT
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.max_rounds = max(1, int(max_rounds or 3))
        self.max_members_per_round = max(1, int(max_members_per_round or 3))
        self.route_score_threshold = self._clamp_threshold(route_score_threshold)
        self.allow_final_reply = bool(allow_final_reply)
        self._tool_schema = build_tools_schema(
            self.members, self.max_members_per_round, self.route_score_threshold,
            allow_final_reply=self.allow_final_reply,
        )
        self._inspect_tool_schema = build_capability_inspect_tool_schema(self.members)
        self._by_key: dict[str, dict] = {}
        for m in self.members:
            if m.get("id"):
                self._by_key[str(m["id"])] = m
            if m.get("name"):
                self._by_key[str(m["name"])] = m

    # ── 对外接口 ──────────────────────────────────────────────────

    def react_tools(self, *, planning: bool = False) -> list[dict]:
        """Return the controlled host tool surface for a ReAct loop."""
        by_name = {
            schema["name"]: schema
            for schema in self._tool_schema
        }
        tools = [self._inspect_tool_schema, by_name[ASSIGN_TASK_TOOL_NAME]]
        tools.append(by_name[ASK_BOT_TOOL_NAME])
        if planning:
            tools.append(build_group_plan_tool_schema(self.members))
        else:
            tools.append(by_name[FINISH_TOOL_NAME])
        return tools

    def react_system_prompt(self, *, planning: bool = False) -> str:
        """Build the system prompt used by the controlled ReAct host loop."""
        base = (
            self._plan_proposal_system()
            if planning
            else self._system_prompt(1)
        )
        if planning:
            mode_rules = (
                "\n\n## ReAct 规划循环\n"
                "工具结果会继续回填给你。成员任务全部是只读调研；可多轮派发和追问，"
                "但调研充分后必须调用 propose_group_plan。规划结束前不得声称步骤已经执行。"
            )
        else:
            mode_rules = (
                "\n\n## ReAct 讨论循环\n"
                "工具结果会继续回填给你。一次响应可并行派发多位成员；收到结果后继续判断"
                "是否需要追问或派发下一轮，讨论结束时调用 finish_discussion。"
                "若无需任何成员，可直接输出面向用户的最终答复。"
            )
        return base + mode_rules

    def parse_group_plan_call(
        self, tool_calls: list[Any],
    ) -> tuple[GroupPlan | None, str]:
        """Parse the first structured plan proposal in one host step."""
        for call in tool_calls:
            if getattr(call, "name", "") != PROPOSE_GROUP_PLAN_TOOL_NAME:
                continue
            args = self._coerce_args(getattr(call, "input", None))
            try:
                return normalize_group_plan(args, self.members), ""
            except ValueError as exc:
                return None, str(exc)
        return None, "没有调用 propose_group_plan"

    async def _chat_with_capability_inspection(
        self,
        *,
        messages: list[dict],
        system: str,
        tools: list[dict],
        max_tokens: int,
        temperature: float,
        tool_choice: str | None = None,
    ):
        """Allow at most two capability inspections before a host decision."""
        conversation = list(messages)
        responses = []
        for inspection_round in range(3):
            kwargs = {
                "messages": conversation,
                "system": system,
                "tools": tools,
                "max_tokens": max_tokens,
                "temperature": temperature,
            }
            if tool_choice is not None:
                kwargs["tool_choice"] = tool_choice
            response = await self.provider.chat(**kwargs)
            responses.append(response)
            inspect_calls = [
                call for call in (response.tool_calls or [])
                if getattr(call, "name", "") == CAPABILITY_INSPECT_TOOL_NAME
            ]
            if not inspect_calls or inspection_round >= 2:
                return response, responses
            results = []
            for call in inspect_calls:
                args = self._coerce_args(getattr(call, "input", None))
                results.append(inspect_capability_payload(
                    self.members, args.get("member")
                ))
            conversation.extend([
                {
                    "role": "assistant",
                    "content": (response.content or "").strip()
                    or "正在检查成员能力。",
                },
                {
                    "role": "user",
                    "content": (
                        "## 成员能力检查结果\n"
                        + capability_payload_json(results)
                        + "\n请基于结果继续路由或提交计划。"
                    ),
                },
            ])
        return response, responses

    async def plan(
        self,
        timeline: list[dict],
        *,
        round_no: int = 1,
        prev_outputs: list[dict] | None = None,
        task_summaries: list[dict] | None = None,
    ) -> PlanResult:
        """一次 planning：返回本轮派发计划，或结束声明。"""
        content = self._render_plan_input(
            timeline, round_no, prev_outputs or [], task_summaries or []
        )
        resp, _responses = await self._chat_with_capability_inspection(
            messages=[{"role": "user", "content": content}],
            system=self._system_prompt(round_no),
            tools=[self._inspect_tool_schema, *self._tool_schema],
            max_tokens=self.max_tokens,
            temperature=self.temperature,
        )

        result = self.parse_tool_calls(resp.tool_calls or [])
        result.response = resp
        result.text = (resp.content or "").strip()
        result.finish = result.requested_finish or not result.handoffs
        return result

    def parse_tool_calls(self, tool_calls: list[Any]) -> PlanResult:
        """Parse one group-host tool response using the shared routing rules."""
        result = PlanResult()
        seen: set[str] = set()
        finished = False
        for call in tool_calls:
            name = getattr(call, "name", "")
            args = self._coerce_args(getattr(call, "input", None))
            if name == FINISH_TOOL_NAME:
                finished = True
                result.finish_reason = str(args.get("reason") or "").strip()
                reply = str(args.get("reply") or "").strip()
                if reply:
                    result.reply = reply
                continue
            if name == ASK_BOT_TOOL_NAME:
                member = self.resolve_member(args.get("member"))
                task_id = str(args.get("task_id") or "").strip()
                question = str(args.get("question") or "").strip()
                if not member or not task_id or not question:
                    _log.warning("主持人发起了无效追问：%r", args)
                    continue
                if member["id"] in seen:
                    continue
                seen.add(member["id"])
                result.handoffs.append({
                    "action": "ask",
                    "member": member["id"],
                    "member_name": member.get("name", member["id"]),
                    "title": question[:80],
                    "instruction": question,
                    "expected_output": "",
                    "include_task_ids": [task_id],
                    "parent_task_id": task_id,
                    "score": 1.0,
                })
                continue
            if name not in {ASSIGN_TASK_TOOL_NAME, HANDOFF_TOOL_NAME}:
                continue
            member = self.resolve_member(args.get("member"))
            if not member:
                _log.warning("主持人指定了未知成员：%r", args.get("member"))
                continue
            if member["id"] in seen:
                continue
            seen.add(member["id"])
            instruction = str(args.get("instruction") or "").strip()
            if not instruction:
                instruction = "请回答用户当前的问题。"
            try:
                requirements = ExecutionRequirements.from_mapping(
                    args.get("requirements")
                )
            except ValueError as exc:
                result.dropped.append({
                    "member": member["id"],
                    "member_name": member.get("name", member["id"]),
                    "score": self._coerce_score(args.get("score")),
                    "instruction": instruction,
                    "error_code": "invalid_requirements",
                    "reason": str(exc),
                })
                continue
            requirement_errors = validate_execution_requirements(
                member, requirements,
            )
            if requirement_errors:
                result.dropped.append({
                    "member": member["id"],
                    "member_name": member.get("name", member["id"]),
                    "score": self._coerce_score(args.get("score")),
                    "instruction": instruction,
                    "error_code": requirement_errors[0]["code"],
                    "reason": capability_error_text(requirement_errors),
                })
                _log.info(
                    "派发被能力预检拦截：member=%r %s",
                    member.get("name") or member["id"],
                    capability_error_text(requirement_errors),
                )
                continue
            score = self._coerce_score(args.get("score"))
            handoff = {
                "action": "assign",
                "member": member["id"],
                "member_name": member.get("name", member["id"]),
                "title": str(args.get("title") or instruction or "成员任务").strip(),
                "instruction": instruction,
                "expected_output": str(args.get("expected_output") or "").strip(),
                "include_task_ids": self._coerce_task_ids(
                    args.get("include_task_ids")
                ),
                "include_member_refs": self._coerce_strings(
                    args.get("include_outputs")
                ),
                "parent_task_id": None,
                "score": score,
                "requirements": requirements.to_dict(),
            }
            if score is None:
                # 模型漏填或填了非法值：视为未评分放行，避免整轮静默不派发
                _log.warning(
                    "主持人未给出有效 score（member=%r），按未评分放行",
                    member.get("name") or member["id"],
                )
                result.handoffs.append(handoff)
                continue
            if score <= self.route_score_threshold:
                result.dropped.append({
                    "member": member["id"],
                    "member_name": handoff["member_name"],
                    "score": score,
                    "instruction": instruction,
                })
                _log.info(
                    "派发被阈值过滤：member=%r score=%.2f threshold=%.2f",
                    handoff["member_name"], score, self.route_score_threshold,
                )
                continue
            result.handoffs.append(handoff)

        if finished and result.handoffs:
            _log.warning(
                "主持人同时调用了任务派发与 finish_discussion，按结束处理（放弃 %d 个派发）",
                len(result.handoffs),
            )
            result.handoffs = []
        result.requested_finish = finished
        result.finish = finished or not result.handoffs
        return result

    async def propose_group_plan(
        self,
        timeline: list[dict],
        research_outputs: list[dict] | None = None,
        *,
        repair_error: str = "",
    ) -> PlanProposalResult:
        """Force a tool call, then fall back to strict JSON compilation."""
        result = PlanProposalResult()
        base_content = self._plan_proposal_input(
            timeline, research_outputs or [], repair_error
        )

        started = time.monotonic()
        try:
            resp, responses = await self._chat_with_capability_inspection(
                messages=[{"role": "user", "content": base_content}],
                system=self._plan_proposal_system(),
                tools=[
                    self._inspect_tool_schema,
                    build_group_plan_tool_schema(self.members),
                ],
                max_tokens=PLAN_PROPOSAL_MAX_TOKENS,
                temperature=self.temperature,
                tool_choice="required",
            )
        except ToolChoiceUnsupportedError as exc:
            result.error_code = "provider_tool_choice_unsupported"
            result.error = str(exc)
            result.diagnostics.append({
                "mode": "tool",
                "success": False,
                "error_code": result.error_code,
                "elapsed_ms": int((time.monotonic() - started) * 1000),
            })
        except Exception as exc:
            result.error_code = "provider_error"
            result.error = str(exc)
            result.diagnostics.append({
                "mode": "tool",
                "success": False,
                "error_code": result.error_code,
                "error_type": type(exc).__name__,
                "elapsed_ms": int((time.monotonic() - started) * 1000),
            })
            return result
        else:
            result.response = resp
            result.responses.extend(responses)
            result.text = (resp.content or "").strip()
            diagnostic = self._plan_response_diagnostic(
                "tool", resp, started, success=False
            )
            result.diagnostics.append(diagnostic)
            tool_error: str = ""
            for call in (resp.tool_calls or []):
                if getattr(call, "name", "") != PROPOSE_GROUP_PLAN_TOOL_NAME:
                    continue
                args = self._coerce_args(getattr(call, "input", None))
                try:
                    result.plan = normalize_group_plan(args, self.members)
                except ValueError as exc:
                    tool_error = str(exc)
                    result.error_code = "plan_validation_failed"
                break
            if result.plan is not None:
                diagnostic["success"] = True
                result.error = ""
                result.error_code = ""
                return result
            if not tool_error:
                if resp.stop_reason == "length":
                    result.error_code = "tool_call_truncated"
                elif resp.discarded_tool_call_count:
                    result.error_code = "tool_call_args_invalid"
                else:
                    result.error_code = "tool_call_missing"
            try:
                result.plan = parse_group_plan_text(resp.content or "", self.members)
            except (TypeError, ValueError):
                pass
            else:
                diagnostic["success"] = True
                result.error = ""
                result.error_code = ""
                return result
            if not result.error:
                result.error = tool_error or self._plan_error_text(result.error_code)

        if result.error_code == "provider_error":
            return result

        fallback = self._plan_proposal_input(
            timeline,
            research_outputs or [],
            result.error or repair_error,
            json_only=True,
        )
        started = time.monotonic()
        try:
            resp = await self.provider.chat(
                messages=[{"role": "user", "content": fallback}],
                system=self._plan_proposal_system(),
                tools=None,
                max_tokens=PLAN_PROPOSAL_MAX_TOKENS,
                temperature=self.temperature,
                tool_choice="none",
            )
        except Exception as exc:
            result.error_code = "provider_error"
            result.error = str(exc)
            result.diagnostics.append({
                "mode": "json",
                "success": False,
                "error_code": result.error_code,
                "error_type": type(exc).__name__,
                "elapsed_ms": int((time.monotonic() - started) * 1000),
            })
            return result

        result.response = resp
        result.responses.append(resp)
        result.text = (resp.content or "").strip()
        diagnostic = self._plan_response_diagnostic(
            "json", resp, started, success=False
        )
        result.diagnostics.append(diagnostic)
        try:
            result.plan = parse_group_plan_text(resp.content or "", self.members)
        except (TypeError, ValueError) as exc:
            result.error_code = "json_fallback_invalid"
            result.error = str(exc)
            return result
        diagnostic["success"] = True
        result.error = ""
        result.error_code = ""
        return result

    async def route(self, timeline: list[dict]) -> tuple[list[dict], str, Any]:
        """兼容旧接口：返回 (handoffs, 直接回答文本, LLMResponse)。"""
        result = await self.plan(timeline, round_no=1)
        return result.handoffs, result.reply or result.text, result.response

    async def answer_directly(self, timeline: list[dict], round_no: int = 1) -> tuple[str, Any]:
        """全员未达阈值时，让主持人自己作答（不传工具，避免再次派发）。"""
        content = (
            self._render_timeline(timeline)
            + "\n\n## 请直接回答\n"
            "没有成员的职责与用户问题足够匹配，请你以主持人的身份直接、完整地回答用户问题。"
        )
        system = self._system_prompt(round_no, for_direct_answer=True)
        system += (
            f"\n\n## 本轮要求\n本轮没有任何成员得分严格高于 "
            f"{_fmt_threshold(self.route_score_threshold)}，请直接回答用户的问题。"
            "使用 Markdown 组织答案，不要提及成员、打分或路由过程。"
        )
        resp = await self.provider.chat(
            messages=[{"role": "user", "content": content}],
            system=system,
            max_tokens=self.max_tokens,
            temperature=self.temperature,
        )
        return (resp.content or "").strip(), resp

    async def summarize(self, timeline: list[dict], spoken: list[dict]) -> tuple[str, Any]:
        """兜底总结：仅在主持人没有给出 reply 时使用。"""
        digest = self._render_timeline(timeline)
        system = (
            "你是投资研究群聊的主持人。请根据群内成员的最新发言，给用户一段简洁的总结："
            "提炼关键结论、指出分歧或数据缺口，不要重复逐条复述。使用 Markdown。"
        )
        resp = await self.provider.chat(
            messages=[{"role": "user", "content": digest}],
            system=system,
            max_tokens=self.max_tokens,
            temperature=self.temperature,
        )
        return (resp.content or "").strip(), resp

    def resolve_member(self, key: Any) -> dict | None:
        if key is None:
            return None
        return self._by_key.get(str(key).strip())

    @staticmethod
    def _clamp_threshold(value: Any, default: float = DEFAULT_ROUTE_SCORE_THRESHOLD) -> float:
        try:
            parsed = float(value)
        except (TypeError, ValueError):
            return default
        if parsed != parsed:  # NaN
            return default
        return min(1.0, max(0.0, parsed))

    @staticmethod
    def _coerce_score(raw: Any) -> float | None:
        """把模型给出的 raw 分数规范到 [0, 1]；无法解析时返回 None（视为未评分）。"""
        if raw is None or isinstance(raw, bool):
            return None
        if isinstance(raw, str):
            raw = raw.strip().rstrip("%").strip()
            if not raw:
                return None
        try:
            score = float(raw)
        except (TypeError, ValueError):
            return None
        if score != score:  # NaN
            return None
        if score < 0:
            return 0.0
        if score > 1:
            # 兼容模型输出百分制（如 82 -> 0.82）
            if score <= 100:
                score = score / 100.0
            else:
                score = 1.0
        return score

    # ── 内部 ─────────────────────────────────────────────────────

    def _system_prompt(self, round_no: int, for_direct_answer: bool = False) -> str:
        lines = [self.host_prompt, ""]
        lines.append(capability_summary(self.members))
        lines.append(_host_rules(
            self.max_rounds, self.max_members_per_round,
            self.route_score_threshold, self.allow_final_reply,
        ))
        if not for_direct_answer:
            lines.append(f"\n## 当前轮次\n第 {round_no} 轮 / 最多 {self.max_rounds} 轮。")
        if not for_direct_answer and not self.allow_final_reply:
            lines.append(
                "\n## 只转发模式\n"
                "本群已关闭主持人的最终答复：调用 finish_discussion 时 reply 必须留空，"
                "也不要在正文里写给用户的总结或结论，成员发言会原样展示给用户。"
            )
        lines.append(
            f"## 成员匹配阈值\n当前阈值 {_fmt_threshold(self.route_score_threshold)}"
            "（score 必须严格大于该值才会派发）。"
        )
        if not for_direct_answer and round_no >= self.max_rounds:
            lines.append(
                "本轮是最后一轮，请在本轮结束后调用 finish_discussion（如需更多轮次说明原因）。"
            )
        prompt = "\n".join(lines)
        # 平台提示词：主持人最终答复也可能输出图表，与成员保持同一约定
        if not has_platform_prompt(prompt):
            prompt += platform_prompt_section()
        return prompt

    def _plan_proposal_system(self) -> str:
        lines = [
            self.host_prompt,
            "",
            "## 规划模式",
            "你正在为群聊制定结构化执行计划，本轮不得声称任何计划步骤已经完成。",
            "只依据用户目标、成员职责和上方调研结果规划。",
            "每个步骤必须指定本群成员、明确依赖、期望输出和可检查的验收标准。",
            "能独立执行的步骤不要人为串行；有数据依赖的步骤必须写入 depends_on。",
            "计划只覆盖用户要求，不要虚构数据、交付文件或不存在的技能。",
            "步骤涉及工具、Skill、子 Agent、输入材料、大上下文或较高预算时必须声明 requirements。",
            "不确定成员能力时先调用 inspect_member_capabilities。",
            "步骤产出供下游使用时，在 produces 中声明 artifact 标识或工作区路径。",
            "",
            capability_summary(self.members),
        ]
        prompt = "\n".join(lines)
        if not has_platform_prompt(prompt):
            prompt += platform_prompt_section()
        return prompt

    def _plan_proposal_input(
        self,
        timeline: list[dict],
        research_outputs: list[dict],
        repair_error: str,
        *,
        json_only: bool = False,
    ) -> str:
        parts = [self._render_timeline(timeline)]
        blocks: list[str] = []
        used = 0
        for item in research_outputs:
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            remaining = RESEARCH_TOTAL_MAX_CHARS - used
            if remaining <= 0:
                break
            compact = compact_research_text(
                text, min(RESEARCH_BRIEF_MAX_CHARS, remaining)
            )
            if not compact:
                continue
            name = item.get("name") or item.get("member") or "成员"
            blocks.append(f"### {name}\n{compact}")
            used += len(compact)
        if blocks:
            parts.append(
                "## 成员只读调研简报\n"
                "以下内容只作为计划依据，不得原样当作已执行结果。\n\n"
                + "\n\n".join(blocks)
            )
        if repair_error:
            parts.append(
                "## 上次失败\n"
                f"{repair_error}\n请修正提交格式和计划内容。"
            )
        if json_only:
            parts.append(
                "## 只返回 JSON\n"
                "不要调用工具，不要输出 Markdown 代码块或解释。"
                "只输出一个 JSON 对象，结构必须是："
                '{"overview":"计划概述","steps":[{"id":"step-id",'
                '"title":"步骤标题","assignee_agent_id":"成员ID",'
                '"instruction":"完整任务","depends_on":["step-id"],'
                '"expected_output":"交付物","acceptance":"验收标准",'
                '"requirements":{"capabilities":["能力标识"],'
                '"input_artifacts":["路径或artifact标识"],'
                '"min_token_budget":0,"large_context":false},'
                '"produces":["artifact标识或路径"]}]}。'
                "依赖必须引用本计划中的步骤 ID，且不能形成环。"
                "requirements 必须出现；不确定最低预算时填 0。"
            )
        else:
            parts.append(
                "## 提交群计划\n"
                "必须调用 propose_group_plan，不允许只用普通文本回答。"
                "步骤依赖必须构成无环图；只规划用户要求的内容，"
                "不要声称尚未执行的分析已经完成。"
                "步骤必须包含 requirements 和 produces；不确定时先检查成员能力。"
            )
        return "\n\n".join(parts)

    @staticmethod
    def _plan_response_diagnostic(
        mode: str,
        response: Any,
        started: float,
        *,
        success: bool,
    ) -> dict:
        return {
            "mode": mode,
            "success": success,
            "stop_reason": getattr(response, "stop_reason", ""),
            "content_chars": len(getattr(response, "content", "") or ""),
            "tool_names": [
                call.name for call in (getattr(response, "tool_calls", None) or [])
            ],
            "raw_tool_call_count": int(
                getattr(response, "raw_tool_call_count", 0) or 0
            ),
            "discarded_tool_call_count": int(
                getattr(response, "discarded_tool_call_count", 0) or 0
            ),
            "parse_warnings": list(
                getattr(response, "parse_warnings", None) or []
            ),
            "max_tokens": PLAN_PROPOSAL_MAX_TOKENS,
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        }

    @staticmethod
    def _plan_error_text(error_code: str) -> str:
        messages = {
            "tool_call_missing": "模型没有提交结构化计划工具调用",
            "tool_call_truncated": "结构化计划输出达到长度上限并被截断",
            "tool_call_args_invalid": "结构化计划工具参数损坏或无法解析",
            "plan_validation_failed": "结构化计划未通过成员、依赖或循环校验",
            "json_fallback_invalid": "JSON 回退没有返回有效计划",
        }
        return messages.get(error_code, "群计划生成失败")

    def _render_plan_input(
        self,
        timeline: list[dict],
        round_no: int,
        prev_outputs: list[dict],
        task_summaries: list[dict],
    ) -> str:
        parts = [self._render_timeline(timeline)]
        if prev_outputs:
            blocks = []
            for item in prev_outputs:
                name = item.get("name") or item.get("member") or "成员"
                text = str(item.get("text") or "")
                # 完整内容已在时间线中，这里只给摘要索引，避免重复计费
                if len(text) > _PREV_OUTPUT_PREVIEW_CHARS:
                    text = text[:_PREV_OUTPUT_PREVIEW_CHARS] + "…（完整内容见时间线）"
                blocks.append(f"### {name}\n{text}")
            parts.append(
                "## 上一轮成员输出\n"
                "（同轮成员彼此不可见，你可以把需要参考的任务 ID 写入下一轮的 include_task_ids）\n\n"
                + "\n\n".join(blocks)
            )
        if task_summaries:
            task_lines = []
            for item in task_summaries[-40:]:
                text = str(item.get("result_text") or "").strip()
                if len(text) > 800:
                    text = text[:800] + "…"
                task_lines.append(
                    json.dumps({
                        "task_id": item.get("id"),
                        "title": item.get("title"),
                        "member_id": item.get("assignee_agent_id"),
                        "status": item.get("status"),
                        "result": text,
                    }, ensure_ascii=False)
                )
            parts.append("## 群任务状态\n" + "\n".join(task_lines))
        parts.append(
            f"## 请决策第 {round_no} 轮\n"
            "需要新任务就调用 assign_task（可多位）；"
            "需要追问已完成任务就调用 ask_bot；讨论可以结束时调用 finish_discussion。"
        )
        return "\n\n".join(part for part in parts if part)

    @staticmethod
    def _render_timeline(timeline: list[dict]) -> str:
        parts: list[str] = []
        for item in timeline:
            speaker = item.get("speaker") or ("user" if item.get("role") == "user" else "assistant")
            name = item.get("speaker_name") or ("用户" if speaker == "user" else "助手")
            content = item.get("content") or ""
            if isinstance(content, list):
                content = "".join(
                    str(b.get("text", "")) for b in content if isinstance(b, dict)
                )
            content = str(content).strip()
            if not content:
                continue
            parts.append(f"[{name}] {content}")
        return "\n\n".join(parts) or "（暂无对话）"

    @staticmethod
    def _coerce_task_ids(raw: Any) -> list[str]:
        """把 include_task_ids 规范成去重的非空字符串列表。"""
        return HostRouter._coerce_strings(raw)

    @staticmethod
    def _coerce_strings(raw: Any) -> list[str]:
        """把单个字符串或字符串数组规范成去重列表。"""
        if raw is None:
            return []
        if isinstance(raw, str):
            items = [raw]
        elif isinstance(raw, (list, tuple)):
            items = [str(x) for x in raw]
        else:
            return []
        refs: list[str] = []
        for item in items:
            text = item.strip()
            if text and text not in refs:
                refs.append(text)
        return refs

    @staticmethod
    def _coerce_args(raw: Any) -> dict:
        if isinstance(raw, dict):
            return raw
        if isinstance(raw, str) and raw.strip():
            try:
                parsed = json.loads(raw)
                return parsed if isinstance(parsed, dict) else {}
            except Exception:
                return {}
        return {}
