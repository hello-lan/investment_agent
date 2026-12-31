"""群聊编排器（轮次化）。

一次用户输入的流程：
1. 主持人读取群时间线 + 当前轮次 → 用 `assign_task` 并行派发若干成员；
2. 同一轮成员并行执行，彼此上下文隔离（互不可见）；
3. 按派发顺序统一落库到群时间线；
4. 主持人复查本轮输出 → 决定继续下一轮，或 `finish_discussion` 结束；
5. 讨论真正结束后才发出 `done`，前端据此恢复输入框。

设计约束：
- 主持人不是 ReAct 引擎，只做单次 planning/总结 LLM 调用
- 成员是完整 ReAct 引擎，复用 `AgentRunner` 的构建逻辑
- 群聊不设总额度：每个成员按自己 Agent 配置的 token_budget 独立运行并自行熔断
- 群聊共享一个 session_id，消息按 speaker 打标签落库
- `GroupEngine` 对 TaskManager 暴露与 `BaseLoopEngine` 兼容的接口
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import time
import uuid
from typing import Any, AsyncGenerator

from ...config import ROOT_DIR
from ..constants import EventType, event_depth
from ..core.loop._signals import _Value
from ..core.assembly.engine_registry import engine_registry
from ..core.execution.token_meter import TokenMeter
from ..llm.provider import ModelProvider
from ..paths import safe_dirname
from ..tools.group_task_reader import register_group_runtime_tools
from ..tools.propose_plan import plan_file_path, plan_relpath
from .capabilities import (
    ExecutionRequirements,
    capability_payload_json,
    capability_error_text,
    inspect_capability_payload,
    validate_execution_requirements,
)
from .host_engine import (
    ASK_BOT_TOOL_NAME,
    ASSIGN_TASK_TOOL_NAME,
    CAPABILITY_INSPECT_TOOL_NAME,
    FINISH_TOOL_NAME,
    PLAN_PROPOSAL_MAX_TOKENS,
    PROPOSE_GROUP_PLAN_TOOL_NAME,
    HostRouter,
    RESEARCH_BRIEF_MAX_CHARS,
)
from .host_react import GroupHostReactEngine, HostActionResult
from .member_engine import build_member_engine
from .planning import compact_research_text, plan_step_states, ready_step_ids

_log = logging.getLogger(__name__)

USER_SPEAKER = "user"
HOST_SPEAKER = "host"

# 内部事件：并行成员完成后投递给轮次聚合器
_MEMBER_DONE = "__member_done__"
_ROUND_DONE = "__round_done__"
_REACT_TERMINAL = "__react_terminal__"

# 成员内部事件中允许透传到前端的类型（避免 llm_request 等大 payload 上送）
_MEMBER_FORWARD_TYPES = {
    EventType.TEXT_DELTA,
    EventType.TOOL_CALL,
    EventType.TOOL_RESULT,
    EventType.SLOW_THINK,
    EventType.CONTEXT_TRIM,
    EventType.BUDGET_STATUS,
}

# 成员内部再委派的子Agent 事件：这些基础类型允许透传（只写链路日志，
# 由 parent_delegate_id 判定为嵌套，不上送聊天前端），用于还原
# 「成员 → 子Agent → 工具」层级。
_MEMBER_NESTED_FORWARD_BASES = {
    EventType.AGENT_START,
    EventType.AGENT_END,
    EventType.TOOL_CALL,
    EventType.TOOL_RESULT,
    EventType.BUDGET_STATUS,
    EventType.SLOW_THINK,
    EventType.ERROR,
    EventType.INTERRUPTED,
    EventType.CONTEXT_TRIM,
}


def _should_forward_member_event(event_type: str) -> bool:
    """成员事件是否需要在链路日志中透传。"""
    return (
        event_type in _MEMBER_FORWARD_TYPES
        or event_type in _MEMBER_NESTED_FORWARD_BASES
    )


_MAX_MEMBER_CONTEXT_CHARS = 60_000
_MEMBER_HISTORY_LIMIT = 4          # 注入成员自身历史的条数上限
_REFERENCE_MAX_CHARS = 6_000       # 单条被引用成员输出的字符上限
_DEFAULT_MAX_ROUNDS = 3
_DEFAULT_MAX_MEMBERS_PER_ROUND = 3


def _as_positive_int(value: Any, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def _upstream_artifacts(
    step: dict, by_id: dict[str, dict], seen: set[str] | None = None,
) -> set[str]:
    visited = set(seen or ())
    artifacts: set[str] = set()
    for dependency in step.get("depends_on") or []:
        dep_id = str(dependency)
        if dep_id in visited:
            continue
        visited.add(dep_id)
        upstream = by_id.get(dep_id)
        if not upstream:
            continue
        artifacts.update(str(item) for item in upstream.get("produces") or [])
        artifacts.update(_upstream_artifacts(upstream, by_id, visited))
    return artifacts


# @名称 右侧必须是边界：不能紧跟字母/数字/下划线/汉字，避免「@张三」命中「@张三丰」
_MENTION_TAIL_RE = re.compile(r"[0-9A-Za-z_\u4e00-\u9fff]")


def _count_at_mentions(text: str, name: str) -> int:
    """统计正文里未被更长名称吞掉的 @名称 出现次数。"""
    if not text or not name:
        return 0
    needle = "@" + name
    count = 0
    idx = text.find(needle)
    while idx >= 0:
        tail = text[idx + len(needle):idx + len(needle) + 1]
        if not tail or not _MENTION_TAIL_RE.match(tail):
            count += 1
        idx = text.find(needle, idx + 1)
    return count


def _scan_mentions_in_text(text: str, members: list[dict]) -> list[dict]:
    """从正文的 @名称 中定位成员：按名称长度降序匹配，避免「张三」抢走「张三丰」。

    只在带显式提及列表且解析为空时作为兜底启用；返回顺序与正文出现顺序一致。
    """
    if not text or not members:
        return []
    # 长名称优先占位，避免短名称把长名称中的片段吃掉
    ordered = sorted(
        members,
        key=lambda m: len(str(m.get("name") or "").strip()),
        reverse=True,
    )
    claimed: list[tuple[int, dict]] = []
    taken_spans: list[tuple[int, int]] = []

    def _overlaps(start: int, end: int) -> bool:
        return any(start < e and s < end for s, e in taken_spans)

    for member in ordered:
        name = str(member.get("name") or "").strip()
        if not name:
            continue
        needle = "@" + name
        start = text.find(needle)
        while start >= 0:
            end = start + len(needle)
            tail = text[end:end + 1]
            if (not tail or not _MENTION_TAIL_RE.match(tail)) and not _overlaps(start, end):
                claimed.append((start, member))
                taken_spans.append((start, end))
            start = text.find(needle, start + 1)

    claimed.sort(key=lambda item: item[0])
    seen: set[str] = set()
    out: list[dict] = []
    for _, member in claimed:
        member_id = str(member.get("id") or "")
        if not member_id or member_id in seen:
            continue
        seen.add(member_id)
        out.append(member)
    return out


class GroupEngine:
    """群聊执行引擎：对外表现与 BaseLoopEngine 一致（run / interrupt / token 统计）。"""

    def __init__(
        self,
        *,
        task_id: str,
        session_id: str,
        group: dict,
        host_provider: ModelProvider | None,
        members: list[dict],
        storage,
        host_model_name: str = "",
        direct_mentions: list[str] | None = None,
        collaboration_mode: str = "agent",
        approved_plan_id: str | None = None,
        plan_draft_id: str | None = None,
        turn_user_message_id: str | None = None,
    ):
        self.task_id = task_id
        self.session_id = session_id
        self.group = group or {}
        self.provider = host_provider
        self.members = members or []
        self.storage = storage
        self.host_model_name = host_model_name or ""
        self.collaboration_mode = (
            collaboration_mode if collaboration_mode in ("agent", "plan") else "agent"
        )
        self.approved_plan_id = approved_plan_id
        self.plan_draft_id = plan_draft_id
        self.turn_user_message_id = turn_user_message_id

        self.host_name = self.group.get("host_name") or "主持人"
        self.max_rounds = _as_positive_int(
            self.group.get("max_rounds"), _DEFAULT_MAX_ROUNDS
        )
        self.max_members_per_round = _as_positive_int(
            self.group.get("max_members_per_round"), _DEFAULT_MAX_MEMBERS_PER_ROUND
        )
        self.summarize = bool(self.group.get("summarize"))
        self.host_loop_mode = (
            self.group.get("host_loop_mode")
            if self.group.get("host_loop_mode") in ("simple", "react")
            else "simple"
        )
        self.host_max_steps = _as_positive_int(
            self.group.get("host_max_steps"), 8
        )
        self.host_max_steps = min(30, max(1, self.host_max_steps))
        self.temperature = 0.3
        self.route_score_threshold = HostRouter._clamp_threshold(
            self.group.get("route_score_threshold")
        )

        self.timeline: list[dict] = []
        self._interrupt = asyncio.Event()

        # @ 指定的成员：构造时固定（TaskManager 后续调用 run() 不再传参）
        self._direct_members: list[dict] = self._resolve_direct_members(direct_mentions)

        # token 统计（TaskManager 读取这些字段，内部统一走 TokenMeter）
        self.tokens = TokenMeter()

        self._llm_calls = 0
        self._tool_calls = 0
        self._rounds_used = 0
        self._last_round_outputs: list[dict] = []
        self._spoken_members: list[dict] = []
        self._task_results: dict[str, dict] = {}
        self._react_research_outputs: list[dict] = []
        self._react_plan_ready: dict | None = None
        self._started_at = 0.0

        self._router = HostRouter(
            provider=host_provider,
            members=self.members,
            host_name=self.host_name,
            host_prompt=self.group.get("host_prompt") or "",
            max_rounds=self.max_rounds,
            max_members_per_round=self.max_members_per_round,
            route_score_threshold=self.route_score_threshold,
            allow_final_reply=self.summarize,
        )

    # ── 生命周期 ─────────────────────────────────────────────────

    # 兼容 TaskManager / hooks 读取的旧字段名，内部统一走 TokenMeter
    @property
    def total_input_tokens(self) -> int:
        return self.tokens.input

    @property
    def total_output_tokens(self) -> int:
        return self.tokens.output

    @property
    def total_cache_read_tokens(self) -> int:
        return self.tokens.cache_read

    @property
    def total_cache_creation_tokens(self) -> int:
        return self.tokens.cache_creation

    @property
    def billed_input_tokens(self) -> int:
        return self.tokens.billed_input

    @property
    def billed_output_tokens(self) -> int:
        return self.tokens.billed_output

    def interrupt(self) -> None:
        self._interrupt.set()

    @property
    def interrupted(self) -> bool:
        return self._interrupt.is_set()

    # ── 主循环 ───────────────────────────────────────────────────

    async def run(self, messages: list[dict]) -> AsyncGenerator[dict, None]:
        self._started_at = time.monotonic()
        self.timeline = list(messages or [])

        # @ 指定成员：显式列表优先，为空时对用户原文做 @名称 兜底扫描
        direct_members = list(self._direct_members)
        if not direct_members:
            direct_members = _scan_mentions_in_text(
                self._current_user_question(), self.members
            )

        if self.plan_draft_id:
            async for event in self._run_plan_draft_compile():
                yield event
            return

        if self.approved_plan_id:
            async for event in self._run_approved_plan():
                yield event
            return

        if self.collaboration_mode == "plan":
            if self.host_loop_mode == "react" and not direct_members:
                async for event in self._run_react_planning_mode():
                    yield event
            else:
                async for event in self._run_planning_mode(direct_members):
                    yield event
            return

        if not self.provider and not direct_members:
            yield {"type": EventType.ERROR, "message": "群聊主持人未配置可用模型"}
            return

        if self.host_loop_mode == "react" and not direct_members:
            async for event in self._run_react_discussion():
                yield event
            return

        try:
            final_text = ""
            stop_reason = ""
            while self._rounds_used < self.max_rounds:
                if self.interrupted:
                    yield self._interrupted_event()
                    return

                self._rounds_used += 1
                round_no = self._rounds_used

                direct = bool(direct_members)
                if direct:
                    # 用户 @ 指定了成员：跳过主持人 LLM 路由，直接派发
                    handoffs = self._build_direct_handoffs(direct_members)
                    dropped: list[dict] = []
                    direct_members = []
                else:
                    plan = await self._router.plan(
                        self.timeline,
                        round_no=round_no,
                        prev_outputs=self._last_round_outputs,
                        task_summaries=await self.storage.list_run_group_tasks(
                            self.task_id
                        ),
                    )
                    self._absorb_response(plan.response)
                    self._llm_calls += 1

                    if self.interrupted:
                        yield self._interrupted_event()
                        return

                    if plan.finish or not plan.handoffs:
                        stop_reason = "finish"
                        # 关闭「最终答复」时丢弃主持人自己写的收尾内容，只保留成员发言；
                        # 但本轮没有任何成员开口时仍需兜底，否则用户会拿到空回复。
                        if self.summarize or not self._spoken_members:
                            final_text = plan.reply or plan.text
                        if not plan.reply and plan.low_score_only:
                            # 模型本想派发但全员分数不达标：忽略 preamble 文本，让主持人自己回答
                            stop_reason = "below_threshold"
                            if self.summarize or not self._spoken_members:
                                final_text = await self._answer_directly(round_no)
                        break
                    handoffs = plan.handoffs[: self.max_members_per_round]
                    dropped = plan.dropped

                if not direct:
                    handoffs = await self._prepare_coordinator_tasks(
                        handoffs, round_no
                    )
                    if not handoffs:
                        stop_reason = "no_tasks"
                        yield {
                            "type": EventType.GROUP_NOTICE,
                            "round": round_no,
                            "message": "没有可执行的派发；任务可能已完成或重复。",
                        }
                        break

                yield {
                    "type": EventType.ROUND_START,
                    "round": round_no,
                    "max_rounds": self.max_rounds,
                }
                yield {
                    "type": EventType.ROUTE,
                    "round": round_no,
                    "speaker": HOST_SPEAKER,
                    "speaker_name": self.host_name,
                    "threshold": None if direct else self.route_score_threshold,
                    "direct": direct,
                    "members": [
                        {
                            "id": h["member"],
                            "name": h.get("member_name", h["member"]),
                            "score": None if direct else h.get("score"),
                        }
                        for h in handoffs
                    ],
                    "skipped": [
                        {
                            "id": d.get("member"),
                            "name": d.get("member_name"),
                            "score": d.get("score"),
                        }
                        for d in dropped
                    ],
                    "instructions": [h.get("instruction", "") for h in handoffs],
                }

                results = None
                async for item in self._run_round_parallel(handoffs, round_no):
                    if item.get("type") == _ROUND_DONE:
                        results = item.get("results") or []
                    else:
                        yield item

                if results is None:
                    stop_reason = "aborted"
                    break

                await self._commit_round([
                    item for item in results if not item.get("persisted")
                ])
                self._last_round_outputs = [
                    {
                        "member": r.get("member"),
                        "name": r.get("name"),
                        "text": r.get("text") or "",
                    }
                    for r in results
                    if (r.get("text") or "").strip()
                ]

                if self.interrupted:
                    yield self._interrupted_event()
                    return

                if direct:
                    # @ 直接指派：成员答完即结束，不再进入下一轮
                    stop_reason = "direct"
                    break
            else:
                stop_reason = "max_rounds"

            if stop_reason == "max_rounds":
                yield {
                    "type": EventType.GROUP_NOTICE,
                    "round": self._rounds_used,
                    "message": f"已达最大讨论轮数 {self.max_rounds}，停止派发。",
                }

            if not final_text and self._should_emit_final(stop_reason):
                final_text = await self._final_summary()

            if final_text:
                await self._emit_and_save_host(final_text)
                yield {
                    "type": EventType.HOST_MESSAGE,
                    "speaker": HOST_SPEAKER,
                    "speaker_name": self.host_name,
                    "content": final_text,
                    "round": self._rounds_used,
                }
                self.timeline.append(
                    self._timeline_item(HOST_SPEAKER, self.host_name, final_text)
                )

            yield self._done_event()

        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            _log.exception("群聊执行失败 session=%s", self.session_id)
            if self.plan_draft_id:
                try:
                    await self.storage.update_group_plan_draft(
                        self.plan_draft_id,
                        "retry_pending",
                        error_code="internal_error",
                        error_message=str(exc),
                    )
                except Exception:  # noqa: BLE001
                    _log.exception(
                        "群计划草稿失败状态写入失败 draft=%s",
                        self.plan_draft_id,
                    )
            if self.approved_plan_id:
                try:
                    tasks = await self.storage.list_group_plan_tasks(
                        self.approved_plan_id
                    )
                    for task in tasks:
                        if task.get("status") == "running":
                            await self.storage.update_group_task_status(
                                task["id"], "error", error=str(exc), finished=True
                            )
                    await self.storage.update_group_plan_status(
                        self.approved_plan_id, "failed", finished=True
                    )
                except Exception:  # noqa: BLE001
                    _log.exception("群计划失败状态写入失败 plan=%s", self.approved_plan_id)
            payload = {
                "type": EventType.ERROR,
                "message": f"群聊执行失败：{exc}",
            }
            if self.plan_draft_id:
                payload.update({
                    "code": "plan_generation_failed",
                    "reason_code": "internal_error",
                    "draft_id": self.plan_draft_id,
                    "retryable": True,
                })
            yield payload

    # ── 主持人 ReAct 循环 ────────────────────────────────────────

    async def _run_react_discussion(self) -> AsyncGenerator[dict, None]:
        """Run one group discussion through the reusable ReAct engine."""
        initial = self._router._render_plan_input(
            self.timeline,
            max(1, self._rounds_used + 1),
            [],
            await self.storage.list_run_group_tasks(self.task_id),
        )
        engine = GroupHostReactEngine(
            session_id=self.session_id,
            provider=self.provider,
            tools=self._router.react_tools(planning=False),
            system_prompt=self._router.react_system_prompt(planning=False),
            max_steps=self.host_max_steps,
            max_tokens=1600,
            action_executor=self._execute_react_discussion_actions,
        )
        engine.bind_interrupt_event(self._interrupt)

        terminal: dict | None = None
        engine_error = ""
        interrupted = False
        try:
            async for event in engine.run([{"role": "user", "content": initial}]):
                event_type = event.get("type")
                if event_type == _REACT_TERMINAL:
                    terminal = event
                elif event_type == EventType.INTERRUPTED:
                    interrupted = True
                elif event_type == EventType.ERROR and event_depth(event) == 0:
                    engine_error = str(event.get("message") or "")
                elif (
                    event_type in {
                        EventType.COORDINATOR_LLM,
                        EventType.ROUND_START,
                        EventType.ROUTE,
                        EventType.GROUP_NOTICE,
                        EventType.MEMBER_TURN_START,
                        EventType.MEMBER_TURN_END,
                    }
                    or event_depth(event) > 0
                ):
                    yield event
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._absorb_host_engine(engine)
            _log.exception("群聊 ReAct 讨论失败 session=%s", self.session_id)
            yield {"type": EventType.ERROR, "message": f"群聊 ReAct 执行失败：{exc}"}
            return

        self._absorb_host_engine(engine)
        if interrupted:
            yield self._interrupted_event()
            return

        if engine_error:
            yield {
                "type": EventType.GROUP_NOTICE,
                "round": self._rounds_used,
                "message": (
                    f"主持人 ReAct 已停止：{engine_error}"
                    if "Max steps" not in engine_error
                    else f"主持人 ReAct 已达到最大步数 {self.host_max_steps}。"
                ),
            }

        final_text = str((terminal or {}).get("final_text") or "").strip()
        if not final_text:
            final_text = engine.final_text.strip()
        if not self.summarize and self._spoken_members:
            final_text = ""
        if not final_text and not self._spoken_members:
            final_text = await self._answer_directly(max(1, self._rounds_used))
        if not final_text and self._should_emit_final("react_finish"):
            final_text = await self._final_summary()

        if final_text:
            await self._emit_and_save_host(final_text)
            yield {
                "type": EventType.HOST_MESSAGE,
                "speaker": HOST_SPEAKER,
                "speaker_name": self.host_name,
                "content": final_text,
                "round": self._rounds_used,
                "loop_mode": "react",
            }
            self.timeline.append(
                self._timeline_item(HOST_SPEAKER, self.host_name, final_text)
            )

        yield self._done_event()

    async def _run_react_planning_mode(self) -> AsyncGenerator[dict, None]:
        """Run read-only ReAct research and require a structured plan proposal."""
        if not self.provider:
            yield {"type": EventType.ERROR, "message": "群聊主持人未配置可用模型"}
            return

        self._react_research_outputs = []
        self._react_plan_ready = None
        user_input = (
            self._router._render_timeline(self.timeline)
            + "\n\n## 开始规划调研\n"
            "先判断是否需要成员只读调研；需要时调用 assign_task（可多位）或 ask_bot，"
            "调研充分后调用 propose_group_plan。"
        )
        engine = GroupHostReactEngine(
            session_id=self.session_id,
            provider=self.provider,
            tools=self._router.react_tools(planning=True),
            system_prompt=self._router.react_system_prompt(planning=True),
            max_steps=self.host_max_steps,
            max_tokens=PLAN_PROPOSAL_MAX_TOKENS,
            action_executor=self._execute_react_planning_actions,
            planning=True,
        )
        engine.bind_interrupt_event(self._interrupt)

        engine_error = ""
        interrupted = False
        try:
            async for event in engine.run([{"role": "user", "content": user_input}]):
                event_type = event.get("type")
                if event_type == EventType.PLAN_READY:
                    self._react_plan_ready = event
                elif event_type == EventType.INTERRUPTED:
                    interrupted = True
                elif event_type == EventType.ERROR and event_depth(event) == 0:
                    engine_error = str(event.get("message") or "")
                elif (
                    event_type in {
                        EventType.COORDINATOR_LLM,
                        EventType.ROUND_START,
                        EventType.ROUTE,
                        EventType.GROUP_NOTICE,
                        EventType.MEMBER_TURN_START,
                        EventType.MEMBER_TURN_END,
                    }
                    or event_depth(event) > 0
                ):
                    yield event
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._absorb_host_engine(engine)
            _log.exception("群聊 ReAct 规划失败 session=%s", self.session_id)
            try:
                draft = await self.storage.create_group_plan_draft(
                    session_id=self.session_id,
                    source_task_id=self.task_id,
                    source_user_message_id=self.turn_user_message_id,
                    research_outputs=list(self._react_research_outputs),
                )
                await self.storage.update_group_plan_draft(
                    draft["id"],
                    "retry_pending",
                    error_code="react_planning_failed",
                    error_message=str(exc),
                )
            except Exception:  # noqa: BLE001
                _log.exception("群聊 ReAct 规划失败草稿写入失败 session=%s", self.session_id)
            yield {
                "type": EventType.ERROR,
                "message": f"群聊 ReAct 规划失败：{exc}",
                "code": "plan_generation_failed",
                "reason_code": "react_planning_failed",
                "retryable": True,
            }
            return

        self._absorb_host_engine(engine)
        if interrupted:
            yield self._interrupted_event()
            return
        if self._react_plan_ready:
            yield self._react_plan_ready
            yield self._done_event()
            return

        research_outputs = list(self._react_research_outputs)
        try:
            draft = await self.storage.create_group_plan_draft(
                session_id=self.session_id,
                source_task_id=self.task_id,
                source_user_message_id=self.turn_user_message_id,
                research_outputs=research_outputs,
            )
        except Exception as exc:  # noqa: BLE001
            _log.exception("群计划草稿保存失败 session=%s", self.session_id)
            yield {
                "type": EventType.ERROR,
                "message": f"群计划草稿保存失败：{exc}",
                "code": "plan_draft_save_failed",
                "retryable": False,
            }
            return

        if engine_error:
            yield {
                "type": EventType.GROUP_NOTICE,
                "round": self._rounds_used,
                "message": (
                    f"主持人 ReAct 规划已进入修复回退：{engine_error}"
                    if "Max steps" not in engine_error
                    else f"主持人 ReAct 已达到最大步数 {self.host_max_steps}，尝试修复计划。"
                ),
            }
        async for event in self._compile_plan_proposal(
            self._timeline_without_research(research_outputs),
            research_outputs,
            draft,
        ):
            yield event

    async def _execute_react_discussion_actions(self, tool_calls):
        async for event in self._execute_react_actions(tool_calls, planning=False):
            yield event

    async def _execute_react_planning_actions(self, tool_calls):
        async for event in self._execute_react_actions(tool_calls, planning=True):
            yield event

    async def _execute_react_actions(self, tool_calls, *, planning: bool):
        """Translate one controlled host tool batch into group events/results."""
        inspect_results: dict[str, str] = {}
        actionable = []
        for call in tool_calls:
            if call.name == CAPABILITY_INSPECT_TOOL_NAME:
                args = self._router._coerce_args(call.input)
                inspect_results[call.id] = capability_payload_json(
                    inspect_capability_payload(self.members, args.get("member"))
                )
            else:
                actionable.append(call)

        tool_results: list[dict] = []
        has_error = False

        def add_result(call, content: str, *, error: bool = False) -> None:
            nonlocal has_error
            tool_results.append({
                "type": "tool_result",
                "tool_use_id": call.id,
                "content": str(content),
            })
            has_error = has_error or error

        for call in tool_calls:
            if call.id in inspect_results:
                add_result(call, inspect_results[call.id])

        plan_calls = [
            call for call in actionable
            if call.name == PROPOSE_GROUP_PLAN_TOOL_NAME
        ]
        if planning and plan_calls:
            if len(actionable) > 1:
                for call in actionable:
                    add_result(
                        call,
                        "提交计划时必须单独调用 propose_group_plan，"
                        "不能与派发或追问混在同一步。",
                        error=True,
                    )
                yield _Value(HostActionResult(tool_results, has_error=True))
                return
            plan, error = self._router.parse_group_plan_call(actionable)
            if plan is None:
                add_result(plan_calls[0], f"计划校验失败：{error}", error=True)
                yield _Value(HostActionResult(tool_results, has_error=True))
                return
            plan_ready, save_error = await self._save_react_group_plan(plan)
            if plan_ready is None:
                add_result(plan_calls[0], f"计划保存失败：{save_error}", error=True)
                yield _Value(HostActionResult(tool_results, has_error=True))
                return
            add_result(plan_calls[0], "群计划已提交，等待用户批准。")
            yield _Value(HostActionResult(
                tool_results,
                terminal={
                    **plan_ready,
                    "stop_reason": "plan",
                },
            ))
            return

        parsed = self._router.parse_tool_calls(actionable)
        if not planning and parsed.requested_finish:
            for call in actionable:
                if call.name == FINISH_TOOL_NAME:
                    add_result(call, "讨论已结束。")
                else:
                    add_result(
                        call,
                        "同一响应已调用 finish_discussion，任务派发被忽略。",
                        error=True,
                    )
            self._tool_calls += len(actionable)
            yield _Value(HostActionResult(
                tool_results,
                has_error=has_error,
                terminal={
                    "type": _REACT_TERMINAL,
                    "stop_reason": "finish",
                    "final_text": parsed.reply,
                },
            ))
            return

        handoffs = list(parsed.handoffs)
        if planning:
            for handoff in handoffs:
                handoff["planning_mode"] = True
                instruction = str(handoff.get("instruction") or "").strip()
                handoff["instruction"] = (
                    "只读调研，不要修改文件、执行命令或脚本。"
                    "请只输出不超过 3500 字的紧凑调研简报，固定使用以下标题："
                    "## 已核实事实、## 数据缺口、## 风险与依赖、"
                    "## 建议步骤、## 验收要点。"
                    "每条事实必须带来源；不要输出完整最终报告、长篇表格或计划 ID。\n\n"
                    + instruction
                )

        wave_results: list[dict] = []
        wave_reason = ""
        if handoffs:
            async for event in self._run_react_wave(handoffs, planning=planning):
                if isinstance(event, _Value):
                    wave_results = event.value.get("results") or []
                    wave_reason = str(event.value.get("reason") or "")
                else:
                    yield event

        prepared_by_member = {
            str(item.get("member")): item
            for item in handoffs
            if item.get("group_task_id")
        }
        result_by_task = {
            str(item.get("group_task_id")): item
            for item in wave_results
            if item.get("group_task_id")
        }
        handoff_by_member = {
            str(item.get("member")): item for item in handoffs
        }

        for call in actionable:
            if call.name not in {
                ASSIGN_TASK_TOOL_NAME,
                ASK_BOT_TOOL_NAME,
                FINISH_TOOL_NAME,
                PROPOSE_GROUP_PLAN_TOOL_NAME,
            }:
                add_result(call, f"不支持的主持人工具：{call.name}", error=True)
                continue
            if call.name == FINISH_TOOL_NAME:
                add_result(
                    call,
                    "规划模式没有 finish_discussion；请提交计划。"
                    if planning else "讨论已结束。",
                    error=planning,
                )
                continue
            if call.name == PROPOSE_GROUP_PLAN_TOOL_NAME:
                add_result(call, "planning 模式下不能在派发同一响应中提交计划。", error=True)
                continue
            args = self._router._coerce_args(call.input)
            member = self._router.resolve_member(args.get("member"))
            member_id = str((member or {}).get("id") or args.get("member") or "")
            handoff = handoff_by_member.get(member_id)
            prepared = prepared_by_member.get(member_id)
            task = result_by_task.get(str((prepared or {}).get("group_task_id")))
            if not handoff or not prepared or task is None:
                add_result(
                    call,
                    (
                        "任务未执行：成员无效、重复派发、能力预检失败"
                        + ("，或已达到最大讨论轮数。" if wave_reason == "max_rounds" else "。")
                    ),
                    error=True,
                )
                continue
            payload = {
                "task_id": prepared.get("group_task_id"),
                "member": member_id,
                "member_name": (member or {}).get("name") or member_id,
                "status": "error" if task.get("error") else "done",
                "result": str(task.get("text") or "")[:_REFERENCE_MAX_CHARS],
                "error": task.get("error") or "",
            }
            add_result(
                call,
                json.dumps(payload, ensure_ascii=False),
                error=bool(task.get("error")),
            )

        if not actionable and not inspect_results:
            has_error = True
        self._tool_calls += len(actionable)
        yield _Value(HostActionResult(tool_results, has_error=has_error))

    async def _run_react_wave(
        self, handoffs: list[dict], *, planning: bool,
    ) -> AsyncGenerator:
        if self._rounds_used >= self.max_rounds:
            yield _Value({"results": [], "reason": "max_rounds"})
            return

        prepared = await self._prepare_coordinator_tasks(
            handoffs[: self.max_members_per_round],
            self._rounds_used + 1,
        )
        if not prepared:
            yield _Value({"results": [], "reason": "no_tasks"})
            return
        prepared_by_member = {
            str(item.get("member")): item for item in prepared
        }
        for handoff in handoffs:
            prepared_item = prepared_by_member.get(str(handoff.get("member")))
            if prepared_item:
                handoff.update(prepared_item)

        self._rounds_used += 1
        round_no = self._rounds_used
        yield {
            "type": EventType.ROUND_START,
            "round": round_no,
            "max_rounds": self.max_rounds,
            **({"planning": True} if planning else {}),
        }
        yield {
            "type": EventType.ROUTE,
            "round": round_no,
            "speaker": HOST_SPEAKER,
            "speaker_name": self.host_name,
            "threshold": self.route_score_threshold,
            "direct": False,
            **({"planning": True} if planning else {}),
            "members": [
                {
                    "id": item["member"],
                    "name": item.get("member_name", item["member"]),
                    "score": item.get("score"),
                }
                for item in prepared
            ],
            "skipped": [],
            "instructions": [item.get("instruction", "") for item in prepared],
        }

        results = None
        async for event in self._run_round_parallel(prepared, round_no):
            if event.get("type") == _ROUND_DONE:
                results = event.get("results") or []
            else:
                yield event
        results = results or []
        await self._commit_round([
            item for item in results if not item.get("persisted")
        ])
        self._last_round_outputs = [
            {
                "member": item.get("member"),
                "name": item.get("name"),
                "text": item.get("text") or "",
            }
            for item in results
            if str(item.get("text") or "").strip()
        ]
        if planning:
            self._react_research_outputs.extend([
                {
                    "member": item.get("member"),
                    "name": item.get("name"),
                    "text": compact_research_text(
                        item.get("text") or "", RESEARCH_BRIEF_MAX_CHARS
                    ),
                }
                for item in results
                if str(item.get("text") or "").strip()
            ])
        yield _Value({"results": results, "reason": ""})

    async def _save_react_group_plan(self, plan) -> tuple[dict | None, str]:
        draft = None
        try:
            draft = await self.storage.create_group_plan_draft(
                session_id=self.session_id,
                source_task_id=self.task_id,
                source_user_message_id=self.turn_user_message_id,
                research_outputs=list(self._react_research_outputs),
            )
            path = plan_file_path(self.session_id, self.task_id)
            rel = plan_relpath(self.session_id, self.task_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(plan.to_markdown().strip(), encoding="utf-8")
            saved = await self.storage.save_group_plan(
                self.session_id,
                self.task_id,
                plan,
                rel,
                source_user_message_id=self.turn_user_message_id,
            )
            await self.storage.update_group_plan_draft(
                draft["id"], "completed", plan_id=saved["id"]
            )
            return self._plan_ready_event(saved, plan), ""
        except Exception as exc:  # noqa: BLE001
            _log.exception("ReAct 群计划保存失败 session=%s", self.session_id)
            if draft:
                try:
                    await self.storage.update_group_plan_draft(
                        draft["id"],
                        "retry_pending",
                        error_code="plan_save_failed",
                        error_message=str(exc),
                    )
                except Exception:  # noqa: BLE001
                    _log.exception("ReAct 群计划草稿状态写入失败 draft=%s", draft["id"])
            return None, str(exc)

    def _absorb_host_engine(self, engine) -> None:
        self.tokens.add_usage(
            input_tokens=engine.tokens.input,
            output_tokens=engine.tokens.output,
            cache_read_tokens=engine.tokens.cache_read,
            cache_creation_tokens=engine.tokens.cache_creation,
        )
        self._llm_calls += int(getattr(engine, "_llm_call_count", 0) or 0)

    # ── 轮次执行（同轮并行隔离） ─────────────────────────────────

    async def _run_round_parallel(
        self, handoffs: list[dict], round_no: int,
    ) -> AsyncGenerator[dict, None]:
        """并行执行一轮成员发言。

        - 先统一发出本轮所有 member_turn_start（前端同时出现多个成员气泡）
        - 成员事件经同一队列合流，边取边 yield，保证 SSE 实时性
        - 结束后按派发顺序返回结果（内部事件 _ROUND_DONE）
        """
        queue: "asyncio.Queue[dict]" = asyncio.Queue()
        starts: list[dict] = []
        tasks: list[asyncio.Task] = []

        for handoff in handoffs:
            member = self._resolve_member(handoff["member"])
            if not member:
                continue
            delegate_id = f"member_{uuid.uuid4().hex[:10]}"
            speaker = member["id"]
            speaker_name = member.get("name") or speaker
            avatar = member.get("avatar") or ""
            starts.append({
                "type": EventType.MEMBER_TURN_START,
                "round": round_no,
                "speaker": speaker,
                "speaker_name": speaker_name,
                "avatar": avatar,
                "delegate_id": delegate_id,
                "depth": 1,
                "instruction": handoff.get("instruction", ""),
                "group_task_id": handoff.get("group_task_id"),
                "plan_step_id": handoff.get("plan_step_id"),
            })
            task_id = handoff.get("group_task_id")
            if task_id and self.storage:
                await self.storage.update_group_task_status(
                    task_id, "running", started=True
                )
            tasks.append(asyncio.ensure_future(
                self._member_worker(
                    member, handoff, queue, delegate_id, round_no,
                )
            ))

        if not tasks:
            yield {"type": _ROUND_DONE, "results": []}
            return

        for event in starts:
            yield event
        if self.approved_plan_id and any(
            event.get("group_task_id") for event in starts
        ):
            yield await self._plan_progress_event()

        results: dict[str, dict] = {}
        pending = len(tasks)
        try:
            while pending > 0:
                item = await queue.get()
                if item.get("type") == _MEMBER_DONE:
                    pending -= 1
                    if item.get("group_task_id"):
                        await self._persist_task_result(item)
                        item["persisted"] = True
                        if self.approved_plan_id:
                            yield await self._plan_progress_event()
                    results[item["delegate_id"]] = item
                else:
                    yield item
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

        ordered = [results[e["delegate_id"]] for e in starts if e["delegate_id"] in results]
        yield {"type": _ROUND_DONE, "results": ordered}

    async def _run_planning_mode(self, direct_members: list[dict]) -> AsyncGenerator[dict, None]:
        """Run one read-only research wave, then ask for a structured plan."""
        if not self.provider:
            yield {"type": EventType.ERROR, "message": "群聊主持人未配置可用模型"}
            return

        round_no = 1
        handoffs: list[dict] = []
        dropped: list[dict] = []
        if direct_members:
            handoffs = self._build_direct_handoffs(direct_members)
        else:
            decision = await self._router.plan(
                self.timeline,
                round_no=round_no,
                prev_outputs=[],
                task_summaries=[],
            )
            self._absorb_response(decision.response)
            self._llm_calls += 1
            handoffs = [
                value for value in decision.handoffs
                if value.get("action", "assign") == "assign"
            ][: self.max_members_per_round]
            dropped = decision.dropped

        for handoff in handoffs:
            handoff["planning_mode"] = True
            instruction = str(handoff.get("instruction") or "").strip()
            handoff["instruction"] = (
                "只读调研，不要修改文件、执行命令或脚本。"
                "请只输出不超过 3500 字的紧凑调研简报，固定使用以下标题："
                "## 已核实事实、## 数据缺口、## 风险与依赖、"
                "## 建议步骤、## 验收要点。"
                "每条事实必须带来源；不要输出完整最终报告、长篇表格或计划 ID。\n\n"
                + instruction
            )

        research_outputs: list[dict] = []
        if handoffs:
            self._rounds_used = round_no
            yield {
                "type": EventType.ROUND_START,
                "round": round_no,
                "max_rounds": 1,
                "planning": True,
            }
            yield {
                "type": EventType.ROUTE,
                "round": round_no,
                "speaker": HOST_SPEAKER,
                "speaker_name": self.host_name,
                "threshold": self.route_score_threshold,
                "direct": bool(direct_members),
                "planning": True,
                "members": [
                    {
                        "id": value["member"],
                        "name": value.get("member_name", value["member"]),
                        "score": value.get("score"),
                    }
                    for value in handoffs
                ],
                "skipped": dropped,
                "instructions": [value.get("instruction", "") for value in handoffs],
            }
            results = None
            async for item in self._run_round_parallel(handoffs, round_no):
                if item.get("type") == _ROUND_DONE:
                    results = item.get("results") or []
                else:
                    yield item
            if self.interrupted:
                yield self._interrupted_event()
                return
            results = results or []
            await self._commit_round(results)
            research_outputs = [
                {
                    "member": item.get("member"),
                    "name": item.get("name"),
                    "text": compact_research_text(
                        item.get("text") or "", RESEARCH_BRIEF_MAX_CHARS
                    ),
                }
                for item in results
                if str(item.get("text") or "").strip()
            ]

        proposal_timeline = (
            self.timeline[:-len(research_outputs)]
            if research_outputs
            else self.timeline
        )
        try:
            draft = await self.storage.create_group_plan_draft(
                session_id=self.session_id,
                source_task_id=self.task_id,
                source_user_message_id=self.turn_user_message_id,
                research_outputs=research_outputs,
            )
        except Exception as exc:  # noqa: BLE001
            _log.exception("群计划草稿保存失败 session=%s", self.session_id)
            yield {
                "type": EventType.ERROR,
                "message": f"群计划草稿保存失败：{exc}",
                "code": "plan_draft_save_failed",
                "retryable": False,
            }
            return
        async for event in self._compile_plan_proposal(
            proposal_timeline, research_outputs, draft
        ):
            yield event

    async def _run_plan_draft_compile(self) -> AsyncGenerator[dict, None]:
        """Retry only plan compilation against persisted research."""
        if not self.provider:
            yield {"type": EventType.ERROR, "message": "群聊主持人未配置可用模型"}
            return
        draft = await self.storage.get_group_plan_draft(self.plan_draft_id)
        if not draft:
            yield {
                "type": EventType.ERROR,
                "message": "群计划草稿不存在",
                "code": "plan_generation_failed",
                "reason_code": "draft_missing",
                "retryable": False,
            }
            return
        research_outputs = list(draft.get("research_outputs") or [])
        proposal_timeline = self._timeline_without_research(research_outputs)
        async for event in self._compile_plan_proposal(
            proposal_timeline, research_outputs, draft
        ):
            yield event

    async def _compile_plan_proposal(
        self,
        timeline: list[dict],
        research_outputs: list[dict],
        draft: dict,
    ) -> AsyncGenerator[dict, None]:
        draft_id = str(draft["id"])
        await self.storage.update_group_plan_draft(draft_id, "compiling")
        proposal = await self._router.propose_group_plan(
            timeline, research_outputs
        )
        for response in proposal.responses:
            self._absorb_response(response)
        self._llm_calls += max(1, len(proposal.diagnostics))
        for diagnostic in proposal.diagnostics:
            yield {
                "type": EventType.COORDINATOR_LLM,
                "purpose": "propose_group_plan",
                **diagnostic,
            }
        if proposal.plan is None:
            reason_code = proposal.error_code or "plan_generation_failed"
            message = proposal.error or "未返回有效计划"
            await self.storage.update_group_plan_draft(
                draft_id,
                "retry_pending",
                error_code=reason_code,
                error_message=message,
            )
            yield {
                "type": EventType.ERROR,
                "message": f"群计划生成失败：{message}",
                "code": "plan_generation_failed",
                "reason_code": reason_code,
                "draft_id": draft_id,
                "retryable": True,
            }
            return

        try:
            path = plan_file_path(self.session_id, self.task_id)
            rel = plan_relpath(self.session_id, self.task_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(proposal.plan.to_markdown().strip(), encoding="utf-8")
            saved = await self.storage.save_group_plan(
                self.session_id,
                self.task_id,
                proposal.plan,
                rel,
                source_user_message_id=draft.get("source_user_message_id"),
            )
        except Exception as exc:  # noqa: BLE001
            try:
                path.unlink(missing_ok=True)
            except (OSError, UnboundLocalError):
                pass
            _log.exception("群计划保存失败 session=%s", self.session_id)
            await self.storage.update_group_plan_draft(
                draft_id,
                "retry_pending",
                error_code="plan_save_failed",
                error_message=str(exc),
            )
            yield {
                "type": EventType.ERROR,
                "message": f"群计划保存失败：{exc}",
                "code": "plan_generation_failed",
                "reason_code": "plan_save_failed",
                "draft_id": draft_id,
                "retryable": True,
            }
            return

        await self.storage.update_group_plan_draft(
            draft_id, "completed", plan_id=saved["id"]
        )
        yield self._plan_ready_event(saved, proposal.plan)
        yield self._done_event()

    def _timeline_without_research(
        self, research_outputs: list[dict],
    ) -> list[dict]:
        signatures = {
            (
                str(item.get("member") or ""),
                str(item.get("text") or "").strip()[:120],
            )
            for item in research_outputs
        }
        result: list[dict] = []
        for item in self.timeline:
            signature = (
                str(item.get("speaker") or ""),
                str(item.get("content") or "").strip()[:120],
            )
            if signature in signatures:
                continue
            result.append(item)
        return result

    @staticmethod
    def _plan_ready_event(saved: dict, plan) -> dict:
        return {
            "type": EventType.PLAN_READY,
            "path": saved["markdown_path"],
            "overview": plan.overview,
            "plan_id": saved["id"],
            "plan_kind": "group",
            "status": saved["status"],
            "version": saved["version"],
            "steps": [
                {
                    "id": step.id,
                    "title": step.title,
                    "assignee_agent_id": step.assignee_agent_id,
                    "depends_on": list(step.depends_on),
                    "requirements": step.requirements.to_dict(),
                    "produces": list(step.produces),
                    "status": "waiting",
                }
                for step in plan.steps
            ],
        }

    async def _run_approved_plan(self) -> AsyncGenerator[dict, None]:
        """Execute a persisted structured plan by dependency waves."""
        plan_record = await self.storage.get_group_plan(self.approved_plan_id)
        if not plan_record:
            yield {"type": EventType.ERROR, "message": "群计划不存在"}
            return
        plan = plan_record.get("plan") or {}
        source_message = (
            await self.storage.get_message(
                plan_record.get("source_user_message_id") or ""
            )
            if plan_record.get("source_user_message_id")
            else None
        )
        source_question = str(
            (source_message or {}).get("content") or plan.get("overview") or ""
        ).strip()
        steps = plan.get("steps") or []
        await self.storage.update_group_plan_status(
            self.approved_plan_id, "running", run_task_id=self.task_id
        )
        await self.storage.create_group_plan_tasks(
            plan_id=self.approved_plan_id,
            session_id=self.session_id,
            run_task_id=self.task_id,
            plan=plan,
        )
        for task in await self.storage.list_group_plan_tasks(self.approved_plan_id):
            if task.get("status") == "done" and task.get("result_text"):
                self._task_results[str(task["id"])] = task
        yield await self._plan_progress_event()

        round_no = 0
        while not self.interrupted:
            tasks = await self.storage.list_group_plan_tasks(self.approved_plan_id)
            by_step = {
                str(task.get("step_id")): task
                for task in tasks
                if task.get("step_id")
            }
            states = plan_step_states(steps, by_step)
            blocked_changed = False
            for step_id, state in states.items():
                task = by_step.get(step_id)
                if (
                    state == "blocked"
                    and task
                    and task.get("status") == "waiting"
                ):
                    await self.storage.update_group_task_status(
                        task["id"], "blocked", finished=True
                    )
                    blocked_changed = True
            if blocked_changed:
                yield await self._plan_progress_event()
            ready = ready_step_ids(steps, states)[: self.max_members_per_round]
            if not ready:
                break

            round_no += 1
            self._rounds_used = round_no
            handoffs: list[dict] = []
            preflight_notices: list[dict] = []
            step_by_id = {
                str(step.get("id")): step
                for step in steps
                if step.get("id")
            }
            for step_id in ready:
                step = next(
                    item for item in steps if str(item.get("id")) == step_id
                )
                task = by_step[step_id]
                member = self._resolve_member(task["assignee_agent_id"])
                if member is None:
                    error_text = "capability_mismatch: assignee is not a group member"
                    await self.storage.update_group_task_status(
                        task["id"], "error", error=error_text, finished=True
                    )
                    preflight_notices.append({
                        "type": EventType.GROUP_NOTICE,
                        "plan_id": self.approved_plan_id,
                        "message": f"步骤 {step_id} 能力预检失败：{error_text}",
                        "code": "capability_mismatch",
                    })
                    continue
                try:
                    requirements = ExecutionRequirements.from_mapping(
                        step.get("requirements")
                    )
                except ValueError as exc:
                    error_text = f"invalid_requirements: {exc}"
                    await self.storage.update_group_task_status(
                        task["id"], "error", error=error_text, finished=True
                    )
                    preflight_notices.append({
                        "type": EventType.GROUP_NOTICE,
                        "plan_id": self.approved_plan_id,
                        "message": f"步骤 {step_id} 要求格式无效：{exc}",
                        "code": "invalid_requirements",
                    })
                    continue
                preflight_errors = validate_execution_requirements(
                    member,
                    requirements,
                    available_artifacts=_upstream_artifacts(step, step_by_id),
                    require_existing_available_paths=True,
                )
                if preflight_errors:
                    error_text = capability_error_text(preflight_errors)
                    first_code = preflight_errors[0].get(
                        "code", "capability_mismatch"
                    )
                    await self.storage.update_group_task_status(
                        task["id"], "error", error=error_text, finished=True
                    )
                    preflight_notices.append({
                        "type": EventType.GROUP_NOTICE,
                        "plan_id": self.approved_plan_id,
                        "message": f"步骤 {step_id} 能力预检失败：{error_text}",
                        "code": first_code,
                    })
                    continue
                dependency_task_ids = [
                    by_step[dep]["id"]
                    for dep in step.get("depends_on") or []
                    if dep in by_step
                ]
                handoffs.append({
                    "action": "assign",
                    "member": task["assignee_agent_id"],
                    "member_name": (
                        (member or {}).get("name")
                        or task["assignee_agent_id"]
                    ),
                    "title": task["title"],
                    "instruction": task["instruction"],
                    "expected_output": task.get("expected_output") or "",
                    "acceptance": step.get("acceptance") or "",
                    "include_task_ids": dependency_task_ids,
                    "group_task_id": task["id"],
                    "plan_step_id": step_id,
                    "score": 1.0,
                    "source_question": source_question,
                })

            if preflight_notices:
                yield await self._plan_progress_event()
                for notice in preflight_notices:
                    yield notice
            if not handoffs:
                continue

            yield {
                "type": EventType.ROUND_START,
                "round": round_no,
                "max_rounds": len(steps),
                "plan_id": self.approved_plan_id,
            }
            yield {
                "type": EventType.ROUTE,
                "round": round_no,
                "speaker": HOST_SPEAKER,
                "speaker_name": "计划调度器",
                "threshold": None,
                "direct": True,
                "plan_id": self.approved_plan_id,
                "members": [
                    {
                        "id": value["member"],
                        "name": value.get("member_name", value["member"]),
                        "score": None,
                    }
                    for value in handoffs
                ],
                "skipped": [],
                "instructions": [value["instruction"] for value in handoffs],
            }
            results = None
            async for item in self._run_round_parallel(handoffs, round_no):
                if item.get("type") == _ROUND_DONE:
                    results = item.get("results") or []
                else:
                    yield item
            if self.interrupted:
                for handoff in handoffs:
                    current = await self.storage.get_group_task(
                        handoff["group_task_id"]
                    )
                    if current and current.get("status") in {"waiting", "running"}:
                        await self.storage.update_group_task_status(
                            handoff["group_task_id"], "interrupted", finished=True
                        )
                await self.storage.update_group_plan_status(
                    self.approved_plan_id, "interrupted", finished=True
                )
                yield await self._plan_progress_event()
                yield self._interrupted_event()
                return
            if results is None:
                await self.storage.update_group_plan_status(
                    self.approved_plan_id, "failed", finished=True
                )
                yield await self._plan_progress_event()
                yield {"type": EventType.ERROR, "message": "群计划执行中断"}
                return

        if self.interrupted:
            tasks = await self.storage.list_group_plan_tasks(self.approved_plan_id)
            for task in tasks:
                if task.get("status") in {"waiting", "running"}:
                    await self.storage.update_group_task_status(
                        task["id"], "interrupted", finished=True
                    )
            await self.storage.update_group_plan_status(
                self.approved_plan_id, "interrupted", finished=True
            )
            yield await self._plan_progress_event()
            yield self._interrupted_event()
            return

        tasks = await self.storage.list_group_plan_tasks(self.approved_plan_id)
        failed = any(task.get("status") in {"error", "blocked"} for task in tasks)
        final_status = "failed" if failed else "completed"
        await self.storage.update_group_plan_status(
            self.approved_plan_id, final_status, finished=True
        )
        yield await self._plan_progress_event()
        if failed:
            yield {
                "type": EventType.GROUP_NOTICE,
                "plan_id": self.approved_plan_id,
                "message": "群计划部分失败；依赖失败步骤的后续步骤已阻塞。",
            }

        if self.summarize and self.provider:
            final_text = await self._final_summary()
            if final_text:
                await self._emit_and_save_host(final_text)
                yield {
                    "type": EventType.HOST_MESSAGE,
                    "speaker": HOST_SPEAKER,
                    "speaker_name": self.host_name,
                    "content": final_text,
                    "round": self._rounds_used,
                    "plan_id": self.approved_plan_id,
                }
        yield self._done_event()

    async def _prepare_coordinator_tasks(
        self, handoffs: list[dict], round_no: int,
    ) -> list[dict]:
        """Persist coordinator actions and attach task IDs to the execution wave."""
        prepared: list[dict] = []
        seen_members: set[str] = set()
        run_tasks = await self.storage.list_run_group_tasks(self.task_id)
        for handoff in handoffs:
            member_id = str(handoff.get("member") or "")
            if not member_id or member_id in seen_members:
                continue
            include_ids = list(handoff.get("include_task_ids") or [])
            valid_ids: list[str] = []
            for task_id in include_ids:
                task = await self.storage.get_group_task(task_id)
                if (
                    task
                    and task.get("session_id") == self.session_id
                    and task.get("status") == "done"
                ):
                    valid_ids.append(task_id)
                    self._task_results[task_id] = task
            for ref in handoff.get("include_member_refs") or []:
                member = self._resolve_member(ref)
                member_id = str((member or {}).get("id") or ref)
                candidates = [
                    task for task in run_tasks
                    if task.get("assignee_agent_id") == member_id
                    and task.get("status") == "done"
                    and task.get("id") not in valid_ids
                ]
                if candidates:
                    latest = candidates[-1]
                    valid_ids.append(str(latest["id"]))
                    self._task_results[str(latest["id"])] = latest
            parent_id = handoff.get("parent_task_id")
            if parent_id:
                parent = await self.storage.get_group_task(parent_id)
                if (
                    not parent
                    or parent.get("session_id") != self.session_id
                    or parent.get("status") != "done"
                    or parent.get("assignee_agent_id") != member_id
                ):
                    _log.warning("忽略无效群追问 task=%r member=%r", parent_id, member_id)
                    continue
                if parent_id not in valid_ids:
                    valid_ids.insert(0, parent_id)
                self._task_results[parent_id] = parent
            title = str(handoff.get("title") or "成员任务").strip()[:200]
            instruction = str(handoff.get("instruction") or "").strip()
            duplicate = await self.storage.find_duplicate_group_task(
                self.task_id, member_id, title, instruction
            )
            if duplicate:
                _log.info("忽略重复群任务 task=%s", duplicate.get("id"))
                continue
            task = await self.storage.create_group_task(
                session_id=self.session_id,
                run_task_id=self.task_id,
                assignee_agent_id=member_id,
                title=title,
                instruction=instruction,
                expected_output=str(handoff.get("expected_output") or ""),
                depends_on=valid_ids,
                parent_task_id=parent_id,
                round_no=round_no,
            )
            value = dict(handoff)
            value["include_task_ids"] = valid_ids
            value["group_task_id"] = task["id"]
            value["plan_step_id"] = None
            prepared.append(value)
            seen_members.add(member_id)
        return prepared

    async def _persist_task_result(self, result: dict) -> None:
        task_id = result.get("group_task_id")
        if not task_id:
            return
        text = str(result.get("text") or "").strip()
        error = (
            "成员执行失败" if result.get("error") else None
        )
        message_id = ""
        if text:
            message_id = await self._save_message(
                result.get("member") or "",
                result.get("name") or result.get("member") or "",
                text,
                group_task_id=task_id,
            )
        await self.storage.update_group_task_status(
            task_id,
            "error" if result.get("error") else "done",
            result_message_id=message_id or None,
            result_text=text,
            error=error,
            finished=True,
        )
        if text:
            current = await self.storage.get_group_task(task_id)
            self._task_results[task_id] = current or {
                "id": task_id,
                "assignee_agent_id": result.get("member"),
                "result_text": text,
            }
            self.timeline.append(self._timeline_item(
                result.get("member") or "",
                result.get("name") or result.get("member") or "",
                text,
            ))
            self._spoken_members.append({
                "member": {
                    "id": result.get("member"),
                    "name": result.get("name") or result.get("member"),
                },
                "content": text,
            })

    async def _plan_progress_event(self) -> dict:
        plan = await self.storage.get_group_plan(self.approved_plan_id)
        tasks = await self.storage.list_group_plan_tasks(self.approved_plan_id)
        by_step = {
            str(task.get("step_id")): task
            for task in tasks
            if task.get("step_id")
        }
        steps = (plan or {}).get("plan", {}).get("steps") or []
        states = plan_step_states(steps, by_step)
        return {
            "type": EventType.PLAN_PROGRESS,
            "plan_id": self.approved_plan_id,
            "version": (plan or {}).get("version"),
            "status": (plan or {}).get("status") or "running",
            "overview": (plan or {}).get("overview") or "",
            "path": (plan or {}).get("markdown_path") or "",
            "steps": [
                {
                    "id": step.get("id"),
                    "title": step.get("title"),
                    "assignee_agent_id": step.get("assignee_agent_id"),
                    "depends_on": step.get("depends_on") or [],
                    "requirements": step.get("requirements") or {},
                    "produces": step.get("produces") or [],
                    "status": states.get(str(step.get("id")), "waiting"),
                    "error": (by_step.get(str(step.get("id"))) or {}).get("error"),
                }
                for step in steps
            ],
        }

    async def _member_worker(
        self, member: dict, handoff: dict, queue: "asyncio.Queue[dict]",
        delegate_id: str, round_no: int,
    ) -> None:
        """单个成员的并行执行单元：所有产出都投递到同一队列。"""
        speaker = member["id"]
        speaker_name = member.get("name") or speaker
        avatar = member.get("avatar") or ""
        text_parts: list[str] = []
        had_error = False
        ended = False
        try:
            async for event in self._run_member_turn(
                member,
                handoff,
                delegate_id=delegate_id,
                round_no=round_no,
                text_parts=text_parts,
            ):
                event_type = str(event.get("type") or "")
                if event_type == EventType.ERROR:
                    had_error = True
                elif event_type == EventType.MEMBER_TURN_END:
                    ended = True
                await queue.put(event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            _log.exception("群成员执行异常 agent=%s", speaker)
            had_error = True
            await queue.put({
                "type": EventType.ERROR,
                "round": round_no,
                "speaker": speaker,
                "speaker_name": speaker_name,
                "avatar": avatar,
                "delegate_id": delegate_id,
                "depth": 1,
                "message": f"成员 {speaker_name} 执行异常：{exc}",
            })
        finally:
            # 异常/取消导致成员引擎没能正常收尾时，补一条 end 事件关闭前端气泡
            if not ended:
                queue.put_nowait(self._member_end_event(
                    speaker, speaker_name, avatar, delegate_id,
                    error=had_error, round_no=round_no,
                ))
            queue.put_nowait({
                "type": _MEMBER_DONE,
                "delegate_id": delegate_id,
                "member": speaker,
                "name": speaker_name,
                "avatar": avatar,
                "text": "".join(text_parts).strip(),
                "error": had_error,
                "round": round_no,
                "group_task_id": handoff.get("group_task_id"),
                "plan_step_id": handoff.get("plan_step_id"),
            })

    async def _run_member_turn(
        self, member: dict, handoff: dict, *,
        delegate_id: str, round_no: int, text_parts: list[str],
    ) -> AsyncGenerator[dict, None]:
        """执行单个成员引擎，只产出事件（不落库、不写时间线）。"""
        speaker = member["id"]
        speaker_name = member.get("name") or speaker
        avatar = member.get("avatar") or ""

        config = member.get("config")
        if config is None:
            yield {
                "type": EventType.ERROR,
                "round": round_no,
                "speaker": speaker,
                "speaker_name": speaker_name,
                "avatar": avatar,
                "delegate_id": delegate_id,
                "depth": 1,
                "message": f"成员 {speaker_name} 缺少运行配置",
            }
            yield self._member_end_event(
                speaker, speaker_name, avatar, delegate_id, error=True, round_no=round_no,
            )
            return

        # 群聊不设总额度：每个成员按自己 Agent 配置的 token_budget 独立执行。
        member_budget = _as_positive_int(getattr(config, "token_budget", None), 0)
        yield {
            "type": EventType.BUDGET_STATUS,
            "round": round_no,
            "speaker": speaker,
            "speaker_name": speaker_name,
            "avatar": avatar,
            "delegate_id": delegate_id,
            "depth": 1,
            **TokenMeter().budget_snapshot(member_budget),
        }

        # 目录名不能带 `:`（Windows 非法字符），逻辑 session_id 与磁盘目录解耦
        child_session = (
            f"{self.session_id}--member-{speaker}-{round_no}-{delegate_id}"
        )
        try:
            engine = build_member_engine(
                config,
                child_session,
                self.storage,
                collaboration_mode=(
                    "readonly" if handoff.get("planning_mode") else "agent"
                ),
            )
        except Exception as exc:  # noqa: BLE001
            _log.exception("群成员引擎构建失败 agent=%s", speaker)
            yield {
                "type": EventType.ERROR,
                "round": round_no,
                "speaker": speaker,
                "speaker_name": speaker_name,
                "avatar": avatar,
                "delegate_id": delegate_id,
                "depth": 1,
                "message": f"成员 {speaker_name} 初始化失败：{exc}",
            }
            yield self._member_end_event(
                speaker, speaker_name, avatar, delegate_id, error=True, round_no=round_no,
            )
            return

        # 共享中断事件：群聊中断时成员引擎立即停止
        engine.bind_interrupt_event(self._interrupt)

        register_group_runtime_tools(
            engine=engine,
            tool_names=getattr(config, "tools", ()),
            storage=self.storage,
            session_id=self.session_id,
            current_task_id=handoff.get("group_task_id"),
        )

        member_messages = self._build_member_messages(member, handoff)
        had_error = False
        last_text_step: int | None = None

        try:
            async for event in engine.run(member_messages):
                etype = event.get("type")

                if etype == EventType.DONE:
                    break
                if etype == EventType.ERROR:
                    had_error = True
                    yield {
                        "type": EventType.ERROR,
                        "round": round_no,
                        "speaker": speaker,
                        "speaker_name": speaker_name,
                        "avatar": avatar,
                        "delegate_id": delegate_id,
                        "depth": 1,
                        "message": event.get("message", "成员执行失败"),
                    }
                    break
                if etype == EventType.INTERRUPTED:
                    yield {
                        "type": EventType.INTERRUPTED,
                        "round": round_no,
                        "speaker": speaker,
                        "speaker_name": speaker_name,
                        "avatar": avatar,
                        "delegate_id": delegate_id,
                        "depth": 1,
                    }
                    break

                # 成员气泡只保留成员自身输出。子 Agent 的 text_delta 继续透传
                # 到链路日志，但不能混入成员最终发言。
                if etype == EventType.TEXT_DELTA and event_depth(event) == 0:
                    content = str(event.get("content", ""))
                    raw_step = event.get("step")
                    try:
                        text_step = int(raw_step) if raw_step is not None else None
                    except (TypeError, ValueError):
                        text_step = None
                    if (
                        content
                        and text_parts
                        and text_step is not None
                        and last_text_step is not None
                        and text_step != last_text_step
                    ):
                        current = "".join(text_parts)
                        if not current.endswith("\n\n"):
                            text_parts.append("\n" if current.endswith("\n") else "\n\n")
                    if content:
                        text_parts.append(content)
                    if text_step is not None:
                        last_text_step = text_step
                if etype == EventType.TOOL_CALL:
                    self._tool_calls += 1

                if _should_forward_member_event(etype):
                    yield self._forward_member_event(
                        event, speaker, speaker_name, avatar, delegate_id, round_no,
                    )
        finally:
            self._absorb_child_engine(engine)

        yield self._member_end_event(
            speaker, speaker_name, avatar, delegate_id,
            error=had_error, round_no=round_no,
        )

    @staticmethod
    def _member_end_event(
        speaker: str, speaker_name: str, avatar: str, delegate_id: str,
        error: bool = False, round_no: int | None = None,
    ) -> dict:
        return {
            "type": EventType.MEMBER_TURN_END,
            "round": round_no,
            "speaker": speaker,
            "speaker_name": speaker_name,
            "avatar": avatar,
            "delegate_id": delegate_id,
            "depth": 1,
            "error": error,
        }

    @staticmethod
    def _forward_member_event(
        event: dict, speaker: str, speaker_name: str, avatar: str,
        delegate_id: str, round_no: int | None = None,
    ) -> dict:
        out = dict(event)
        out["round"] = round_no
        out["speaker"] = speaker
        out["speaker_name"] = speaker_name
        out["avatar"] = avatar
        # 已有 depth 说明来自成员内部的再委派：
        # 保留其自身层级与父节点，只把成员标识补上
        if event_depth(event) > 0:
            out["depth"] = event_depth(event) + 1
            out.setdefault("parent_delegate_id", delegate_id)
            return out

        # 成员自身事件：depth=1 表示第一层委派单元
        out["delegate_id"] = delegate_id
        out["depth"] = 1
        return out

    async def _commit_round(self, results: list[dict]) -> None:
        """按派发顺序统一落库，并写回群时间线（规避并发写库）。"""
        for item in results:
            text = (item.get("text") or "").strip()
            if not text:
                continue
            speaker = item.get("member") or ""
            name = item.get("name") or speaker
            await self._save_message(speaker, name, text)
            self.timeline.append(self._timeline_item(speaker, name, text))
            self._spoken_members.append({
                "member": {"id": speaker, "name": name},
                "content": text,
            })

    # ── 上下文构造（同轮隔离） ───────────────────────────────────

    def _build_member_messages(self, member: dict, handoff: dict) -> list[dict]:
        """构造成员输入：用户问题 + 自身历史 + 显式引用 + 本轮指令。

        同一轮其他成员的输出不会进入这里，除非主持人通过 include_task_ids 显式引用。
        """
        pairs: list[dict] = []
        question = str(
            handoff.get("source_question") or self._current_user_question()
        ).strip()
        if question:
            pairs.append({"role": "user", "content": question})
        pairs.extend(self._member_own_history(member["id"]))
        for ref in handoff.get("include_task_ids") or []:
            rendered = self._render_task_reference(ref)
            if rendered:
                pairs.append({"role": "user", "content": rendered})
        pairs.append({"role": "user", "content": self._render_instruction(handoff)})

        merged = self._merge_alternating(pairs)
        total = sum(len(m["content"]) for m in merged)
        if total > _MAX_MEMBER_CONTEXT_CHARS:
            merged = self._truncate_context(merged, _MAX_MEMBER_CONTEXT_CHARS)
        return merged

    def _current_user_question(self) -> str:
        for item in reversed(self.timeline):
            if item.get("role") == "user" or item.get("speaker") == USER_SPEAKER:
                text = self._content_text(item.get("content"))
                if text:
                    return text
        return ""

    def _member_own_history(self, member_id: str) -> list[dict]:
        """只取该成员自己的既往发言，保持跨轮次连续性。"""
        history = [
            item for item in self.timeline
            if item.get("speaker") == member_id and item.get("role") != "user"
        ]
        history = history[-_MEMBER_HISTORY_LIMIT:]
        out: list[dict] = []
        for item in history:
            text = self._content_text(item.get("content"))
            if not text:
                continue
            out.append({
                "role": "assistant",
                "content": f"## 你之前的发言\n{text}",
            })
        return out

    def _render_reference(self, ref: str) -> str:
        """渲染主持人显式引用的某位成员最新输出。"""
        member = self._router.resolve_member(ref)
        target_id = (member or {}).get("id") or ref
        text = ""
        for item in reversed(self.timeline):
            if item.get("speaker") != target_id:
                continue
            text = self._content_text(item.get("content"))
            if text:
                break
        if not text:
            return ""
        if len(text) > _REFERENCE_MAX_CHARS:
            text = text[:_REFERENCE_MAX_CHARS] + "\n...（引用已截断）"
        name = (member or {}).get("name") or ref
        return f"## 参考：{name} 的输出\n{text}"

    def _render_task_reference(self, task_id: str) -> str:
        task = self._task_results.get(str(task_id))
        if not task:
            return ""
        text = self._content_text(task.get("result_text"))
        if not text:
            return ""
        if len(text) > _REFERENCE_MAX_CHARS:
            text = text[:_REFERENCE_MAX_CHARS] + "\n...（引用已截断）"
        return (
            f"## 上游任务 {task.get('title') or task_id}\n"
            f"{text}"
        )

    @staticmethod
    def _render_instruction(handoff: dict) -> str:
        instruction = handoff.get("instruction") or "请回答用户当前的问题。"
        parts = [f"## 本轮任务\n{instruction}"]
        expected = (handoff.get("expected_output") or "").strip()
        if expected:
            parts.append(f"## 期望输出\n{expected}")
        acceptance = (handoff.get("acceptance") or "").strip()
        if acceptance:
            parts.append(f"## 验收标准\n{acceptance}")
        parts.append(
            "## 注意\n"
            "本轮只有你作答，其他成员的回答你看不到。请只基于用户问题、你之前的发言"
            "以及上方明确给出的参考内容作答。"
        )
        return "\n\n".join(parts)

    @staticmethod
    def _merge_alternating(pairs: list[dict]) -> list[dict]:
        out: list[dict] = []
        for item in pairs:
            content = str(item.get("content") or "")
            if not content:
                continue
            if out and out[-1]["role"] == item["role"]:
                out[-1]["content"] += "\n\n" + content
            else:
                out.append({"role": item["role"], "content": content})
        if not out:
            out = [{"role": "user", "content": "（群聊暂无上下文）"}]
        elif out[0]["role"] != "user":
            out.insert(0, {"role": "user", "content": "（以下是群聊历史）"})
        if out[-1]["role"] != "user":
            out.append({"role": "user", "content": "请继续。"})
        return out

    @staticmethod
    def _truncate_context(messages: list[dict], limit: int) -> list[dict]:
        """保留首尾、截断中间，避免成员上下文无限膨胀。"""
        if len(messages) <= 2:
            return messages
        head = messages[:1]
        tail: list[dict] = []
        used = 0
        for item in reversed(messages[-6:]):
            used += len(str(item.get("content") or ""))
            tail.insert(0, item)
            if used >= limit:
                break
        note = {
            "role": "user" if tail and tail[0]["role"] == "assistant" else "assistant",
            "content": "（群聊中间的历史消息已省略）",
        }
        merged = GroupEngine._merge_alternating(head + [note] + tail)
        return merged

    def _resolve_member(self, key: Any) -> dict | None:
        key = str(key or "").strip()
        for m in self.members:
            if str(m.get("id")) == key or str(m.get("name")) == key:
                return m
        return None

    def _resolve_direct_members(self, keys: list[str] | None) -> list[dict]:
        """把前端上报的 @ 提及解析成本群成员（id 或名称），保持群内定义顺序。"""
        wanted: set[str] = set()
        for raw in keys or []:
            text = str(raw or "").strip()
            if text:
                wanted.add(text)
        if not wanted:
            return []
        out: list[dict] = []
        for member in self.members:
            keyset = {str(member.get("id") or ""), str(member.get("name") or "").strip()}
            if keyset & wanted:
                out.append(member)
        return out

    def _build_direct_handoffs(self, members: list[dict]) -> list[dict]:
        """把 @ 指定的成员直接转成派发计划，结构与 HostRouter.plan 的 handoff 一致。"""
        instruction = self._current_user_question() or "请回答用户当前的问题。"
        handoffs: list[dict] = []
        for member in members[: self.max_members_per_round]:
            member_id = str(member.get("id") or "")
            if not member_id:
                continue
            handoffs.append({
                "member": member_id,
                "member_name": member.get("name") or member_id,
                "instruction": instruction,
                "expected_output": "",
                "include_task_ids": [],
                "score": 1.0,
            })
        return handoffs

    # ── 收尾 ─────────────────────────────────────────────────────

    def _should_emit_final(self, stop_reason: str) -> bool:
        if stop_reason == "below_threshold":
            # 主持人已在 answer_directly 中给出答复
            return False
        if not self._spoken_members:
            return False
        # 没有主持人模型时无法生成总结，直接跳过
        if not self.provider:
            return False
        # 关闭「最终答复」时只保留成员发言，即使因轮次/预算被强制结束也不补总结
        return self.summarize

    async def _final_summary(self) -> str:
        try:
            text, resp = await self._router.summarize(self.timeline, self._spoken_members)
        except Exception:  # noqa: BLE001
            _log.exception("群聊收尾总结失败 session=%s", self.session_id)
            return ""
        self._absorb_response(resp)
        self._llm_calls += 1
        return text

    async def _answer_directly(self, round_no: int) -> str:
        """没有任何成员达到匹配阈值时，由主持人自己作答。"""
        try:
            text, resp = await self._router.answer_directly(self.timeline, round_no)
        except Exception:  # noqa: BLE001
            _log.exception("主持人直接回答失败 session=%s", self.session_id)
            return ""
        self._absorb_response(resp)
        self._llm_calls += 1
        return text

    # ── 持久化 ───────────────────────────────────────────────────

    async def _emit_and_save_host(self, text: str) -> None:
        await self._save_message(HOST_SPEAKER, self.host_name, text)

    async def _save_message(
        self,
        speaker: str,
        speaker_name: str,
        content: str,
        *,
        group_task_id: str | None = None,
    ) -> str:
        if not self.storage or not content:
            return ""
        try:
            return await self.storage.save_group_message(
                self.session_id, content, speaker, speaker_name,
                task_id=self.task_id, group_task_id=group_task_id,
            )
        except Exception:  # noqa: BLE001
            _log.exception("群聊消息落库失败 session=%s", self.session_id)
            return ""

    @staticmethod
    def _timeline_item(speaker: str, speaker_name: str, content: str) -> dict:
        return {
            "role": "user" if speaker == USER_SPEAKER else "assistant",
            "speaker": speaker,
            "speaker_name": speaker_name,
            "content": content,
        }

    # ── 统计 ─────────────────────────────────────────────────────

    def _absorb_response(self, resp) -> None:
        if resp is None:
            return
        self.tokens.add_response(resp)

    def _absorb_child_engine(self, engine) -> None:
        if engine is None:
            return
        self.tokens.absorb(getattr(engine, "tokens", None))

    def _done_event(self) -> dict:
        return {
            "type": EventType.DONE,
            "usage": self.tokens.usage(),
            "stats": {
                **self.tokens.stats(
                    llm_calls=self._llm_calls, tool_calls=self._tool_calls,
                ),
                "rounds": self._rounds_used,
                "duration_ms": int((time.monotonic() - self._started_at) * 1000),
            },
        }

    def _interrupted_event(self) -> dict:
        return {
            "type": EventType.INTERRUPTED,
            "message": "群聊已中断",
            "usage": self.tokens.usage(),
        }

    @staticmethod
    def _content_text(content: Any) -> str:
        if content is None:
            return ""
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    parts.append(str(block.get("text", "")))
            return "".join(parts).strip()
        return str(content).strip()


class GroupAgentRunner:
    """群聊版的 AgentRunner：对 TaskManager 提供与 AgentRunner 相同的协作接口。

    - `prepare_context` 加载群时间线（带 speaker 标签）
    - 各成员/主持人的发言在引擎内即时落库，因此不需要 TaskManager 再保存 assistant 回复
    """

    def __init__(
        self,
        *,
        storage,
        group: dict,
        host_provider: ModelProvider | None,
        members: list[dict],
        host_model_name: str = "",
    ):
        self._storage = storage
        self._group = group
        self._host_provider = host_provider
        self._members = members
        self._host_model_name = host_model_name
        self._turn_user_message_id: str | None = None
        self._assistant_content: str = ""

    # ── AgentRunner 兼容接口 ─────────────────────────────────────

    @property
    def storage(self):
        return self._storage

    async def start(
        self,
        session_id: str,
        message: str,
        context_mode: str | None = None,
        collaboration_mode: str | None = None,
        mention_agent_ids: list[str] | None = None,
        approved_plan_id: str | None = None,
        plan_draft_id: str | None = None,
    ) -> tuple[str, str]:
        draft = (
            await self._storage.get_group_plan_draft(plan_draft_id)
            if plan_draft_id
            else None
        )
        if plan_draft_id and not draft:
            raise ValueError("群计划草稿不存在")
        if plan_draft_id:
            mode = "plan"
        elif collaboration_mode in ("agent", "plan"):
            mode = collaboration_mode
        else:
            mode = await self._storage.get_collaboration_mode(session_id)
        await self._storage.create_or_get_session(
            session_id=session_id,
            agent_id=None,
            title=message,
            context_mode=context_mode,
            collaboration_mode=mode,
            conversation_type="group",
            group_id=self._group.get("id"),
        )
        if draft:
            self._turn_user_message_id = draft.get("source_user_message_id")
        else:
            self._turn_user_message_id = await self._storage.save_user_message(
                session_id, message
            )

        # 群成员引擎可能使用 http_retrieve 等工具，需预热实例缓存
        try:
            from ..tools.http_retrieve import refresh_instance_cache

            await refresh_instance_cache()
        except Exception:  # noqa: BLE001
            pass

        engine = GroupEngine(
            task_id=uuid.uuid4().hex,
            session_id=session_id,
            group=self._group,
            host_provider=self._host_provider,
            members=self._members,
            storage=self._storage,
            host_model_name=self._host_model_name,
            direct_mentions=mention_agent_ids,
            collaboration_mode=mode,
            approved_plan_id=approved_plan_id,
            plan_draft_id=plan_draft_id,
            turn_user_message_id=self._turn_user_message_id,
        )
        engine_registry.register(engine)

        # 定向重试复用原用户消息，不改变其原任务归属。
        if not draft and self._turn_user_message_id:
            await self._storage.set_message_task(
                self._turn_user_message_id, engine.task_id
            )
        return engine.task_id, session_id

    async def prepare_context(self, task_id: str, *, hooks=None) -> list[dict]:
        engine = engine_registry.get(task_id)
        if not engine:
            return []
        timeline = await self._storage.load_group_timeline(engine.session_id)
        engine.timeline = timeline
        if hooks:
            hooks.session_id = getattr(hooks, "session_id", "") or engine.session_id
            if hasattr(hooks, "agent_name"):
                hooks.agent_name = getattr(hooks, "agent_name", "") or self._group.get(
                    "name", ""
                )
        return timeline

    def turn_user_message_id(self) -> str | None:
        return self._turn_user_message_id

    def set_assistant_content(self, content: str) -> None:
        # 群聊各发言在引擎内已落库，避免 TaskManager 重复保存
        self._assistant_content = ""

    def full_messages(self, task_id: str) -> list[dict]:
        # 群聊不使用单会话快照回放
        return []

    def cleanup(self, task_id: str) -> None:
        engine = engine_registry.pop(task_id)
        session_id = getattr(engine, "session_id", task_id)
        self._cleanup_dir(os.path.join(ROOT_DIR, "data", ".offload"), session_id)
        self._cleanup_dir(
            os.path.join(ROOT_DIR, "data", "tmp", "subagents"), session_id
        )

    @staticmethod
    def _cleanup_dir(base: str, session_id: str) -> None:
        """清理本会话及成员子会话（<session_id>--member-*）的临时目录。"""
        safe_session = safe_dirname(session_id)
        shutil.rmtree(os.path.join(base, safe_session), ignore_errors=True)
        try:
            for name in os.listdir(base):
                # 兼容旧版 `session::member:...` 目录（非 Windows 环境可能残留）
                if name.startswith(f"{safe_session}--member-") or name.startswith(
                    f"{session_id}::"
                ):
                    shutil.rmtree(os.path.join(base, name), ignore_errors=True)
        except OSError:
            pass
