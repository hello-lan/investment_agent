"""主持人路由引擎（轮次化）。

主持人不是完整的 ReAct Agent，只做两件事：
1. 读取群时间线 + 当前轮次 → 用 `handoff_to` 把任务并行派发给若干成员；
2. 或者用 `finish_discussion` 声明讨论结束，可附带最终答复。

同一轮被指派的成员并行独立作答，互相看不到对方输出；需要 B 基于 A 的结论时，
主持人必须通过 `include_outputs` 显式引用。

路由前主持人先按每位成员的职责描述给「用户问题 × 成员」的匹配度打分（0~1），
只有分数严格高于群聊配置的 `route_score_threshold` 才会真正派发；
全员不达标时由主持人不带工具地直接作答。

实现上是一次轻量 LLM 调用（不使用 BaseLoopEngine 的循环），
因此不会消耗步骤预算，也不会触发死循环检测。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any

from ..core.provider import ModelProvider
from ..prompts import has_platform_prompt, platform_prompt_section

_log = logging.getLogger(__name__)

HANDOFF_TOOL_NAME = "handoff_to"
FINISH_TOOL_NAME = "finish_discussion"

DEFAULT_ROUTE_SCORE_THRESHOLD = 0.6

DEFAULT_HOST_PROMPT = (
    "你是投资研究群聊的主持人。你的核心职责是判断当前用户的问题应由哪些成员回答："
    "先按每位成员的职责描述给「用户问题与该成员的匹配度」打分（0~1），"
    "只把得分高于阈值的成员用 handoff_to 工具转交；讨论充分后用 finish_discussion 结束。"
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
- 打分要写进 handoff_to 的 score 字段，不要只在正文里描述。

## 无成员达标时
- 当所有成员得分都不超过 {th}（例如寒暄、询问群成员、通用闲聊、职责完全不覆盖）时，
  不要调用 handoff_to，直接用 Markdown 给出面向用户的完整回答。

## 讨论机制
- 每轮最多指派 {max_members} 位成员。同一轮成员并行独立作答，互相看不到对方输出。
- 需要成员 B 基于成员 A 的结论继续时，用 include_outputs 填 A（成员名称），或把 A 的要点直接写进 instruction。
- 每轮结束后你会收到本轮全部成员的输出。需要下钻（补充论证、交叉质疑、给出落地建议）就再发起一轮 handoff_to。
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
    """构造主持人的工具列表：handoff_to + finish_discussion。"""
    th = _fmt_threshold(threshold)
    catalog = "\n".join(
        f"- {m.get('name', '')}（id: {m.get('id', '')}）"
        + (f"：{m.get('description')}" if m.get("description") else "")
        for m in members
    )
    return [
        {
            "name": HANDOFF_TOOL_NAME,
            "description": (
                "把当前轮次的任务派发给群成员。一次调用代表一位成员在本轮的发言，"
                "同轮成员并行独立作答、互相不可见。需要多位成员时请在同一轮发起多个 handoff_to 调用，"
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
                    "instruction": {
                        "type": "string",
                        "description": "给该成员的自包含任务指令，说明要回答什么、关注点与期望输出",
                    },
                    "expected_output": {
                        "type": "string",
                        "description": "可选。期望的输出形式（如：结论 + 数据依据）",
                    },
                    "include_outputs": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "可选。需要该成员参考的其他成员名称列表。"
                            "用于把成员 A 的结论交给成员 B 继续处理；不填表示该成员只基于用户问题独立作答。"
                        ),
                    },
                },
                "required": ["member", "score", "instruction"],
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


def build_handoff_tool_schema(
    members: list[dict],
    threshold: float = DEFAULT_ROUTE_SCORE_THRESHOLD,
) -> dict:
    """兼容旧调用：只返回 handoff_to 的 schema。"""
    return build_tools_schema(members, threshold=threshold)[0]


@dataclass
class PlanResult:
    """主持人一次 planning 的产出。"""

    handoffs: list[dict] = field(default_factory=list)
    dropped: list[dict] = field(default_factory=list)
    finish: bool = False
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
        self._by_key: dict[str, dict] = {}
        for m in self.members:
            if m.get("id"):
                self._by_key[str(m["id"])] = m
            if m.get("name"):
                self._by_key[str(m["name"])] = m

    # ── 对外接口 ──────────────────────────────────────────────────

    async def plan(
        self,
        timeline: list[dict],
        *,
        round_no: int = 1,
        prev_outputs: list[dict] | None = None,
    ) -> PlanResult:
        """一次 planning：返回本轮派发计划，或结束声明。"""
        content = self._render_plan_input(timeline, round_no, prev_outputs or [])
        resp = await self.provider.chat(
            messages=[{"role": "user", "content": content}],
            system=self._system_prompt(round_no),
            tools=list(self._tool_schema),
            max_tokens=self.max_tokens,
            temperature=self.temperature,
        )

        result = PlanResult(response=resp, text=(resp.content or "").strip())
        seen: set[str] = set()
        finished = False
        for call in (resp.tool_calls or []):
            name = getattr(call, "name", "")
            args = self._coerce_args(getattr(call, "input", None))
            if name == FINISH_TOOL_NAME:
                finished = True
                result.finish_reason = str(args.get("reason") or "").strip()
                reply = str(args.get("reply") or "").strip()
                if reply:
                    result.reply = reply
                continue
            if name != HANDOFF_TOOL_NAME:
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
            score = self._coerce_score(args.get("score"))
            handoff = {
                "member": member["id"],
                "member_name": member.get("name", member["id"]),
                "instruction": instruction,
                "expected_output": str(args.get("expected_output") or "").strip(),
                "include_outputs": self._coerce_refs(args.get("include_outputs")),
                "score": score,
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
                "主持人同时调用了 handoff_to 与 finish_discussion，按结束处理（放弃 %d 个派发）",
                len(result.handoffs),
            )
            result.handoffs = []
        result.finish = finished or not result.handoffs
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
        lines.append("## 群成员")
        if not self.members:
            lines.append("（暂无成员）")
        for m in self.members:
            desc = f"：{m['description']}" if m.get("description") else ""
            lines.append(f"- {m.get('name', '')}（id: {m.get('id', '')}）{desc}")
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

    def _render_plan_input(
        self, timeline: list[dict], round_no: int, prev_outputs: list[dict],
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
                "（同轮成员彼此不可见，你可以把需要参考的输出写入下一轮的 include_outputs）\n\n"
                + "\n\n".join(blocks)
            )
        parts.append(
            f"## 请决策第 {round_no} 轮\n"
            "需要继续讨论就调用 handoff_to（可多位）；讨论可以结束时调用 finish_discussion。"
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

    def _coerce_refs(self, raw: Any) -> list[str]:
        """把 include_outputs 规范成成员名称列表（接受单个字符串或数组）。"""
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
            if not text:
                continue
            member = self.resolve_member(text)
            name = (member or {}).get("name") or text
            if name and name not in refs:
                refs.append(name)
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
