"""群聊编排器（轮次化）。

一次用户输入的流程：
1. 主持人读取群时间线 + 当前轮次 → 用 `handoff_to` 并行派发若干成员；
2. 同一轮成员并行执行，彼此上下文隔离（互不可见）；
3. 按派发顺序统一落库到群时间线；
4. 主持人复查本轮输出 → 决定继续下一轮，或 `finish_discussion` 结束；
5. 讨论真正结束后才发出 `done`，前端据此恢复输入框。

设计约束：
- 主持人不是 ReAct 引擎，只做单次 planning/总结 LLM 调用
- 成员是完整 ReAct 引擎，复用 `AgentRunner` 的构建逻辑
- 群聊共享一个 session_id，消息按 speaker 打标签落库
- `GroupEngine` 对 TaskManager 暴露与 `BaseLoopEngine` 兼容的接口
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import os
import re
import shutil
import time
import uuid
from typing import Any, AsyncGenerator

from ...config import ROOT_DIR
from ..constants import EventType
from ..core.provider import ModelProvider
from ..paths import safe_dirname
from ..runner import AgentRunner
from .host_engine import HostRouter
from .member_engine import build_member_engine

_log = logging.getLogger(__name__)

USER_SPEAKER = "user"
HOST_SPEAKER = "host"

# 内部事件：并行成员完成后投递给轮次聚合器
_MEMBER_DONE = "__member_done__"
_ROUND_DONE = "__round_done__"

# 成员内部事件中允许透传到前端的类型（避免 llm_request 等大 payload 上送）
_MEMBER_FORWARD_TYPES = {
    EventType.TEXT_DELTA,
    EventType.TOOL_CALL,
    EventType.TOOL_RESULT,
    EventType.SLOW_THINK,
    EventType.CONTEXT_TRIM,
    EventType.BUDGET_STATUS,
}

_MAX_MEMBER_CONTEXT_CHARS = 60_000
_MEMBER_HISTORY_LIMIT = 4          # 注入成员自身历史的条数上限
_REFERENCE_MAX_CHARS = 6_000       # 单条被引用成员输出的字符上限
_FINAL_RESERVE_TOKENS = 8_000      # 收尾总结预留额度
_DEFAULT_GROUP_TOKEN_BUDGET = 200_000
_DEFAULT_MAX_ROUNDS = 3
_DEFAULT_MAX_MEMBERS_PER_ROUND = 3
_MIN_MEMBER_TOKEN_BUDGET = 50_000  # 成员单轮最低预算，避免被平均后过小


def _resolve_group_token_budget() -> int:
    """会话级总 token 预算（单次用户输入的整轮群聊上限）。"""
    try:
        from ...config import get_settings

        value = get_settings().get("engine", {}).get("group_token_budget")
        return int(value) if value else _DEFAULT_GROUP_TOKEN_BUDGET
    except Exception:  # noqa: BLE001
        return _DEFAULT_GROUP_TOKEN_BUDGET


def _as_positive_int(value: Any, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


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
    ):
        self.task_id = task_id
        self.session_id = session_id
        self.group = group or {}
        self.provider = host_provider
        self.members = members or []
        self.storage = storage
        self.host_model_name = host_model_name or ""

        self.host_name = self.group.get("host_name") or "主持人"
        self.max_rounds = _as_positive_int(
            self.group.get("max_rounds"), _DEFAULT_MAX_ROUNDS
        )
        self.max_members_per_round = _as_positive_int(
            self.group.get("max_members_per_round"), _DEFAULT_MAX_MEMBERS_PER_ROUND
        )
        self.summarize = bool(self.group.get("summarize"))
        self.temperature = 0.3
        self.token_budget = _resolve_group_token_budget()
        self.route_score_threshold = HostRouter._clamp_threshold(
            self.group.get("route_score_threshold")
        )

        self.timeline: list[dict] = []
        self._interrupt = asyncio.Event()

        # @ 指定的成员：构造时固定（TaskManager 后续调用 run() 不再传参）
        self._direct_members: list[dict] = self._resolve_direct_members(direct_mentions)

        # token 统计（TaskManager 读取这些字段）
        self.total_input_tokens = 0
        self.total_output_tokens = 0
        self.total_cache_read_tokens = 0
        self.total_cache_creation_tokens = 0
        self.billed_input_tokens = 0
        self.billed_output_tokens = 0

        self._llm_calls = 0
        self._tool_calls = 0
        self._rounds_used = 0
        self._last_round_outputs: list[dict] = []
        self._spoken_members: list[dict] = []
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

        if not self.provider and not direct_members:
            yield {"type": EventType.ERROR, "message": "群聊主持人未配置可用模型"}
            return

        try:
            final_text = ""
            stop_reason = ""
            while self._rounds_used < self.max_rounds:
                if self.interrupted:
                    yield self._interrupted_event()
                    return
                if self._budget_exceeded():
                    yield self._budget_event(self._rounds_used)
                    stop_reason = "budget"
                    break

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

                yield {
                    "type": EventType.ROUND_START,
                    "round": round_no,
                    "max_rounds": self.max_rounds,
                }
                yield {
                    "type": "route",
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

                await self._commit_round(results)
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
            elif stop_reason == "budget":
                yield {
                    "type": EventType.GROUP_NOTICE,
                    "round": self._rounds_used,
                    "message": "Token 预算已用尽，提前结束讨论。",
                }

            if not final_text and self._should_emit_final(stop_reason):
                final_text = await self._final_summary()

            if final_text:
                await self._emit_and_save_host(final_text)
                yield {
                    "type": "host_message",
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
            yield {"type": EventType.ERROR, "message": f"群聊执行失败：{exc}"}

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
                "type": "member_turn_start",
                "round": round_no,
                "speaker": speaker,
                "speaker_name": speaker_name,
                "avatar": avatar,
                "delegate_id": delegate_id,
                "instruction": handoff.get("instruction", ""),
            })
            tasks.append(asyncio.ensure_future(
                self._member_worker(
                    member, handoff, queue, delegate_id, round_no,
                    member_count=len(handoffs),
                )
            ))

        if not tasks:
            yield {"type": _ROUND_DONE, "results": []}
            return

        for event in starts:
            yield event

        results: dict[str, dict] = {}
        pending = len(tasks)
        try:
            while pending > 0:
                item = await queue.get()
                if item.get("type") == _MEMBER_DONE:
                    pending -= 1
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

    async def _member_worker(
        self, member: dict, handoff: dict, queue: "asyncio.Queue[dict]",
        delegate_id: str, round_no: int, *, member_count: int = 1,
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
                member_count=member_count,
            ):
                event_type = str(event.get("type") or "")
                if event_type == "sub_error":
                    had_error = True
                elif event_type == "member_turn_end":
                    ended = True
                await queue.put(event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            _log.exception("群成员执行异常 agent=%s", speaker)
            had_error = True
            await queue.put({
                "type": "sub_error",
                "round": round_no,
                "speaker": speaker,
                "speaker_name": speaker_name,
                "avatar": avatar,
                "delegate_id": delegate_id,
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
            })

    async def _run_member_turn(
        self, member: dict, handoff: dict, *,
        delegate_id: str, round_no: int, text_parts: list[str],
        member_count: int = 1,
    ) -> AsyncGenerator[dict, None]:
        """执行单个成员引擎，只产出事件（不落库、不写时间线）。"""
        speaker = member["id"]
        speaker_name = member.get("name") or speaker
        avatar = member.get("avatar") or ""

        config = member.get("config")
        if config is None:
            yield {
                "type": "sub_error",
                "round": round_no,
                "speaker": speaker,
                "speaker_name": speaker_name,
                "avatar": avatar,
                "delegate_id": delegate_id,
                "message": f"成员 {speaker_name} 缺少运行配置",
            }
            yield self._member_end_event(
                speaker, speaker_name, avatar, delegate_id, error=True, round_no=round_no,
            )
            return

        # 群聊以 group_token_budget 为准：按同轮人数均分剩余额度后下发给成员。
        # 直接用 agent 级 token_budget 会让「多次检索」的成员在几轮工具调用后就被掐断。
        member_budget = self._member_token_budget(member_count)
        if member_budget <= 0:
            yield {
                "type": "sub_error",
                "round": round_no,
                "speaker": speaker,
                "speaker_name": speaker_name,
                "avatar": avatar,
                "delegate_id": delegate_id,
                "message": f"群聊 token 预算已耗尽，跳过成员 {speaker_name}",
            }
            yield self._member_end_event(
                speaker, speaker_name, avatar, delegate_id, error=True, round_no=round_no,
            )
            return
        if dataclasses.is_dataclass(config):
            config = dataclasses.replace(config, token_budget=member_budget)
        else:  # pragma: no cover - 兼容非 dataclass 实现
            config.token_budget = member_budget

        used = self.total_input_tokens + self.total_output_tokens
        yield {
            "type": EventType.BUDGET_STATUS,
            "round": round_no,
            "speaker": speaker,
            "speaker_name": speaker_name,
            "avatar": avatar,
            "delegate_id": delegate_id,
            "budget": member_budget,
            "total_used": used,
            "remaining": max(0, self.token_budget - used),
        }

        # 目录名不能带 `:`（Windows 非法字符），逻辑 session_id 与磁盘目录解耦
        child_session = (
            f"{self.session_id}--member-{speaker}-{round_no}-{delegate_id}"
        )
        try:
            engine = build_member_engine(config, child_session, self.storage)
        except Exception as exc:  # noqa: BLE001
            _log.exception("群成员引擎构建失败 agent=%s", speaker)
            yield {
                "type": "sub_error",
                "round": round_no,
                "speaker": speaker,
                "speaker_name": speaker_name,
                "avatar": avatar,
                "delegate_id": delegate_id,
                "message": f"成员 {speaker_name} 初始化失败：{exc}",
            }
            yield self._member_end_event(
                speaker, speaker_name, avatar, delegate_id, error=True, round_no=round_no,
            )
            return

        # 共享中断事件：群聊中断时成员引擎立即停止
        try:
            engine._interrupt = self._interrupt  # noqa: SLF001
        except Exception:
            pass

        member_messages = self._build_member_messages(member, handoff)
        had_error = False

        try:
            async for event in engine.run(member_messages):
                etype = event.get("type")

                if etype == EventType.DONE:
                    break
                if etype == EventType.ERROR:
                    had_error = True
                    yield {
                        "type": "sub_error",
                        "round": round_no,
                        "speaker": speaker,
                        "speaker_name": speaker_name,
                        "avatar": avatar,
                        "delegate_id": delegate_id,
                        "message": event.get("message", "成员执行失败"),
                    }
                    break
                if etype == EventType.INTERRUPTED:
                    yield {
                        "type": "sub_interrupted",
                        "round": round_no,
                        "speaker": speaker,
                        "speaker_name": speaker_name,
                        "avatar": avatar,
                        "delegate_id": delegate_id,
                    }
                    break

                if etype == EventType.TEXT_DELTA:
                    text_parts.append(str(event.get("content", "")))
                if etype == EventType.TOOL_CALL:
                    self._tool_calls += 1

                if etype in _MEMBER_FORWARD_TYPES:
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
            "type": "member_turn_end",
            "round": round_no,
            "speaker": speaker,
            "speaker_name": speaker_name,
            "avatar": avatar,
            "delegate_id": delegate_id,
            "error": error,
        }

    @staticmethod
    def _forward_member_event(
        event: dict, speaker: str, speaker_name: str, avatar: str,
        delegate_id: str, round_no: int | None = None,
    ) -> dict:
        out = dict(event)
        etype = str(event.get("type") or "")
        out["type"] = etype if etype.startswith("sub_") else f"sub_{etype}"
        out["round"] = round_no
        out["speaker"] = speaker
        out["speaker_name"] = speaker_name
        out["avatar"] = avatar
        out["delegate_id"] = delegate_id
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

        同一轮其他成员的输出不会进入这里，除非主持人通过 include_outputs 显式引用。
        """
        pairs: list[dict] = []
        question = self._current_user_question()
        if question:
            pairs.append({"role": "user", "content": question})
        pairs.extend(self._member_own_history(member["id"]))
        for ref in handoff.get("include_outputs") or []:
            rendered = self._render_reference(ref)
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

    @staticmethod
    def _render_instruction(handoff: dict) -> str:
        instruction = handoff.get("instruction") or "请回答用户当前的问题。"
        parts = [f"## 本轮任务\n{instruction}"]
        expected = (handoff.get("expected_output") or "").strip()
        if expected:
            parts.append(f"## 期望输出\n{expected}")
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
                "include_outputs": [],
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
        if not self._can_spend_final():
            return ""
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

    def _can_spend_final(self) -> bool:
        """收尾总结单独留一点额度，避免预算刚好用尽时静默结束。"""
        used = self.total_input_tokens + self.total_output_tokens
        return used < self.token_budget + _FINAL_RESERVE_TOKENS

    # ── 持久化 ───────────────────────────────────────────────────

    async def _emit_and_save_host(self, text: str) -> None:
        await self._save_message(HOST_SPEAKER, self.host_name, text)

    async def _save_message(self, speaker: str, speaker_name: str, content: str) -> None:
        if not self.storage or not content:
            return
        try:
            await self.storage.save_group_message(
                self.session_id, content, speaker, speaker_name
            )
        except Exception:  # noqa: BLE001
            _log.exception("群聊消息落库失败 session=%s", self.session_id)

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
        self.total_input_tokens += int(getattr(resp, "input_tokens", 0) or 0)
        self.total_output_tokens += int(getattr(resp, "output_tokens", 0) or 0)
        self.total_cache_read_tokens += int(getattr(resp, "cache_read_tokens", 0) or 0)
        self.total_cache_creation_tokens += int(
            getattr(resp, "cache_creation_tokens", 0) or 0
        )

    def _absorb_child_engine(self, engine) -> None:
        if engine is None:
            return
        self.total_input_tokens += int(
            getattr(engine, "total_input_tokens", 0) or 0
        ) + int(getattr(engine, "billed_input_tokens", 0) or 0)
        self.total_output_tokens += int(
            getattr(engine, "total_output_tokens", 0) or 0
        ) + int(getattr(engine, "billed_output_tokens", 0) or 0)
        self.total_cache_read_tokens += int(
            getattr(engine, "total_cache_read_tokens", 0) or 0
        )
        self.total_cache_creation_tokens += int(
            getattr(engine, "total_cache_creation_tokens", 0) or 0
        )

    def _member_token_budget(self, member_count: int = 1) -> int:
        """为单个群成员分配本轮 token 预算。

        群聊以 `group_token_budget` 为准：把剩余额度按同轮并行人数均分，
        并保留最低额度，避免成员在几次检索后就被 token 预算掐断。
        群定义里可用 `member_token_budget` 显式覆盖单成员上限。
        """
        used = self.total_input_tokens + self.total_output_tokens
        remaining = self.token_budget - used
        if remaining <= 0:
            return 0
        override = _as_positive_int(self.group.get("member_token_budget"), 0)
        if override > 0:
            return min(override, remaining)
        share = remaining // max(1, member_count)
        return min(remaining, max(_MIN_MEMBER_TOKEN_BUDGET, share))

    def _budget_exceeded(self) -> bool:
        return (self.total_input_tokens + self.total_output_tokens) >= self.token_budget

    def _budget_event(self, round_no: int | None = None) -> dict:
        used = self.total_input_tokens + self.total_output_tokens
        return {
            "type": EventType.BUDGET_STATUS,
            "round": round_no,
            "total_used": used,
            "budget": self.token_budget,
            "remaining": max(0, self.token_budget - used),
        }

    def _done_event(self) -> dict:
        total_in = self.total_input_tokens
        total_out = self.total_output_tokens
        return {
            "type": EventType.DONE,
            "usage": {
                "input_tokens": total_in,
                "output_tokens": total_out,
                "cache_read_tokens": self.total_cache_read_tokens,
                "cache_creation_tokens": self.total_cache_creation_tokens,
            },
            "stats": {
                "llm_calls": self._llm_calls,
                "tool_calls": self._tool_calls,
                "rounds": self._rounds_used,
                "duration_ms": int((time.monotonic() - self._started_at) * 1000),
                "cache_hit_ratio": round(
                    self.total_cache_read_tokens / max(total_in, 1) * 100, 1
                ),
                "avg_tokens_per_call": (total_in + total_out) // max(self._llm_calls, 1),
            },
        }

    def _interrupted_event(self) -> dict:
        return {
            "type": EventType.INTERRUPTED,
            "message": "群聊已中断",
            "usage": {
                "input_tokens": self.total_input_tokens,
                "output_tokens": self.total_output_tokens,
                "cache_read_tokens": self.total_cache_read_tokens,
                "cache_creation_tokens": self.total_cache_creation_tokens,
            },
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
        self._engines: dict[str, GroupEngine] = {}

    # ── AgentRunner 兼容接口 ─────────────────────────────────────

    @property
    def storage(self):
        return self._storage

    async def start(
        self,
        session_id: str,
        message: str,
        context_mode: str | None = None,
        collaboration_mode: str | None = "agent",
        mention_agent_ids: list[str] | None = None,
    ) -> tuple[str, str]:
        await self._storage.create_or_get_session(
            session_id=session_id,
            agent_id=None,
            title=message,
            context_mode=context_mode,
            collaboration_mode="agent",
            conversation_type="group",
            group_id=self._group.get("id"),
        )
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
        )
        self._engines[engine.task_id] = engine
        # 注册到主引擎表：复用 interrupt / get_engine / cleanup 的既有链路
        AgentRunner._engines[engine.task_id] = engine  # noqa: SLF001
        return engine.task_id, session_id

    async def prepare_context(self, task_id: str, *, hooks=None) -> list[dict]:
        engine = self._engines.get(task_id) or AgentRunner.get_engine(task_id)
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
        engine = self._engines.pop(task_id, None) or AgentRunner._engines.pop(  # noqa: SLF001
            task_id, None
        )
        AgentRunner._engines.pop(task_id, None)  # noqa: SLF001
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
