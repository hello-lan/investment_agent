"""AgentRunner — Agent 完整生命周期的封装入口。

FastAPI 层只需引入此类，注入依赖后调用 start() / setup() / prepare_context() / cleanup()。
"""

from __future__ import annotations

import copy
import shutil
from typing import ClassVar

from .config import AgentRunConfig, EngineConfig
from .prompts import OFFLOAD_AWARE_PROMPT, OFFLOAD_NO_SHELL
from .constants import ProviderType
from .context.context_offloader import ContextOffloader
from .context.manager import ContextManager, ContextResult
from .context.runtime_compressor import CompressRuntimeCompressor, NoOpRuntimeCompressor
from .core.base_loop import BaseLoopEngine
from .core.loop_factory import create_loop_engine
from .paths import session_offload_dir, subagent_tmp_dir
from .protocols import LifecycleHooks, Storage
from .registry_container import AgentRegistry
from .skills.dependency import expand_with_dependencies
from .tools.access_policy import AccessPolicy
from ..config import ROOT_DIR


class AgentRunner:
    """封装 Agent 完整生命周期：创建 → 执行 → 持久化 → 清理。

    依赖（构造注入）:
        storage:  持久化实现 (Storage 协议)
        context:   上下文管理策略，默认 TokenBudgetManager
    """

    _engines: ClassVar[dict[str, BaseLoopEngine]] = {}

    def __init__(
        self,
        storage: Storage,
        context: ContextManager | None = None,
    ):
        self._storage = storage
        self._context = context
        # 运行时状态
        self._config: AgentRunConfig | None = None
        self._context_result: ContextResult | None = None
        self._assistant_content: str = ""
        self._turn_user_message_id: str | None = None

    # ── Public API ────────────────────────────────────────────────────────

    async def start(
        self,
        session_id: str,
        config: AgentRunConfig,
        message: str,
        context_mode: str | None = None,
        collaboration_mode: str | None = None,
    ) -> tuple[str, str]:
        """准备对话：创建会话、保存用户消息、创建引擎、注册工具。

        Returns:
            (task_id, session_id)
        """
        self._config = config

        # 1. 创建或复用会话
        await self._storage.create_or_get_session(
            session_id=session_id,
            agent_id=config.agent_id,
            title=message,
            context_mode=context_mode,
            collaboration_mode=collaboration_mode,
        )

        # 2. 创建引擎（含工具/技能注册）
        from .tools.http_retrieve import refresh_instance_cache
        await refresh_instance_cache()
        mode = await self._storage.get_collaboration_mode(session_id)
        engine = self._create_engine(config, session_id, collaboration_mode=mode)

        # 3. 保存用户消息，归属到本轮 task，便于按 task 导出执行日志
        self._turn_user_message_id = await self._storage.save_user_message(
            session_id, message, task_id=engine.task_id,
        )

        self._engines[engine.task_id] = engine
        return engine.task_id, session_id

    async def setup(
        self,
        session_id: str,
        config: AgentRunConfig,
    ) -> tuple[str, str]:
        """准备重试对话：复用已有会话（不重复保存用户消息），创建新引擎。

        与 start() 相同但跳过 save_user_message()，因为用户消息已在 DB 中。
        """
        self._config = config

        # 1. 复用已有会话
        await self._storage.create_or_get_session(
            session_id=session_id,
            agent_id=config.agent_id,
            title="",  # 重试时不更新标题
        )
        self._turn_user_message_id = await self._storage.latest_user_message_id(session_id)

        # 2. 创建引擎（含工具/技能注册）
        from .tools.http_retrieve import refresh_instance_cache
        await refresh_instance_cache()
        mode = await self._storage.get_collaboration_mode(session_id)
        engine = self._create_engine(config, session_id, collaboration_mode=mode)

        # 重试的新 task 接管该用户消息
        await self._storage.set_message_task(self._turn_user_message_id, engine.task_id)

        self._engines[engine.task_id] = engine
        return engine.task_id, session_id

    async def prepare_context(
        self,
        task_id: str,
        *,
        hooks: LifecycleHooks | None = None,
    ) -> list[dict]:
        """准备上下文：加载历史消息、运行上下文管理、应用到引擎。

        供 TaskManager 调用。返回准备好的消息列表。
        """
        engine = self._engines.get(task_id)
        if not engine:
            return []

        # 0. 填充 hooks 的 session_id / agent_name
        if hooks:
            hooks.session_id = getattr(hooks, "session_id", "") or engine.session_id
            if self._config and hasattr(hooks, "agent_name"):
                hooks.agent_name = hooks.agent_name or self._config.agent_name

        # 1. 加载历史消息（chat 只含可见对话，full 用最新完整快照）
        mode = await self._storage.get_context_mode(engine.session_id)
        messages = await self._storage.load_messages(engine.session_id, mode=mode)

        # 2. 上下文管理
        context_mgr = self._context or ContextManager(
            self._config.context if self._config else {},
            provider_type=getattr(engine.provider, "provider_type", ProviderType.ANTHROPIC),
            model_name=getattr(engine.provider, "model", "unknown"),
        )

        result = await context_mgr.prepare(
            system_prompt=engine.system_prompt,
            tools=engine.tools,
            messages=messages,
            risk_levels=getattr(engine, "tool_risk_levels", None),
        )
        self._context_result = result

        # 应用上下文管理结果
        engine.system_prompt = result.system_prompt
        if "tools_reduced" in result.warnings:
            engine.tools = result.tools
            kept_names = {t["name"] for t in result.tools}
            for name in list(engine.tool_handlers):
                if name not in kept_names:
                    del engine.tool_handlers[name]
                    engine.tool_risk_levels.pop(name, None)

        # 3. 触发 context_budget hook
        if hooks and hasattr(hooks, "on_context_budget"):
            await hooks.on_context_budget(result)

        return result.messages

    @property
    def storage(self) -> Storage:
        """公开 Storage 实例，供 TaskManager 等外部组件使用。"""
        return self._storage

    @property
    def context_result(self) -> ContextResult | None:
        """获取上下文管理的结果（prepare_context 后可用）。"""
        return self._context_result

    def turn_user_message_id(self) -> str | None:
        """本轮用户消息 id，供上下文快照关联。"""
        return self._turn_user_message_id

    def full_messages(self, task_id: str) -> list[dict]:
        """本轮结束时引擎里的完整消息列表（深拷贝）。"""
        engine = self._engines.get(task_id)
        if not engine:
            return []
        return copy.deepcopy(getattr(engine, "_messages", None) or [])

    def set_assistant_content(self, content: str) -> None:
        """设置 assistant 回复内容（由 TaskManager 在任务完成后调用）。"""
        self._assistant_content = content

    def cleanup(self, task_id: str) -> None:
        """移除引擎，释放内存，清理卸载临时文件。"""
        engine = self._engines.pop(task_id, None)
        # 清理上下文卸载临时文件
        session_id = engine.session_id if engine else task_id
        shutil.rmtree(session_offload_dir(ROOT_DIR, session_id), ignore_errors=True)
        shutil.rmtree(subagent_tmp_dir(ROOT_DIR, session_id), ignore_errors=True)

    @classmethod
    def get_engine(cls, task_id: str) -> BaseLoopEngine | None:
        """获取指定任务的引擎实例。"""
        return cls._engines.get(task_id)

    @classmethod
    def interrupt(cls, task_id: str) -> bool:
        """中断指定任务的 Agent 执行。"""
        engine = cls._engines.get(task_id)
        if engine:
            engine.interrupt()
            return True
        return False

    def create_engine_for_config(
        self,
        config: AgentRunConfig,
        session_id: str,
        collaboration_mode: str = "agent",
    ) -> BaseLoopEngine:
        """按运行配置创建引擎，但不注册为独立任务。

        供群聊成员引擎等"从属执行者"复用主 Agent 的构建逻辑
        （模型、系统提示、工具、技能、嵌套 Subagent 等）。
        """
        return self._create_engine(
            config, session_id, collaboration_mode=collaboration_mode
        )

    # ── Internal helpers ──────────────────────────────────────────────────

    def _create_engine(
        self,
        config: AgentRunConfig,
        session_id: str,
        collaboration_mode: str = "agent",
    ) -> BaseLoopEngine:
        """创建引擎并注册工具/技能。start() 和 setup() 共用。"""
        # 展开 orch 技能依赖，供文件作用域 / AccessPolicy / 委派使用
        all_skill_names = expand_with_dependencies(config.skills) if config.skills else []

        # 创建注册容器 + 编目默认工具（已启用技能目录可被 list/read）
        registry = AgentRegistry()
        registry.bootstrap_default_tools(skill_names=all_skill_names)
        main_scope = registry.get_tool("read_file").scope

        # 创建 offloader + trimmer
        needs_compressor = (
            config.runtime_context_compression_enabled
            and config.context_trim_token_threshold > 0
        )
        if needs_compressor:
            offload_dir = session_offload_dir(ROOT_DIR, session_id)
            offloader = ContextOffloader(
                offload_dir,
                threshold=config.offload_threshold,
                summary_strategy=config.offload_summary_strategy,
                summary_chars=config.offload_summary_chars,
                provider=config.provider,
            )
            runtime_compressor = CompressRuntimeCompressor(
                offloader=offloader,
            )
        else:
            runtime_compressor = NoOpRuntimeCompressor()

        subagent_defaults = dict(getattr(config, "subagent", None) or {})
        flat_sub_budget = getattr(config, "subagent_token_budget", 100_000)
        if "token_budget" not in subagent_defaults and flat_sub_budget is not None:
            subagent_defaults["token_budget"] = flat_sub_budget
        resolved_sub_budget = subagent_defaults.get("token_budget", flat_sub_budget)

        engine_cfg = EngineConfig(
            max_steps=config.max_steps,
            slow_think_interval=config.slow_think_interval,
            loop_mode=config.loop_mode,
            token_budget=config.token_budget,
            subagent_token_budget=resolved_sub_budget,
            subagent=subagent_defaults,
            loop_detection_threshold=config.loop_detection_threshold,
            runtime_context_compression_enabled=config.runtime_context_compression_enabled,
            context_trim_token_threshold=(
                config.context_trim_token_threshold if needs_compressor else 0
            ),
            max_subagent_depth=config.max_subagent_depth,
            max_parallel_subagents=config.max_parallel_subagents,
            offload_threshold=config.offload_threshold,
            offload_summary_strategy=config.offload_summary_strategy,
            offload_summary_chars=config.offload_summary_chars,
            subagent_workspace_dir=config.subagent_workspace_dir,
        )
        engine = create_loop_engine(
            session_id=session_id,
            system_prompt=config.system_prompt,
            provider=config.provider,
            temperature=config.temperature,
            max_single_turn_output_tokens=config.max_single_turn_output_tokens,
            config=engine_cfg,
            runtime_compressor=runtime_compressor,
        )
        engine.storage = self._storage
        if config.agent_id:
            allowed_tools = set(config.tools)
        else:
            allowed_tools = registry.auto_bound_tools | set(config.tools)
        plan_mode = collaboration_mode == "plan"
        if plan_mode:
            from .tools.propose_plan import PLAN_BLOCKED_TOOLS
            allowed_tools = allowed_tools - PLAN_BLOCKED_TOOLS
        enable_run_command = "run_command" in allowed_tools

        # 设置允许的技能名称集合（含依赖）
        engine._allowed_skill_names = set(all_skill_names)

        # 用户定义 Subagent 挂载快照
        mounted = [] if plan_mode else list(getattr(config, "mounted_subagents", None) or [])
        engine._mounted_subagents_by_name = {
            sa["name"]: sa for sa in mounted if sa.get("name")
        }
        engine._mounted_subagent_names = set(engine._mounted_subagents_by_name)
        # 可下放的元 Subagent 快照：仅 meta=true 且已挂载的定义
        engine._delegation_definitions = {
            sa["name"]: sa
            for sa in mounted
            if sa.get("name") and sa.get("meta")
        }
        engine._delegation_chain = ()
        engine._prompt_builder = None  # 重新拼装含挂载 Subagent 的委派说明

        # skills 为空时不注册 Skill / 脚本工具，LLM 看不到也就无法调用
        if not config.skills:
            allowed_tools = allowed_tools - {"Skill", "run_python_script"}

        engine._system_prompt += main_scope.main_agent_prompt_section()
        if enable_run_command:
            policy = AccessPolicy.for_agent(str(ROOT_DIR), all_skill_names)
            engine._system_prompt += policy.prompt_section()
        if needs_compressor:
            engine._system_prompt += OFFLOAD_AWARE_PROMPT
        if not enable_run_command and needs_compressor:
            engine._system_prompt += OFFLOAD_NO_SHELL
        if enable_run_command:
            from .tools.run_command import RunCommandTool  # 延迟导入避免循环依赖
            run_tool = RunCommandTool()
            run_tool.access_policy = policy
            engine.register_tool(
                run_tool.schema, run_tool.run, risk_level=run_tool.risk_level,
            )

        # run_command 需要独立实例 + AccessPolicy（每个会话独立策略）
        allowed_tools = allowed_tools - {"run_command"}

        # 通过 registry 注册其他工具
        for tool_schema in registry.get_schemas_for_names(allowed_tools):
            tool = registry.get_tool(tool_schema["name"])
            if not tool:
                continue
            risk = getattr(tool, "risk_level", 0)

            # Skill 工具加闭包过滤，只允许访问已启用的技能
            if tool.name == "Skill" and config.skills:
                from .skills.filtered_runner import make_filtered_skill_runner
                filtered_run = make_filtered_skill_runner(
                    set(all_skill_names), tool.run,
                )
                engine.register_tool(tool_schema, filtered_run, risk_level=risk)
            else:
                engine.register_tool(tool_schema, tool.run, risk_level=risk)

        # 注册用户定义 Subagent 为动态工具（TaskTool 语义，handler 由 ToolExecutor 拦截）
        from .core.subagent_runtime import build_subagent_tool_schema

        def _subagent_placeholder(**_kwargs):
            raise NotImplementedError("用户定义 Subagent 由 ToolExecutor 拦截执行")

        for sa in mounted:
            if not sa.get("name"):
                continue
            engine.register_tool(
                build_subagent_tool_schema(sa), _subagent_placeholder, risk_level=1,
            )

        from .tools.http_retrieve import mount_retrieve_tools
        mount_retrieve_tools(engine, allowed_tools)

        # 技能加载（通过全局 loader，保持向后兼容）
        if config.skills:
            from .skills.loader import get_skill
            for name in config.skills:
                skill = get_skill(name)
                if skill:
                    engine.register_skill(skill)

        if plan_mode:
            from .tools.propose_plan import PLAN_MODE_PROMPT, ProposePlanTool
            plan_tool = ProposePlanTool(session_id)
            engine.register_tool(
                plan_tool.schema, plan_tool.run, risk_level=plan_tool.risk_level,
            )
            engine._system_prompt += PLAN_MODE_PROMPT
            engine._prompt_builder = None
        return engine
