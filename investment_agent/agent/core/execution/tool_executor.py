"""工具执行器 + 死循环检测。

同一步内连续的 L0 只读工具并行执行；写操作与未分级工具仍串行。
同一步内连续的「用户定义 Subagent」并行执行
（并发上限 max_parallel_subagents），各自使用独立 token 预算。
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import AsyncGenerator, TYPE_CHECKING

from ..loop._signals import _Value
from ...constants import EventType
from ...llm.provider import ToolCall
from ..subagent.runtime import prepare_defined_subagent, run_defined_subagent

if TYPE_CHECKING:
    from ..loop.base_loop import BaseLoopEngine

_log = logging.getLogger(__name__)


# ── 死循环检测 ────────────────────────────────────────────────────────

class LoopDetector:
    """增强死循环检测：参数感知 + 振荡检测。"""

    _KEY_PARAMS: dict[str, list[str]] = {
        "run_command": ["command"],
        "run_python_script": ["script_path", "argv", "kwargs", "stdin"],
        "Skill": ["name"],
        "list_files": ["path", "pattern", "recursive"],
        "read_file": ["path", "start_line"],
        "search_text": [
            "query", "queries", "path", "start_line", "end_line",
        ],
        "write_file": ["path"],
    }

    def __init__(self, threshold: int, whitelist: set[str]):
        self._threshold = threshold
        self._whitelist = whitelist
        self._recent: list[str] = []
        self._recent_params: list[str] = []
        self._detected_tool: str = ""
        self._detected_reason: str = ""

    @staticmethod
    def _hash_key_params(tool_name: str, input: dict) -> str:
        import hashlib, json
        key_fields = LoopDetector._KEY_PARAMS.get(tool_name)
        if key_fields is None:
            # 用户定义 Subagent 等：按 task 区分
            if "task" in input:
                key_fields = ["task"]
            else:
                key_fields = sorted(input.keys())
        key_params = {k: input.get(k) for k in key_fields if k in input}
        raw = json.dumps(key_params, sort_keys=True, ensure_ascii=False)
        return hashlib.md5(raw.encode()).hexdigest()[:8]

    def check(self, tool_calls: list[ToolCall]) -> bool:
        for tc in tool_calls:
            self._recent.append(tc.name)
            param_hash = self._hash_key_params(tc.name, tc.input)
            self._recent_params.append(f"{tc.name}:{param_hash}")

        max_keep = self._threshold * 3
        self._recent = self._recent[-max_keep:]
        self._recent_params = self._recent_params[-max_keep:]

        candidates = [
            p for p, n in zip(self._recent_params, self._recent)
            if n not in self._whitelist
        ]
        if len(candidates) >= self._threshold:
            tail = candidates[-self._threshold:]
            if len(set(tail)) == 1:
                self._detected_tool = tail[0].split(":")[0]
                self._detected_reason = "repeat"
                return True

        # 振荡检测按「工具名+关键参数」判断，避免多 skill 流水线误杀：
        # Skill(A)→list_files(A)→Skill(B)→list_files(B) 是正常编排，不是死循环。
        if len(candidates) >= 4:
            last4 = candidates[-4:]
            if (
                last4[0] == last4[2]
                and last4[1] == last4[3]
                and last4[0] != last4[1]
            ):
                a = last4[0].split(":")[0]
                b = last4[1].split(":")[0]
                self._detected_tool = f"{a} ↔ {b}"
                self._detected_reason = "oscillation"
                return True

        return False

    def error_event(self) -> dict:
        if self._detected_reason == "oscillation":
            return {
                "type": "error",
                "message": (
                    f"检测到工具振荡模式: {self._detected_tool}，"
                    f"策略可能陷入循环"
                ),
                "recent_tool_calls": list(self._recent),
            }
        return {
            "type": "error",
            "message": (
                f"死循环检测: '{self._detected_tool}' "
                f"使用相同参数连续调用 {self._threshold} 次"
            ),
            "recent_tool_calls": list(self._recent),
        }


_SERIAL_TOOLS = {
    "write_file", "run_command", "run_python_script", "propose_plan",
}


def _is_delegation_call(tc: ToolCall, engine) -> bool:
    return tc.name in engine.mounted_subagents


def _is_parallel_safe(tc: ToolCall, engine) -> bool:
    if _is_delegation_call(tc, engine) or tc.name in _SERIAL_TOOLS:
        return False
    risk = int((getattr(engine, "tool_risk_levels", {}) or {}).get(tc.name, 1) or 0)
    return risk <= 0


# ── 工具执行器 ─────────────────────────────────────────────────────────

class ToolExecutor:
    """工具执行器：连续 L0 只读工具并行；写操作串行；连续 Subagent 委派并行。

    并行规则：按原始调用顺序扫描，连续的 L0 工具整段并发跑；
    遇到「连续的一段委派调用」时整段并发跑（上限 max_parallel_subagents）；
    写操作与未分级工具是屏障，保证读写顺序不变。
    结果按原始调用顺序回填 tool_results，事件按完成先后流式透传。
    """

    async def execute(
        self, tool_calls: list[ToolCall], engine: "BaseLoopEngine",
    ) -> AsyncGenerator[dict, None]:
        tool_results = []
        max_parallel = getattr(engine, "max_parallel_subagents", 3) or 3
        total = len(tool_calls)
        i = 0
        while i < total:
            tc = tool_calls[i]
            if _is_parallel_safe(tc, engine):
                batch: list[ToolCall] = []
                j = i
                while j < total and _is_parallel_safe(tool_calls[j], engine):
                    batch.append(tool_calls[j])
                    j += 1
                if len(batch) == 1:
                    async for event in self._run_plain_tool(engine, batch[0], tool_results):
                        yield event
                else:
                    async for event in self._run_plain_tools_parallel(
                        engine, batch, tool_results,
                    ):
                        yield event
                i = j
                continue
            if not _is_delegation_call(tc, engine):
                async for event in self._run_plain_tool(engine, tc, tool_results):
                    yield event
                i += 1
                continue

            batch: list[ToolCall] = []
            j = i
            while (
                j < total
                and _is_delegation_call(tool_calls[j], engine)
                and len(batch) < max_parallel
            ):
                batch.append(tool_calls[j])
                j += 1
            skipped: list[ToolCall] = []
            while j < total and _is_delegation_call(tool_calls[j], engine):
                skipped.append(tool_calls[j])
                j += 1

            async for event in self._run_delegations(
                engine, batch, skipped, tool_results, max_parallel,
            ):
                yield event
            i = j

        yield _Value(tool_results)

    # ── 普通工具（串行）──────────────────────────────────────────────

    @staticmethod
    async def _run_plain_tool(
        engine: "BaseLoopEngine", tc: ToolCall, tool_results: list[dict],
    ) -> AsyncGenerator[dict, None]:
        yield {"type": EventType.TOOL_CALL, "tool": tc.name, "input": tc.input}
        t0 = time.monotonic()
        handler = engine.tool_handlers.get(tc.name)
        is_error = False
        if not handler:
            result = f"Tool '{tc.name}' not found."
            is_error = True
        else:
            try:
                result = str(await handler(**tc.input))
            except Exception as e:
                result = f"Tool error: {e}"
                is_error = True
        duration_ms = int((time.monotonic() - t0) * 1000)
        yield {
            "type": EventType.TOOL_RESULT,
            "tool": tc.name,
            "output": result,
            "duration_ms": duration_ms,
            "is_error": is_error,
        }
        tool_results.append({
            "type": EventType.TOOL_RESULT,
            "tool_use_id": tc.id,
            "content": result,
        })

    async def _run_plain_tools_parallel(
        self,
        engine: "BaseLoopEngine",
        batch: list[ToolCall],
        tool_results: list[dict],
    ) -> AsyncGenerator[dict, None]:
        """同一步内连续的只读工具并行执行，结果按原顺序回填。"""
        for tc in batch:
            yield {"type": EventType.TOOL_CALL, "tool": tc.name, "input": tc.input}

        started = time.monotonic()

        async def _run_one(tc: ToolCall) -> tuple[str, bool, int]:
            t0 = time.monotonic()
            handler = engine.tool_handlers.get(tc.name)
            is_error = False
            if not handler:
                result = f"Tool '{tc.name}' not found."
                is_error = True
            else:
                try:
                    result = str(await handler(**tc.input))
                except Exception as e:
                    result = f"Tool error: {e}"
                    is_error = True
            duration_ms = int((time.monotonic() - t0) * 1000)
            return result, is_error, duration_ms

        outcomes = await asyncio.gather(*[_run_one(tc) for tc in batch])
        for tc, (result, is_error, duration_ms) in zip(batch, outcomes):
            yield {
                "type": EventType.TOOL_RESULT,
                "tool": tc.name,
                "output": result,
                "duration_ms": duration_ms,
                "is_error": is_error,
            }
            tool_results.append({
                "type": EventType.TOOL_RESULT,
                "tool_use_id": tc.id,
                "content": result,
            })
        _log.debug(
            "[ToolExecutor] parallel readonly batch=%d duration_ms=%d",
            len(batch), int((time.monotonic() - started) * 1000),
        )

    # ── Subagent 委派（同段并行）─────────────────────────────────────

    async def _run_delegations(
        self,
        engine: "BaseLoopEngine",
        batch: list[ToolCall],
        skipped: list[ToolCall],
        tool_results: list[dict],
        max_parallel: int,
    ) -> AsyncGenerator[dict, None]:
        # 先全部 prepare：拿到 delegate_id 才能在 TOOL_CALL 事件里带上，前端据此挂载子树
        prepared: list[tuple[ToolCall, object]] = []
        for tc in batch:
            prep = await prepare_defined_subagent(engine, tc.name, tc.input)
            prepared.append((tc, prep))

        for tc, prep in prepared:
            payload: dict = {
                "type": EventType.TOOL_CALL,
                "tool": tc.name,
                "input": tc.input,
            }
            if not isinstance(prep, str):
                payload["delegate_id"] = prep[1]
            yield payload

        outputs: dict[int, tuple[str, str | None, bool]] = {}
        started: dict[int, float] = {}

        # prepare 阶段失败的调用：立刻回结果
        for pos, (tc, prep) in enumerate(prepared):
            if not isinstance(prep, str):
                continue
            _log.info("[Subagent] 执行失败(prepare阶段): %s", prep[:200])
            outputs[pos] = (prep, None, True)
            yield {
                "type": EventType.TOOL_RESULT,
                "tool": tc.name,
                "output": prep,
                "duration_ms": 0,
                "is_error": True,
            }

        queue: asyncio.Queue = asyncio.Queue()
        tasks: list[asyncio.Task] = []

        async def _runner(
            pos: int, tc: ToolCall, request, delegate_id: str, t0: float,
        ) -> None:
            try:
                async for event in ToolExecutor._stream_subagent(
                    engine, request, delegate_id, t0,
                ):
                    if isinstance(event, _Value):
                        await queue.put((pos, tc, event.value, delegate_id, None))
                    else:
                        await queue.put((pos, tc, None, delegate_id, event))
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # 单块异常不影响其它块
                _log.error(
                    "[Subagent:%s] 执行异常: %s", delegate_id, exc, exc_info=True,
                )
                await queue.put(
                    (
                        pos, tc,
                        (f"Tool error: {exc}", delegate_id, True),
                        delegate_id, None,
                    ),
                )

        for pos, (tc, prep) in enumerate(prepared):
            if isinstance(prep, str):
                continue
            request, delegate_id = prep
            started[pos] = time.monotonic()
            tasks.append(asyncio.create_task(
                _runner(pos, tc, request, delegate_id, started[pos]),
            ))

        pending = len(tasks)
        try:
            while pending:
                pos, tc, payload, delegate_id, event = await queue.get()
                if event is not None:
                    yield event
                    continue
                pending -= 1
                result, did, is_error = payload
                outputs[pos] = (result, did, is_error)
                duration_ms = int((time.monotonic() - started[pos]) * 1000)
                yield {
                    "type": EventType.TOOL_RESULT,
                    "tool": tc.name,
                    "output": result,
                    "duration_ms": duration_ms,
                    "delegate_id": did,
                    "is_error": is_error,
                }
                yield {
                    "type": EventType.BUDGET_STATUS,
                    **engine.tokens.budget_snapshot(engine.token_budget),
                    "delegate_id": did,
                    "depth": engine.subagent_depth + 1,
                }
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)

        # 超并发上限的委派：与旧行为一致，直接给跳过错误
        for tc in skipped:
            result = (
                f"错误：同一步委派数已达上限 {max_parallel}，"
                f"跳过 '{tc.name}'。请拆分到后续步骤或提高 max_parallel_subagents。"
            )
            _log.warning("[Delegate] %s", result)
            yield {"type": EventType.TOOL_CALL, "tool": tc.name, "input": tc.input}
            yield {
                "type": EventType.TOOL_RESULT,
                "tool": tc.name,
                "output": result,
                "duration_ms": 0,
                "is_error": True,
            }
            tool_results.append({
                "type": EventType.TOOL_RESULT,
                "tool_use_id": tc.id,
                "content": result,
            })

        # 回填本段委派的 tool_results（按原始调用顺序）
        for pos, (tc, _prep) in enumerate(prepared):
            result, _did, _is_error = outputs.get(
                pos, ("(子任务未返回结果)", None, True),
            )
            tool_results.append({
                "type": EventType.TOOL_RESULT,
                "tool_use_id": tc.id,
                "content": result,
            })

    # ── 子 Agent 执行 ────────────────────────────────────────────────

    @staticmethod
    async def _stream_subagent(
        engine: "BaseLoopEngine", request, delegate_id: str, t0: float,
    ) -> AsyncGenerator[dict, None]:
        billed_before = engine.tokens.billed_input + engine.tokens.billed_output
        _log.info(
            "[Subagent] 开始执行: id=%s name=%s",
            delegate_id, request.definition.get("name"),
        )

        result = ""
        is_error = False
        async for event in run_defined_subagent(engine, request, delegate_id):
            if event["type"] == EventType._DELEGATE_DONE:
                result = event["result"]
            elif event["type"] == EventType._DELEGATE_ERROR:
                result = f"子任务执行错误: {event['message']}"
                is_error = True
            else:
                yield event

        billed_after = engine.tokens.billed_input + engine.tokens.billed_output
        _log.info(
            "[Subagent] 执行结束: id=%s, tokens_consumed=%d, result_len=%d, duration=%.1fs",
            delegate_id, billed_after - billed_before, len(result),
            time.monotonic() - t0,
        )
        yield _Value((result, delegate_id, is_error))
