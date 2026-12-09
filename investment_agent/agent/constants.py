"""Agent 层共享枚举类型 — 消除魔法字符串。

引入 StrEnum 类型定义，替换散布在各模块中的字符串字面量，
提升类型安全性和 IDE 支持。
"""

from enum import StrEnum


# ── 技能类型 ──────────────────────────────────────────────────────────

class SkillType(StrEnum):
    """技能类型：原子技能 vs 编排技能。"""
    ATOMIC = "atomic"
    ORCH = "orch"


# ── Provider 类型 ─────────────────────────────────────────────────────

class ProviderType(StrEnum):
    """LLM Provider 类型标识。"""
    ANTHROPIC = "anthropic"
    OPENAI = "openai"


# ── LLM 停止原因 ──────────────────────────────────────────────────────

class StopReason(StrEnum):
    """LLM 响应停止原因，统一 Anthropic 和 OpenAI 的表示。"""
    END_TURN = "end_turn"
    TOOL_USE = "tool_use"
    LENGTH = "length"


# ── 上下文卸载摘要策略 ────────────────────────────────────────────────

class OffloadSummaryStrategy(StrEnum):
    """tool_result 卸载时的摘要生成策略。"""
    TRUNCATE = "truncate"
    LOCAL = "local"


# ── Loop 类型 ──────────────────────────────────────────────────────────

class LoopMode(StrEnum):
    """执行循环模式。"""
    DUAL_LOOP = "dual_loop"
    REACT = "react"
    REACT_SUBAGENT = "react_subagent"


# ── 消息角色 ──────────────────────────────────────────────────────────

class MessageRole(StrEnum):
    """对话消息角色。"""
    USER = "user"
    ASSISTANT = "assistant"
    SYSTEM = "system"
    TOOL = "tool"


# ── Agent 事件类型 ─────────────────────────────────────────────────────

class EventType(StrEnum):
    """Agent 引擎产出的事件类型（SSE stream 中的 type 字段值）。"""
    # 生命周期
    DONE = "done"
    ERROR = "error"
    INTERRUPTED = "interrupted"
    STEP_START = "step_start"
    PLAN_READY = "plan_ready"
    PLAN_PROGRESS = "plan_progress"
    COORDINATOR_LLM = "coordinator_llm"

    # 文本
    TEXT_DELTA = "text_delta"
    REASONING = "reasoning"  # 模型 Think Mode 的思考过程（reasoning_content）

    # LLM
    LLM_REQUEST = "llm_request"
    LLM_RESPONSE = "llm_response"

    # 工具
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"

    # 慢思考
    SLOW_THINK = "slow_think"

    # 上下文
    CONTEXT_TRIM = "context_trim"
    CONTEXT_BUDGET = "context_budget"
    BUDGET_STATUS = "budget_status"

    # 子Agent 内部事件（不直接暴露给前端）
    _DELEGATE_DONE = "__delegate_done__"
    _DELEGATE_ERROR = "__delegate_error__"

    # 子Agent 生命周期（depth >= 1 时携带 delegate_id / depth / agent_type）
    AGENT_START = "agent_start"
    AGENT_END = "agent_end"

    # 群聊（多 Agent）
    ROUND_START = "round_start"
    GROUP_NOTICE = "group_notice"
    ROUTE = "route"
    HOST_MESSAGE = "host_message"
    MEMBER_TURN_START = "member_turn_start"
    MEMBER_TURN_END = "member_turn_end"


# 委派层级约定：
#   depth 缺省 / 0  → 主引擎自身产出的事件（含「派发委派」这一动作本身）
#   depth >= 1      → 子Agent 内部产出的事件，必须同时带 delegate_id
# 事件 type 永远是语义基础类型，不再用 sub_ 前缀编码层级。


def event_depth(event: dict) -> int:
    """读取事件的委派层级；缺失或非法值按 0 处理。"""
    raw = event.get("depth")
    if raw is None:
        return 0
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0
