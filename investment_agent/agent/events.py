"""引擎事件 → 可观测性 trace_detail 的构建逻辑。

将 event_type + event dict 映射为 trace_log 表所需的 detail JSON。
供 task_manager.py 和 observability hooks 统一使用，避免重复。
"""

from __future__ import annotations

from typing import Callable

from .constants import event_depth


# ── 各事件类型的 detail 构建函数 ─────────────────────────────────────


def _detail_llm_request(event: dict) -> dict:
    return {"messages": event.get("messages")}


def _detail_llm_response(event: dict) -> dict:
    return {
        "input_tokens": event.get("input_tokens"),
        "output_tokens": event.get("output_tokens"),
        "cache_read_tokens": event.get("cache_read_tokens"),
        "cache_creation_tokens": event.get("cache_creation_tokens"),
        "content": event.get("content"),
        "reasoning": event.get("reasoning"),
        "tool_calls": event.get("tool_calls"),
    }


def _detail_tool_call(event: dict) -> dict:
    return {"tool": event.get("tool"), "input": event.get("input")}


def _detail_tool_result(event: dict) -> dict:
    return {
        "tool": event.get("tool"),
        "output": str(event.get("output", ""))[:500],
        "duration_ms": event.get("duration_ms"),
    }


def _detail_done(event: dict) -> dict:
    return {"usage": event.get("usage")}


def _detail_error(event: dict) -> dict:
    detail = {"message": event.get("message")}
    for key in ("code", "reason_code", "draft_id", "retryable"):
        if key in event:
            detail[key] = event.get(key)
    if event.get("budget_status"):
        detail["budget_status"] = event["budget_status"]
    if event.get("recent_tool_calls"):
        detail["recent_tool_calls"] = event["recent_tool_calls"]
    return detail


def _detail_slow_think(event: dict) -> dict:
    return {"message": event.get("message") or event.get("content")}


def _detail_reasoning(event: dict) -> dict:
    return {"content": event.get("content"), "step": event.get("step")}


def _detail_step_start(event: dict) -> dict:
    return {"step": event.get("step")}


def _detail_context_trim(event: dict) -> dict:
    return {"step": event.get("step")}


def _detail_budget_status(event: dict) -> dict:
    return {
        "own_input_tokens": event.get("own_input_tokens"),
        "own_output_tokens": event.get("own_output_tokens"),
        "own_used": event.get("own_used"),
        "billed_input_tokens": event.get("billed_input_tokens"),
        "billed_output_tokens": event.get("billed_output_tokens"),
        "billed_used": event.get("billed_used"),
        "total_used": event.get("total_used"),
        "budget": event.get("budget"),
        "remaining": event.get("remaining"),
        "aggregate_remaining": event.get("aggregate_remaining"),
        "round": event.get("round"),
        "delegate_id": event.get("delegate_id"),
    }


def _detail_round_start(event: dict) -> dict:
    return {
        "round": event.get("round"),
        "max_rounds": event.get("max_rounds"),
    }


def _detail_group_notice(event: dict) -> dict:
    return {
        "round": event.get("round"),
        "message": event.get("message"),
    }


def _detail_route(event: dict) -> dict:
    return {
        "round": event.get("round"),
        "speaker": event.get("speaker"),
        "speaker_name": event.get("speaker_name"),
        "members": event.get("members"),
        "instructions": [
            str(x)[:300] for x in (event.get("instructions") or [])
        ],
    }


def _detail_member_turn_start(event: dict) -> dict:
    return {
        "round": event.get("round"),
        "speaker": event.get("speaker"),
        "speaker_name": event.get("speaker_name"),
        "delegate_id": event.get("delegate_id"),
        "instruction": str(event.get("instruction") or "")[:300],
    }


def _detail_member_turn_end(event: dict) -> dict:
    return {
        "round": event.get("round"),
        "speaker": event.get("speaker"),
        "speaker_name": event.get("speaker_name"),
        "delegate_id": event.get("delegate_id"),
        "error": event.get("error"),
    }


def _detail_host_message(event: dict) -> dict:
    return {
        "round": event.get("round"),
        "speaker": event.get("speaker"),
        "speaker_name": event.get("speaker_name"),
        "content": event.get("content"),
    }


def _detail_plan_progress(event: dict) -> dict:
    return {
        "plan_id": event.get("plan_id"),
        "status": event.get("status"),
        "steps": event.get("steps"),
    }


def _detail_coordinator_llm(event: dict) -> dict:
    return {
        key: event.get(key)
        for key in (
            "purpose",
            "mode",
            "loop_mode",
            "step",
            "success",
            "stop_reason",
            "content_chars",
            "tool_names",
            "raw_tool_call_count",
            "discarded_tool_call_count",
            "parse_warnings",
            "max_tokens",
            "elapsed_ms",
            "error_code",
            "error_type",
        )
        if key in event
    }


