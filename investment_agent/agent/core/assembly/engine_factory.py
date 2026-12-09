"""AgentFactory — 引擎装配的唯一路径。

主 Agent、子 Agent、群聊成员此前各自维护一份装配逻辑
（``runner._create_engine`` / ``subagent_runtime._create_child_engine``），
导致同样的行为要改两处、且容易漂移（Skill 工具过滤、委派占位工具注册、
检索工具挂载、run_command 独立实例等）。

这里把「配方描述」与「装配动作」分开：

- ``EngineRecipe`` 只描述参数，不含逻辑；
- ``AgentFactory`` 负责按统一顺序调用引擎的公开配置面。

调用方仍然负责各自特有的部分（主 Agent 的 registry 工具集、子 Agent 的
文件作用域工具等），但共享步骤不再重复实现。
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ...config import EngineConfig
from .loop_factory import create_loop_engine

if TYPE_CHECKING:
    from ...context.runtime_compressor import RuntimeCompressor
    from ..loop.base_loop import BaseLoopEngine
    from ...llm.provider import ModelProvider
    from ...tools.access_policy import AccessPolicy


@dataclass
class EngineRecipe:
    """引擎装配配方：只描述参数，装配由 :meth:`AgentFactory.build` 执行。"""

    session_id: str
    config: EngineConfig
    system_prompt: str = ""
    provider: "ModelProvider | None" = None
    temperature: float | None = None
    max_single_turn_output_tokens: int | None = None
    think_mode: bool | None = None
    reasoning_effort: str | None = None
    runtime_compressor: "RuntimeCompressor | None" = None
    subagent_depth: int = 0

    # ── 运行期共享状态（经引擎公开配置面写入）──
    allowed_skills: Sequence[str] = ()
    mounted_subagents: Sequence[dict] = ()
    delegation_definitions: Mapping[str, dict] = field(default_factory=dict)
    delegation_chain: Sequence[dict] = ()
    interrupt_event: asyncio.Event | None = None


class AgentFactory:
    """统一的引擎装配入口。所有方法只依赖引擎的公开配置面。"""

    @staticmethod
    def build(recipe: EngineRecipe) -> "BaseLoopEngine":
        """按配方创建引擎并写入共享运行状态。"""
        engine = create_loop_engine(
            session_id=recipe.session_id,
            config=recipe.config,
            system_prompt=recipe.system_prompt,
            provider=recipe.provider,
            temperature=recipe.temperature,
            max_single_turn_output_tokens=recipe.max_single_turn_output_tokens,
            think_mode=recipe.think_mode,
            reasoning_effort=recipe.reasoning_effort,
            runtime_compressor=recipe.runtime_compressor,
            subagent_depth=recipe.subagent_depth,
        )
        if recipe.interrupt_event is not None:
            engine.bind_interrupt_event(recipe.interrupt_event)
        engine.set_allowed_skills(recipe.allowed_skills)
        engine.mount_subagents(recipe.mounted_subagents)
        engine.set_delegation(
            recipe.delegation_definitions, recipe.delegation_chain,
        )
        return engine

    @staticmethod
    def attach_skills(
        engine: "BaseLoopEngine",
        requested: Sequence[str],
        allowed: Sequence[str] = (),
        *,
        with_skill_tool: bool = True,
        quick_reference: bool = False,
    ) -> None:
        """注册技能：白名单 + 带依赖过滤的 Skill 工具 + 技能正文。

        Args:
            requested: 请求启用的技能名。
            allowed: 依赖展开后的允许集；为空时按 ``requested`` 展开。
            with_skill_tool: 是否注册 Skill 工具。主 Agent 在显式选择工具时
                可能未勾选 Skill，此时只写入白名单与技能正文。
            quick_reference: 是否把技能正文摘要追加进 system prompt。
                子 Agent 需要（正文未预注入），主 Agent 不需要。
        """
        from ...skills.filtered_runner import make_filtered_skill_runner
        from ...skills.loader import get_skill
        from ...tools.skill_tool import SkillTool

        names = [str(n) for n in requested if str(n).strip()]
        allowed_set = {str(n) for n in allowed} or set(names)

        engine.set_allowed_skills(allowed_set)
        if not names:
            return

        if with_skill_tool:
            skill_tool = SkillTool()
            engine.register_tool(
                skill_tool.schema,
                make_filtered_skill_runner(allowed_set, skill_tool.run),
                risk_level=skill_tool.risk_level,
            )

        for name in names:
            skill = get_skill(name)
            if not skill:
                continue
            engine.register_skill(skill)
            if quick_reference and skill.body:
                from ...prompts import skill_quick_reference

                engine.append_system_prompt(skill_quick_reference(name, skill.body))

    @staticmethod
    def register_delegation_tools(
        engine: "BaseLoopEngine", definitions: Mapping[str, dict],
    ) -> None:
        """把可下放的 Subagent 注册为占位工具（handler 由 ToolExecutor 拦截）。"""
        from ..subagent.runtime import build_subagent_tool_schema

        def _placeholder(**_kwargs):
            raise NotImplementedError("用户定义 Subagent 由 ToolExecutor 拦截执行")

        for name, definition in definitions.items():
            if name in engine.tool_handlers:
                continue
            engine.register_tool(
                build_subagent_tool_schema(definition), _placeholder, risk_level=1,
            )

    @staticmethod
    def register_run_command(
        engine: "BaseLoopEngine", policy: "AccessPolicy",
    ) -> None:
        """注册 run_command（独立实例 + 会话级 AccessPolicy）。"""
        from ...tools.run_command import RunCommandTool

        run_tool = RunCommandTool()
        run_tool.access_policy = policy
        engine.register_tool(
            run_tool.schema, run_tool.run, risk_level=run_tool.risk_level,
        )

    @staticmethod
    def attach_retrieval(
        engine: "BaseLoopEngine", names: set[str],
    ) -> set[str]:
        """挂载检索工具，返回未被消费的工具名。"""
        from ...tools.http_retrieve import mount_retrieve_tools

        mounted = mount_retrieve_tools(engine, names)
        return set(names) - {inst.get("tool_name") for inst in mounted}
