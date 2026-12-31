"""Agent 包的所有抽象接口（Protocol）。

依赖方向：agent 只定义接口，app 层提供实现，agent 绝不 import app。
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, AsyncGenerator, Protocol


class ExecutionLoop(Protocol):
    """LLM 执行策略接口。

    当前实现：agent/core/loop/base_loop.py 的 BaseLoopEngine（模板方法 + 双循环子类）。
    可替换为 Tree-of-Thought、ReAct 等其他执行策略。

    system_prompt / tools / provider 等在构造时注入，
    run() 仅接收消息列表并逐事件 yield 字典。
    编排层（runner / subagent_runtime / 群聊）只允许通过下列配置面
    表达意图，不得读写引擎私有字段。
    """

    @property
    def total_input_tokens(self) -> int: ...

    @property
    def total_output_tokens(self) -> int: ...

    @property
    def total_cache_read_tokens(self) -> int: ...

    @property
    def total_cache_creation_tokens(self) -> int: ...

    # ── 对外配置面 ──

    def register_tool(self, schema: dict, handler: Any, risk_level: int = 0) -> None: ...

    def register_skill(self, skill: Any) -> None: ...

    def append_system_prompt(self, text: str) -> None:
        """向基础 system prompt 追加一段说明。"""
        ...

    def set_allowed_skills(self, names: Iterable[str]) -> None: ...

    @property
    def allowed_skills(self) -> frozenset[str]: ...

    def mount_subagents(self, subagents: Iterable[dict]) -> None: ...

    @property
    def mounted_subagents(self) -> Mapping[str, dict]: ...

    def set_delegation(
        self, definitions: Mapping[str, dict], chain: Sequence[dict] = (),
    ) -> None: ...

    @property
    def delegation_definitions(self) -> Mapping[str, dict]: ...

    @property
    def delegation_chain(self) -> tuple[dict, ...]: ...

    def is_task_delegated(self, task_fp: str) -> bool: ...

    def mark_task_delegated(self, task_fp: str) -> None: ...

    @property
    def interrupt_event(self) -> asyncio.Event: ...

    def bind_interrupt_event(self, event: asyncio.Event) -> None: ...

    @property
    def interrupted(self) -> bool: ...

    def messages_snapshot(self) -> list[dict]: ...

    def interrupt(self) -> None: ...

    async def run(
        self,
        messages: list[dict],
    ) -> AsyncGenerator[dict, None]:
        """执行 LLM 循环，逐事件 yield 字典。"""
        ...


class ContextManagerProtocol(Protocol):
    """上下文管理策略接口。

    当前实现：agent/context/manager.py 的 ContextManager（Head-Body-Tail 模式）。
    可替换为滑动窗口、分层摘要等策略。
    """

    async def prepare(
        self,
        system_prompt: str,
        tools: list[dict],
        messages: list[dict],
        risk_levels: dict[str, int] | None = None,
    ) -> Any:
        """处理上下文预算，返回 ContextResult。

        返回对象需包含以下属性：
        - system_prompt: str | list[dict]
        - tools: list[dict]
        - messages: list[dict]
        - system_tokens: int
        - tools_tokens: int
        - messages_tokens: int
        - total_tokens: int
        - model_max_tokens: int
        - warnings: list[str]

        risk_levels: 工具名 → 风险等级，预算不足时优先保留低风险工具。
        """
        ...


class Storage(Protocol):
    """持久化接口。

    agent 通过此协议读写数据，不直接依赖 app.db。
    当前实现：app/storage.py 的 SqliteStorage。
    """

    async def create_or_get_session(
        self, session_id: str, agent_id: str | None, title: str,
        context_mode: str | None = None,
        collaboration_mode: str | None = None,
        conversation_type: str | None = None,
        group_id: str | None = None,
    ) -> str:
        """创建或复用会话，返回 session_id。"""
        ...

    async def save_user_message(
        self, session_id: str, content: str, task_id: str | None = None,
    ) -> str:
        """保存用户消息，返回 message_id。"""
        ...

    async def save_assistant_message(
        self, session_id: str, content: str, task_id: str | None = None,
    ) -> str:
        """保存 assistant 回复，返回 message_id。"""
        ...

    async def save_group_message(
        self, session_id: str, content: str, speaker: str, speaker_name: str,
        task_id: str | None = None,
    ) -> str:
        """保存群聊消息（带发言者标签），返回 message_id。"""
        ...

    async def save_plan(
        self,
        *,
        session_id: str,
        plan_kind: str,
        overview: str,
        steps: list[dict],
        markdown: str,
        markdown_path: str,
        run_task_id: str | None = None,
        source_user_message_id: str | None = None,
    ) -> dict:
        """保存不可变计划版本并返回完整计划记录。"""
        ...

    async def get_latest_plan(self, session_id: str) -> dict | None:
        """查询会话最新计划版本。"""
        ...

    async def get_plan(self, plan_id: str) -> dict | None:
        """按计划 ID 查询不可变版本。"""
        ...

    async def claim_plan_for_execution(
        self, plan_id: str, session_id: str | None = None,
    ) -> dict | None:
        """原子领取可执行的计划版本。"""
        ...

    async def update_plan_status(
        self,
        plan_id: str,
        status: str,
        *,
        run_task_id: str | None = None,
        finished: bool = False,
    ) -> None:
        """更新计划执行状态。"""
        ...

    async def set_message_task(self, message_id: str | None, task_id: str) -> None:
        """把已保存的消息归到某个 task 名下。"""
        ...

    async def load_group_timeline(self, session_id: str) -> list[dict]:
        """加载群聊时间线（含 speaker / speaker_name）。"""
        ...

    async def get_session_conversation(self, session_id: str) -> dict:
        """查询会话类型与所属群聊。"""
        ...

    async def load_messages(self, session_id: str, mode: str | None = None) -> list[dict]:
        """加载会话历史。chat 为可见对话，full 为最新完整快照。"""
        ...

    async def get_context_mode(self, session_id: str) -> str:
        """查询会话的上下文回放方式：chat 或 full。"""
        ...

    async def set_context_mode(self, session_id: str, mode: str) -> None:
        """设置会话的上下文回放方式。"""
        ...

    async def get_collaboration_mode(self, session_id: str) -> str:
        """查询会话协作模式：agent 或 plan。"""
        ...

    async def set_collaboration_mode(self, session_id: str, mode: str) -> None:
        """设置会话协作模式。"""
        ...

    async def save_context_snapshot(
        self, session_id: str, user_message_id: str | None, messages: list,
    ) -> None:
        """保存一轮结束时模型实际看到的完整消息。"""
        ...

    async def latest_user_message_id(self, session_id: str) -> str | None:
        """最近一条用户消息的 id。"""
        ...

    async def rewind_and_update_user_message(
        self, session_id: str, message_id: str, content: str,
    ) -> None:
        """更新指定用户消息并删除其后的消息与相关快照。"""
        ...

    async def get_agent_config(self, agent_id: str) -> dict | None:
        """查询 agent 配置（system_prompt, model_id, skills 等）。"""
        ...

    async def get_model_config(self, model_id: str | None = None) -> dict | None:
        """查询模型配置（api_key, model, base_url 等）。默认模型时 model_id 为 None。"""
        ...

    async def get_session_agent_id(self, session_id: str) -> str | None:
        """查询会话绑定的 agent_id。"""
        ...


class LifecycleHooks(Protocol):
    """可观测性回调接口。

    当前实现：app/observability/hooks_impl.py 的 ObservabilityHooks。
    """

    async def on_event(
        self, step: int | None, event_type: str,
        detail: dict[str, Any] | None,
    ) -> None:
        """每个执行事件（tool_call, tool_result, error, slow_think）触发。"""
        ...

    async def on_cost(
        self, model: str, input_tokens: int, output_tokens: int,
        input_price: float | None = None,
        output_price: float | None = None,
        currency: str = "USD",
        cache_read_tokens: int = 0,
        cache_creation_tokens: int = 0,
    ) -> None:
        """终端事件（done/error/interrupted）时触发，记录 Token 成本和缓存指标。"""
        ...

    async def on_context_budget(self, context_result: Any) -> None:
        """上下文准备完成后触发，记录预算信息。"""
        ...

    async def on_cache_metrics(
        self, step: int | None,
        cache_read_tokens: int, cache_creation_tokens: int,
    ) -> None:
        """缓存命中/创建时触发。"""
        ...
