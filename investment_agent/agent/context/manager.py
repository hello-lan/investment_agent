from __future__ import annotations

import logging
from dataclasses import dataclass, field

from .token_utils import (
    count_message_tokens,
    count_system_tokens,
    count_tokens,
    count_tool_tokens,
    get_model_context_limit,
    truncate_text,
)

from ..constants import ProviderType
from .cache_strategy import get_cache_strategy

logger = logging.getLogger(__name__)

DEFAULT_SYSTEM_MAX = 40_000
DEFAULT_TOOLS_MAX = 20_000
DEFAULT_RECENT_KEEP = 15
DEFAULT_SAFETY_MARGIN = 0.10
DEFAULT_MAX_CHARS_PER_MSG = 2000


@dataclass
class ContextResult:
    system_prompt: str | list[dict]  # list 用于 Anthropic cache_control 格式
    tools: list[dict]
    messages: list[dict]
    system_tokens: int
    tools_tokens: int
    messages_tokens: int
    total_tokens: int
    model_max_tokens: int
    warnings: list[str] = field(default_factory=list)


class ContextManager:
    """结构化上下文预算管理 — Head-Body-Tail 模式。

    Head (system + tools) 稳定可缓存，Body (旧消息摘要) 低频变更，
    Tail (最近消息) 原始保留。pre-flight 检查确保总 token 不超模型窗口。
    """

    def __init__(self, config: dict | None = None, provider_type: str = ProviderType.ANTHROPIC,
                 model_name: str | None = None):
        cfg = config or {}
        self.provider_type = provider_type
        self.model_name = model_name or "unknown"
        self.model_max = self._resolve_model_max(cfg.get("model_max_tokens"))

        budget = cfg.get("budget", {})
        self.system_max = int(budget.get("system_max_tokens", DEFAULT_SYSTEM_MAX))
        self.tools_max = int(budget.get("tools_max_tokens", DEFAULT_TOOLS_MAX))
        self.messages_max = budget.get("messages_max_tokens")

        self.safety_margin = float(cfg.get("safety_margin", DEFAULT_SAFETY_MARGIN))
        self.max_chars_per_msg = int(cfg.get("max_chars_per_msg", DEFAULT_MAX_CHARS_PER_MSG))

    # ── Main API ────────────────────────────────────────────────────

    async def prepare(
        self, system_prompt: str, tools: list[dict],
        messages: list[dict],
        risk_levels: dict[str, int] | None = None,
    ) -> ContextResult:
        """处理上下文预算，返回可直接供 engine.run() 使用的 ContextResult。

        risk_levels: 工具名 → 风险等级（L0 只读 … L4 高危）。预算不足时按等级
        升序保留，优先保住只读工具。缺省视为全部 L0。
        """
        warnings: list[str] = []

        # 1. system prompt budget
        sys_prompt, sys_tokens, sys_warn = self._fit_system(system_prompt)
        if sys_warn:
            warnings.append(sys_warn)

        # 2. tools budget
        kept_tools, tools_tokens, tools_warn = self._fit_tools(tools, risk_levels)
        if tools_warn:
            warnings.append(tools_warn)

        # 3. message budget = remaining after system + tools + safety
        safety = int(self.model_max * self.safety_margin)
        msg_budget = self.model_max - sys_tokens - tools_tokens - safety
        if self.messages_max is not None:
            msg_budget = min(msg_budget, int(self.messages_max))

        # 4. fit messages (truncate old, keep recent)
        final_messages, _, msg_warn = self._fit_messages(messages, msg_budget)
        if msg_warn:
            warnings.append(msg_warn)

        msg_tokens = sum(count_message_tokens(m, self.provider_type) for m in final_messages)
        total = sys_tokens + tools_tokens + msg_tokens

        # 5. pre-flight check
        if total > self.model_max:
            logger.warning("Context overflow %d/%d — emergency trim", total, self.model_max)
            final_messages = self._emergency_trim(final_messages, total - self.model_max)
            msg_tokens = sum(count_message_tokens(m, self.provider_type) for m in final_messages)
            total = sys_tokens + tools_tokens + msg_tokens
            warnings.append("emergency_trim")

        # 6. cache structure
        if self.provider_type == ProviderType.ANTHROPIC:
            strategy = get_cache_strategy(self.provider_type)
            sys_prompt, final_messages, cached = strategy.apply_to_messages(
                sys_prompt, final_messages
            )
            if cached:
                logger.debug("Cache markers applied: system=%d tokens, messages=%d",
                           sys_tokens, msg_tokens)

        return ContextResult(
            system_prompt=sys_prompt, tools=kept_tools, messages=final_messages,
            system_tokens=sys_tokens, tools_tokens=tools_tokens,
            messages_tokens=msg_tokens, total_tokens=total,
            model_max_tokens=self.model_max, warnings=warnings,
        )

    # ── Budget fitting ──────────────────────────────────────────────

    def _fit_system(self, prompt: str) -> tuple[str, int, str | None]:
        tokens = count_system_tokens(prompt)
        if tokens <= self.system_max:
            return prompt, tokens, None
        trimmed = self._trim_system(prompt, self.system_max)
        return trimmed, count_system_tokens(trimmed), "system_prompt_trimmed"

    def _fit_tools(
        self, tools: list[dict], risk_levels: dict[str, int] | None = None,
    ) -> tuple[list[dict], int, str | None]:
        tokens = count_tool_tokens(tools)
        if tokens <= self.tools_max:
            return list(tools), tokens, None
        # 按风险等级升序，L0 只读工具优先保留，高风险的先剔除。
        # 等级由引擎在 register_tool 时记录（schema 本身不含 risk_level）。
        levels = risk_levels or {}
        sorted_tools = sorted(
            tools, key=lambda t: levels.get(t.get("name", ""), 0),
        )
        kept, total = [], 0
        for t in sorted_tools:
            tt = count_tool_tokens([t])
            if total + tt <= self.tools_max:
                kept.append(t)
                total += tt
        return kept, total, "tools_reduced" if len(kept) < len(tools) else None

    def _fit_messages(self, messages: list[dict], budget: int) -> tuple[list[dict], int, str | None]:
        """从最新消息开始填充预算，优先保留最近的上下文。

        以完整回合为单位保留：assistant 的 tool_use 必须和随后的
        tool_result 一起留下或一起丢掉，避免拆散工具协议。
        """
        pinned: list[dict] = []
        rest = messages
        total = 0
        if messages:
            first_tokens = count_message_tokens(messages[0], self.provider_type)
            if first_tokens <= budget:
                pinned = [messages[0]]
                rest = messages[1:]
                total = first_tokens
            elif isinstance(messages[0].get("content"), str):
                trimmed_first = self._truncate_text(messages[0]["content"], budget)
                if trimmed_first:
                    pinned = [{"role": messages[0]["role"], "content": trimmed_first}]
                    rest = messages[1:]
                    total = count_message_tokens(pinned[0], self.provider_type)

        groups = self._group_tool_turns(rest)
        kept_groups: list[list[dict]] = []
        trimmed = False
        for group in reversed(groups):
            group_tokens = sum(
                count_message_tokens(m, self.provider_type) for m in group
            )
            if total + group_tokens <= budget:
                kept_groups.append(group)
                total += group_tokens
                continue
            fitted = self._truncate_group(group, budget - total)
            if fitted:
                kept_groups.append(fitted)
                total += sum(
                    count_message_tokens(m, self.provider_type) for m in fitted
                )
            trimmed = True
            break

        result: list[dict] = list(pinned)
        for group in reversed(kept_groups):
            result.extend(group)
        if not result and messages:
            result = [messages[-1]]
            trimmed = True
        warning = "messages_trimmed" if trimmed or len(result) < len(messages) else None
        return result, sum(count_message_tokens(m, self.provider_type) for m in result), warning

    @staticmethod
    def _group_tool_turns(messages: list[dict]) -> list[list[dict]]:
        """把 tool_use 与紧随其后的 tool_result 绑成一组。"""
        groups: list[list[dict]] = []
        i = 0
        while i < len(messages):
            msg = messages[i]
            group = [msg]
            if (
                msg.get("role") == "assistant"
                and ContextManager._has_tool_use(msg)
                and i + 1 < len(messages)
                and messages[i + 1].get("role") == "user"
            ):
                group.append(messages[i + 1])
                i += 2
            else:
                i += 1
            groups.append(group)
        return groups

    @staticmethod
    def _has_tool_use(msg: dict) -> bool:
        content = msg.get("content")
        if not isinstance(content, list):
            return False
        return any(
            isinstance(block, dict) and block.get("type") == "tool_use"
            for block in content
        )

    def _truncate_group(self, group: list[dict], remain: int) -> list[dict] | None:
        """预算不够放下整组时，尽量截断文本；结构化回合整组丢弃。"""
        if remain <= 16 or len(group) != 1:
            return None
        msg = group[0]
        content = msg.get("content", "")
        if not isinstance(content, str):
            return None
        trimmed = self._truncate_text(content, remain)
        if not trimmed:
            return None
        return [{"role": msg["role"], "content": trimmed}]

    # ── Trimming helpers ────────────────────────────────────────────

    def _trim_system(self, prompt: str, max_tokens: int) -> str:
        """裁剪 system prompt 中的技能正文部分。"""
        marker = "# 可用技能"
        idx = prompt.find(marker)
        if idx == -1:
            return self._truncate_text(prompt, max_tokens)

        base = prompt[:idx].rstrip()
        skills = prompt[idx:]
        base_tokens = count_system_tokens(base)
        remaining = max_tokens - base_tokens
        if remaining <= 0:
            return base

        # 按技能分节，比例裁剪
        sections = skills.split("\n\n---\n\n")
        if len(sections) <= 1:
            return base + "\n\n" + self._truncate_text(sections[0], remaining)

        # 分离 header/body
        parsed = []
        for sec in sections:
            lines = sec.strip().split("\n")
            body_start = 0
            for i, ln in enumerate(lines):
                if not ln.startswith("## ") and not ln.startswith("目录:"):
                    body_start = i
                    break
            header = "\n".join(lines[:body_start]) if body_start else ""
            body = "\n".join(lines[body_start:])
            parsed.append((header, body, count_tokens(header), count_tokens(body)))

        total_header = sum(p[2] for p in parsed)
        total_body = sum(p[3] for p in parsed)
        avail = remaining - total_header

        if avail >= total_body:
            return prompt  # fits

        if avail <= 0:
            return base + "\n\n" + "\n\n---\n\n".join(
                h + "\n...[技能正文已压缩]" for h, _, _, _ in parsed
            )

        ratio = avail / total_body
        parts = []
        for header, body, _, _ in parsed:
            limit = max(40, int(count_tokens(body) * ratio))
            parts.append(header + "\n" + self._truncate_text(body, limit) if header else
                         self._truncate_text(body, limit))
        return base + "\n\n" + "\n\n---\n\n".join(parts)

    def _truncate_text(self, text: str, max_tokens: int) -> str:
        return truncate_text(text, max_tokens, mode="tokens")

    def _emergency_trim(self, messages: list[dict], excess: int) -> list[dict]:
        """pre-flight 失败时的紧急裁剪：从头部开始缩减。"""
        remaining = excess
        result = list(messages)
        i = 0
        while i < len(result) and remaining > 0:
            msg = result[i]
            content = msg.get("content", "")
            if isinstance(content, str) and len(content) > 120:
                old_tokens = count_message_tokens(msg, self.provider_type)
                target = max(30, old_tokens - remaining)
                new_text = self._truncate_text(content, target)
                result[i] = {"role": msg["role"], "content": new_text}
                remaining -= old_tokens - count_message_tokens(result[i], self.provider_type)
            i += 1
        return result

    # ── Internal helpers ────────────────────────────────────────────

    def _resolve_model_max(self, explicit: int | None) -> int:
        if explicit is not None:
            return explicit
        return get_model_context_limit(self.model_name)
