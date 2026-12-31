"""Token 用量聚合 — 引擎与子引擎的单一计量来源。

此前 `total_input_tokens` / `billed_input_tokens` 等字段在 base_loop、
subagent_runtime、group_runner、task_manager 四处各自手写累加，
口径容易漂移（例如是否把子 Agent 用量计入父预算）。

统一为 TokenMeter：
- `input` / `output` / `cache_read` / `cache_creation`：本引擎自身消耗
- `billed_input` / `billed_output`：子 Agent 消耗，仅用于费用统计，
  **不计入**本引擎的 token_budget
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class TokenMeter:
    """一次 Agent 运行的 token 计量器。"""

    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_creation: int = 0
    billed_input: int = 0
    billed_output: int = 0

    # ── 累加 ──────────────────────────────────────────────────────────

    def add_response(self, response: Any) -> None:
        """把一次 LLM 响应的用量计入自身消耗。"""
        if response is None:
            return
        self.input += int(getattr(response, "input_tokens", 0) or 0)
        self.output += int(getattr(response, "output_tokens", 0) or 0)
        self.cache_read += int(getattr(response, "cache_read_tokens", 0) or 0)
        self.cache_creation += int(getattr(response, "cache_creation_tokens", 0) or 0)

    def add_usage(
        self,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cache_read_tokens: int = 0,
        cache_creation_tokens: int = 0,
    ) -> None:
        self.input += int(input_tokens or 0)
        self.output += int(output_tokens or 0)
        self.cache_read += int(cache_read_tokens or 0)
        self.cache_creation += int(cache_creation_tokens or 0)

    def absorb(self, child: "TokenMeter") -> None:
        """并入子引擎用量：计入 billed_*（费用统计），不占用本引擎预算。"""
        if child is None:
            return
        self.billed_input += child.input + child.billed_input
        self.billed_output += child.output + child.billed_output
        self.cache_read += child.cache_read
        self.cache_creation += child.cache_creation

    # ── 查询 ──────────────────────────────────────────────────────────

    @property
    def own_used(self) -> int:
        """本引擎自身消耗（用于 token_budget 熔断）。"""
        return self.input + self.output

    @property
    def total_input(self) -> int:
        return self.input + self.billed_input

    @property
    def total_output(self) -> int:
        return self.output + self.billed_output

    @property
    def total_used(self) -> int:
        return self.total_input + self.total_output

    @property
    def billed_used(self) -> int:
        """子 Agent 累计消耗，仅用于费用与总量展示。"""
        return self.billed_input + self.billed_output

    def budget_snapshot(self, budget: int) -> dict[str, int]:
        """返回预算事件统一口径。

        ``own_used`` 是当前引擎硬熔断使用的累计量；``total_used`` 额外包含
        子 Agent 的 billed 用量，仅用于费用/总量展示。两者必须同时输出，
        避免把聚合用量误认为当前 Agent 的硬预算进度。``input`` 沿用
        provider 的 prompt token 口径，已经包含 cache read / cache creation；
        cache 字段只用于成本拆分，不会在 ``own_used`` 中重复相加。
        """
        own_used = self.own_used
        total_used = self.total_used
        return {
            "own_input_tokens": self.input,
            "own_output_tokens": self.output,
            "own_used": own_used,
            "billed_input_tokens": self.billed_input,
            "billed_output_tokens": self.billed_output,
            "billed_used": self.billed_used,
            "total_used": total_used,
            "budget": int(budget),
            "remaining": int(budget) - own_used,
            "aggregate_remaining": int(budget) - total_used,
        }

    def usage(self) -> dict[str, int]:
        """done / interrupted 事件里的 usage 字段。"""
        return {
            "input_tokens": self.total_input,
            "output_tokens": self.total_output,
            "cache_read_tokens": self.cache_read,
            "cache_creation_tokens": self.cache_creation,
        }

    def stats(self, *, llm_calls: int, tool_calls: int) -> dict[str, Any]:
        """done 事件里的 stats 字段（缓存命中率、平均每次调用消耗）。"""
        total_in = self.total_input
        total_out = self.total_output
        return {
            "llm_calls": llm_calls,
            "tool_calls": tool_calls,
            "cache_hit_ratio": round(self.cache_read / max(total_in, 1) * 100, 1),
            "avg_tokens_per_call": (total_in + total_out) // max(llm_calls, 1),
        }