# ── Dispatch table ───────────────────────────────────────────────────

_DETAIL_BUILDERS: dict[str, Callable[[dict], dict]] = {
    "llm_request": _detail_llm_request,
    "llm_response": _detail_llm_response,
    "tool_call": _detail_tool_call,
    "tool_result": _detail_tool_result,
    "done": _detail_done,
    "error": _detail_error,
    "slow_think": _detail_slow_think,
    "reasoning": _detail_reasoning,
    "step_start": _detail_step_start,
    "context_trim": _detail_context_trim,
    "budget_status": _detail_budget_status,
    "round_start": _detail_round_start,
    "group_notice": _detail_group_notice,
    "route": _detail_route,
    "member_turn_start": _detail_member_turn_start,
    "member_turn_end": _detail_member_turn_end,
    "host_message": _detail_host_message,
    "plan_progress": _detail_plan_progress,
    "coordinator_llm": _detail_coordinator_llm,
}


def _build_sub_detail(event_type: str, event: dict) -> dict | None:
    """构建委派层事件（depth >= 1）的 trace_detail。"""
    base: dict = {"delegate_id": event.get("delegate_id")}
    if event.get("parent_delegate_id"):
        base["parent_delegate_id"] = event.get("parent_delegate_id")
    if event.get("label"):
        base["label"] = event.get("label")
    base["depth"] = event.get("depth")
    base["agent_type"] = event.get("agent_type")
    if event_type == "agent_start":
        preview = event.get("task_preview")
        if preview:
            base["task_preview"] = str(preview)[:200]
        return base
    if event_type == "agent_end":
        base["status"] = event.get("status")
        base["duration_ms"] = event.get("duration_ms")
        if event.get("error"):
            base["error"] = str(event.get("error"))[:200]
        preview = event.get("result_preview")
        if preview:
            base["result_preview"] = str(preview)[:200]
        return base
    if event_type == "tool_call":
        return {**base, "tool": event.get("tool"), "input": event.get("input")}
    if event_type == "tool_result":
        return {
            **base,
            "tool": event.get("tool"),
            "output": str(event.get("output", ""))[:500],
            "duration_ms": event.get("duration_ms"),
        }
    if event_type == "error":
        detail = {**base, "message": event.get("message")}
        if event.get("budget_status"):
            detail["budget_status"] = event["budget_status"]
        return detail
    if event_type == "budget_status":
        return {
            **base,
            "own_input_tokens": event.get("own_input_tokens"),
            "own_output_tokens": event.get("own_output_tokens"),
            "own_used": event.get("own_used"),
            "billed_input_tokens": event.get("billed_input_tokens"),
            "billed_output_tokens": event.get("billed_output_tokens"),
            "billed_used": event.get("billed_used"),
            "total_used": event.get("total_used"),
            "budget": event.get("budget"),
            "remaining": event.get("remaining"),
            "aggregate_remaining": event.get("aggregate_remaining"),
            "round": event.get("round"),
        }
    if event_type == "slow_think":
        return {**base, "message": event.get("message") or event.get("content")}
    if event_type == "context_trim":
        return {**base, "step": event.get("step")}
    if event_type == "interrupted":
        return {**base, "message": event.get("message")}
    if event_type == "llm_request":
        return {**base, "step": event.get("step"), "messages": event.get("messages")}
    if event_type == "llm_response":
        return {
            **base,
            "step": event.get("step"),
            "input_tokens": event.get("input_tokens"),
            "output_tokens": event.get("output_tokens"),
            "cache_read_tokens": event.get("cache_read_tokens"),
            "cache_creation_tokens": event.get("cache_creation_tokens"),
            "content": event.get("content"),
            "reasoning": event.get("reasoning"),
            "tool_calls": event.get("tool_calls"),
        }
    return None


# 群聊层 / 全局生命周期事件：始终走专属构建器，不受深度路由影响
_TABLE_OWNED_TYPES = frozenset({
    "round_start",
    "group_notice",
    "route",
    "member_turn_start",
    "member_turn_end",
    "host_message",
    "done",
    "step_start",
    "plan_ready",
    "plan_progress",
    "coordinator_llm",
})


def build_trace_detail(event_type: str, event: dict) -> dict | None:
    """从引擎事件构建可观测性 trace_detail 字典。

    层级由 ``depth`` 字段表达（0/缺省 = 主引擎，>=1 = 子Agent），
    不再通过 ``sub_`` 前缀编码。
    """
    # 委派层事件：用带 delegate_id / depth 的专用构建器
    if event_type not in _TABLE_OWNED_TYPES and event_depth(event) > 0:
        detail = _build_sub_detail(event_type, event)
        if detail is not None:
            return detail

    # 普通事件：查 dispatch table
    builder = _DETAIL_BUILDERS.get(event_type)
    if builder is not None:
        return builder(event)

    return None
