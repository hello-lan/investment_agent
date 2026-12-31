"""执行循环基类：封装公共运行时能力与可覆写生命周期钩子。"""

import asyncio
import copy
import logging
import uuid
from collections.abc import Iterable, Mapping, Sequence
from types import MappingProxyType
from typing import AsyncGenerator, Callable

from ._signals import _Terminal, _Value
from ...constants import EventType, StopReason
from ...llm.provider import ModelProvider, LLMResponse, ToolCall
from ...prompts.builder import PromptBuilder
from .run_state import RunState
from ..execution.token_meter import TokenMeter
from ..execution.tool_executor import ToolExecutor, LoopDetector
from .safety_checker import SafetyChecker
from ...context.trimmer import ContextTrimmer
from ...config import EngineConfig
from ...prompts import (
    DATE_NOTE,
    DATE_NOTE_RE,
    LOOP_RECOVERY_PROMPT,
    PROGRESS_EVAL,
    TRUNCATION_CONTINUE_PROMPT,
    WRAP_UP_PROMPT,
)
from ...context.runtime_compressor import RuntimeCompressor

_log = logging.getLogger(__name__)


def _successful_plan(tool_calls, tool_results) -> dict | None:
    """本步成功写入计划时返回快照元数据，供循环结束并通知前端。"""
    by_id = {
        item.get("tool_use_id"): str(item.get("content") or "")
        for item in tool_results
    }
    ready = None
    prefix = "已写入计划:"
    for tc in tool_calls:
        if tc.name != "propose_plan":
            continue
        content = by_id.get(tc.id, "")
        if not content.startswith(prefix):
            continue
        lines = content[len(prefix):].strip().splitlines()
        path = lines[0].strip() if lines else ""
        meta = {}
        for line in lines[1:]:
            key, separator, value = line.partition("=")
            if separator:
                meta[key.strip()] = value.strip()
        overview = str((tc.input or {}).get("overview") or "").strip()
        ready = {
            "path": path,
            "overview": overview,
            "plan_id": meta.get("plan_id"),
            "version": int(meta["version"]) if meta.get("version", "").isdigit() else None,
            "plan_kind": meta.get("plan_kind") or "single",
        }
    return ready


class BaseLoopEngine:
    """执行循环基类：提供公共运行时能力与模板方法。"""

    SKILL_BODY_MAX_CHARS = 3_000      # 技能说明截断长度
    SLOW_THINK_MAX_TOKENS = 200       # 预留给子类反思阶段的单轮输出上限
    SYSTEM_PROMPT_EXCERPT_CHARS = 200 # system prompt 截取长度
    REASONING_MAX_CHARS = 300         # 推理内容保留长度
    LOOP_WHITELIST = {"run_command", "run_python_script"}  # 不受死循环检测限制的工具（挂载 Subagent 名运行时并入）

    def __init__(
        self,
        session_id: str,
        config: EngineConfig,
        system_prompt: str = "",
        provider: ModelProvider | None = None,
        temperature: float | None = None,
        max_single_turn_output_tokens: int | None = None,
        think_mode: bool | None = None,
        reasoning_effort: str | None = None,
        runtime_compressor: RuntimeCompressor | None = None,
        subagent_depth: int = 0,
    ):
        self.session_id = session_id
        self.task_id = str(uuid.uuid4())
        self._system_prompt = system_prompt
        self._prompt_builder: PromptBuilder | None = None
        self.provider = provider
        self.tools: list[dict] = []
        self.tool_handlers: dict[str, Callable] = {}
        # 工具风险等级（name → L0..L4），供上下文预算按风险裁剪时保留只读工具
        self.tool_risk_levels: dict[str, int] = {}
        self._skills: list = []
        self._run = RunState()
        self.storage = None

        self.temperature = temperature
        self.max_single_turn_output_tokens = max_single_turn_output_tokens
        self.think_mode = think_mode
        self.reasoning_effort = reasoning_effort

        # 引擎参数：全部来自 config
        self.max_steps = config.max_steps
        self.slow_think_interval = config.slow_think_interval
        self.loop_mode = config.loop_mode
        self.token_budget = config.token_budget
        self.subagent_token_budget = getattr(config, "subagent_token_budget", 100_000)
        # L1 子运行时默认（供 resolve_subagent_runtime_config 读取）
        self.subagent_runtime_defaults = dict(getattr(config, "subagent", None) or {})
        self.loop_threshold = config.loop_detection_threshold
        self.runtime_context_compression_enabled = getattr(
            config,
            "runtime_context_compression_enabled",
            True,
        )
        self.context_trim_token_threshold = config.context_trim_token_threshold

        # 上下文卸载参数（子Agent创建时需要读取）
        self.offload_threshold = config.offload_threshold
        self.offload_summary_strategy = config.offload_summary_strategy
        self.offload_summary_chars = config.offload_summary_chars
        self.subagent_workspace_dir = config.subagent_workspace_dir

        self.tokens = TokenMeter()
        self._last_input_tokens = 0       # 上一次 LLM 调用的 input_tokens（非累计，用于阈值判断）
        self._llm_call_count = 0          # LLM 调用次数统计
        self._tool_call_count = 0         # 工具调用次数统计
        self._start_ts = 0.0              # 会话开始时间戳

        self._cached_role_system: str | None = None
        self.subagent_depth = subagent_depth
        self.max_subagent_depth = config.max_subagent_depth
        self.max_parallel_subagents = getattr(config, "max_parallel_subagents", 3)
        self.loop_state = None  # 预留给不同 loop 子类维护私有状态

        # ── 组合组件 ──
        self._tool_executor = ToolExecutor()
        self._safety = SafetyChecker()
        self._trimmer = ContextTrimmer(
            compressor=runtime_compressor,
            token_threshold=config.context_trim_token_threshold,
        )

        self._messages: list[dict] = []
        self._loop_recoveries = 0
        self._force_no_tools = False

    # ── Token 计量（对外保持旧字段名，内部统一走 TokenMeter）──────────

    @property
    def total_input_tokens(self) -> int:
        """本引擎自身累计输入 token（不含子 Agent）。"""
        return self.tokens.input

    @total_input_tokens.setter
    def total_input_tokens(self, value: int) -> None:
        self.tokens.input = int(value)

    @property
    def total_output_tokens(self) -> int:
        """本引擎自身累计输出 token（不含子 Agent）。"""
        return self.tokens.output

    @total_output_tokens.setter
    def total_output_tokens(self, value: int) -> None:
        self.tokens.output = int(value)

    @property
    def total_cache_read_tokens(self) -> int:
        return self.tokens.cache_read

    @total_cache_read_tokens.setter
    def total_cache_read_tokens(self, value: int) -> None:
        self.tokens.cache_read = int(value)

    @property
    def total_cache_creation_tokens(self) -> int:
        return self.tokens.cache_creation

    @total_cache_creation_tokens.setter
    def total_cache_creation_tokens(self, value: int) -> None:
        self.tokens.cache_creation = int(value)

    @property
    def billed_input_tokens(self) -> int:
        """子 Agent 累计输入 token（仅费用统计，不占本引擎预算）。"""
        return self.tokens.billed_input

    @billed_input_tokens.setter
    def billed_input_tokens(self, value: int) -> None:
        self.tokens.billed_input = int(value)

    @property
    def billed_output_tokens(self) -> int:
        """子 Agent 累计输出 token（仅费用统计，不占本引擎预算）。"""
        return self.tokens.billed_output

    @billed_output_tokens.setter
    def billed_output_tokens(self, value: int) -> None:
        self.tokens.billed_output = int(value)

    # ── 注册 / 属性 ──────────────────────────────────────────────────

    def register_tool(
        self, schema: dict, handler: Callable, risk_level: int = 0,
    ) -> None:
        """注册工具：schema 给 LLM 看，handler 执行实际逻辑。

        risk_level 参与上下文预算裁剪（预算不足时优先剔除高风险工具）。
        """
        self.tools.append(schema)
        self.tool_handlers[schema["name"]] = handler
        self.tool_risk_levels[schema["name"]] = int(risk_level or 0)

    def register_skill(self, skill) -> None:
        """注册技能：记录 skill 对象，供 system_prompt property 拼接 prompt"""
        self._skills.append(skill)
        self._run.allowed_skills.add(skill.name)
        self._prompt_builder = None

    @property
    def system_prompt(self) -> str | list[dict]:
        """动态拼接：基础 prompt + 项目路径 + 已注册 skill 的名称/描述"""
        if self._prompt_builder is None:
            delegation_tool_names = sorted(self._run.mounted_subagents)
            self._prompt_builder = PromptBuilder(
                self._system_prompt,
                self._skills,
                delegation_tool_names=delegation_tool_names,
                mounted_subagents=list(self._run.mounted_subagents.values()),
            )
        return self._prompt_builder.build()

    @system_prompt.setter
    def system_prompt(self, value: str) -> None:
        self._system_prompt = value
        self._prompt_builder = None

    def interrupt(self) -> None:
        """发送中断信号，优雅停止当前任务"""
        self._run.interrupt.set()

    @staticmethod
    def _append_user_note(messages: list[dict], text: str) -> None:
        """把系统提示并入最后一条 user 消息，避免连续两条 user 破坏协议。"""
        if messages and messages[-1].get("role") == "user":
            last = messages[-1]
            content = last.get("content", "")
            if isinstance(content, str):
                last["content"] = (content + "\n\n" + text).strip()
                return
            if isinstance(content, list):
                last["content"] = list(content) + [{"type": "text", "text": text}]
                return
        messages.append({"role": "user", "content": text})

    # ── 对外配置面 ────────────────────────────────────────────────────
    # 编排层（runner / subagent_runtime / 群聊 / 工具模块）只能通过以下
    # 方法表达意图，不得直接读写引擎私有字段。

    def append_system_prompt(self, text: str) -> None:
        """向基础 system prompt 追加一段说明，并失效 prompt 缓存。"""
        if not text:
            return
        self._system_prompt += text
        self._prompt_builder = None

    def set_allowed_skills(self, names: Iterable[str]) -> None:
        """整体替换允许访问的技能名集合（应为依赖展开后的结果）。"""
        self._run.allowed_skills = {str(name) for name in names}

    @property
    def allowed_skills(self) -> frozenset[str]:
        """允许访问的技能名（只读快照）。"""
        return frozenset(self._run.allowed_skills)

    def mount_subagents(self, subagents: Iterable[dict]) -> None:
        """整体替换已挂载的用户定义 Subagent，并失效 prompt 缓存。"""
        mounted: dict[str, dict] = {}
        for sa in subagents:
            name = sa.get("name") if isinstance(sa, dict) else None
            if name:
                mounted[name] = sa
        self._run.mounted_subagents = mounted
        self._prompt_builder = None

    @property
    def mounted_subagents(self) -> Mapping[str, dict]:
        """已挂载的 Subagent 定义（只读视图）。"""
        return MappingProxyType(self._run.mounted_subagents)

    def set_delegation(
        self,
        definitions: Mapping[str, dict],
        chain: Sequence[dict] = (),
    ) -> None:
        """设置可下放的元 Subagent 快照与当前委派链。"""
        self._run.delegation_definitions = dict(definitions)
        self._run.delegation_chain = tuple(chain)

    @property
    def delegation_definitions(self) -> Mapping[str, dict]:
        """可下放的元 Subagent 定义（只读视图）。"""
        return MappingProxyType(self._run.delegation_definitions)

    @property
    def delegation_chain(self) -> tuple[dict, ...]:
        """祖先委派链，用于防环去重。"""
        return self._run.delegation_chain

    def is_task_delegated(self, task_fp: str) -> bool:
        """本引擎是否已派出过相同任务指纹。"""
        return task_fp in self._run.delegated_task_fps

    def mark_task_delegated(self, task_fp: str) -> None:
        """登记已派出的任务指纹。调用方需确保所有校验已通过。"""
        self._run.delegated_task_fps.add(task_fp)

    @property
    def interrupt_event(self) -> asyncio.Event:
        """中断事件对象，供子引擎绑定共享。"""
        return self._run.interrupt

    def bind_interrupt_event(self, event: asyncio.Event) -> None:
        """共享外部中断事件（子引擎沿用父引擎 / 群聊的中断源）。"""
        self._run.interrupt = event

    @property
    def interrupted(self) -> bool:
        """是否已收到中断信号。"""
        return self._run.interrupt.is_set()

    def messages_snapshot(self) -> list[dict]:
        """当前消息列表的深拷贝快照。"""
        return copy.deepcopy(self._messages)

    # ── 模板方法 / Hook ───────────────────────────────────────────────

    def prepare_run(self, messages: list[dict]) -> list[dict]:
        """运行前准备：默认注入日期信息。"""
        if messages:
            self._inject_date(messages)
        return messages

    async def before_step(self, messages: list[dict], step: int) -> AsyncGenerator:
        """每步开始前的 hook。默认无操作。"""
        yield _Value(messages)

    async def maybe_pre_llm_phase(self, messages: list[dict], step: int) -> AsyncGenerator:
        """LLM 调用前的 hook。默认无操作。"""
        yield _Value(messages)

    async def call_model(self, messages: list[dict], step: int) -> AsyncGenerator:
        """调用模型。默认复用公共 LLM 调用逻辑。"""
        async for event in self._call_llm(messages, step):
            yield event

    async def after_llm_response(
        self, messages: list[dict], response: LLMResponse, step: int,
    ) -> AsyncGenerator:
        """处理模型响应。默认复用公共响应处理逻辑。"""
        async for event in self._process_response(messages, response, step):
            yield event

    def on_tool_calls_received(self, tool_calls: list[ToolCall]) -> None:
        """接收到 tool_calls 后的 hook。默认无操作。"""

    def on_tool_results(self, tool_calls: list[ToolCall], has_error: bool) -> None:
        """工具执行完成后的 hook。默认无操作。"""

    async def execute_actions(self, tool_calls: list[ToolCall]) -> AsyncGenerator:
        """执行动作层。当前默认动作为工具调用。"""
        tool_results = []
        has_error = False
        async for event in self._tool_executor.execute(tool_calls, self):
            if isinstance(event, _Value):
                tool_results = event.value
            else:
                # 只有工具执行失败（未注册 / 抛异常 / 子任务报错）才算 error，
                # 不再根据输出文本里是否含 "error" 猜测。
                if event.get("type") == EventType.TOOL_RESULT and event.get("is_error"):
                    has_error = True
                yield event
        yield _Value((tool_results, has_error))

    async def after_actions(
        self,
        messages: list[dict],
        tool_results: list[dict],
        tool_calls: list[ToolCall],
        step: int,
        has_error: bool,
    ) -> AsyncGenerator:
        """动作执行后的 hook。默认记录结果并回灌上下文。"""
        self.on_tool_results(tool_calls, has_error)
        messages.append({"role": "user", "content": tool_results})
        yield _Value(messages)

    def build_done_event(self) -> dict:
        """构造 done 事件。"""
        return {
            "type": EventType.DONE,
            "usage": self.tokens.usage(),
            "stats": self.tokens.stats(
                llm_calls=self._llm_call_count,
                tool_calls=self._tool_call_count,
            ),
        }

    # ── 主循环 ────────────────────────────────────────────────────────

    async def run(self, messages: list[dict]) -> AsyncGenerator[dict, None]:
        """通用执行循环：子类主要通过 hook 扩展。"""
        if not self.provider:
            yield {"type": EventType.ERROR, "message": "No model provider configured."}
            return

        self._start_ts = __import__("time").monotonic()
        loop_whitelist = set(self.LOOP_WHITELIST) | set(self._run.mounted_subagents)
        loop_detector = LoopDetector(
            self.loop_threshold, loop_whitelist,
        )
        step = 0
        self._loop_recoveries = 0
        self._force_no_tools = False

        messages = self.prepare_run(messages)
        self._messages = messages

        while step < self.max_steps:
            safety_result = self._safety.check(self, step, messages)
            if safety_result.stop_event:
                self._messages = messages
                yield safety_result.stop_event
                return

            step += 1
            self._messages = messages
            yield {"type": EventType.STEP_START, "step": step}

            async for event in self.before_step(messages, step):
                if isinstance(event, _Value):
                    messages = event.value
                else:
                    yield event

            messages, trim_event = await self._trimmer.maybe_trim(
                messages, step, self._last_input_tokens,
            )
            self._messages = messages
            if trim_event:
                yield trim_event

            async for event in self.maybe_pre_llm_phase(messages, step):
                if isinstance(event, _Value):
                    messages = event.value
                else:
                    yield event
            self._messages = messages

            response = None
            async for event in self.call_model(messages, step):
                if isinstance(event, _Value):
                    response = event.value
                else:
                    yield event
            if not response:
                self._messages = messages
                return

            has_tool_calls = False
            async for event in self.after_llm_response(messages, response, step):
                if isinstance(event, _Value):
                    has_tool_calls = event.value
                elif isinstance(event, _Terminal):
                    if event.event is not None:
                        yield event.event
                    if event.event is not None and event.event.get("type") == EventType.DONE:
                        self._messages = messages
                        return
                    break
                else:
                    yield event

            if has_tool_calls:
                self.on_tool_calls_received(response.tool_calls)

                if loop_detector.check(response.tool_calls):
                    skipped = []
                    for tc in response.tool_calls:
                        skipped.append({
                            "type": EventType.TOOL_RESULT,
                            "tool_use_id": tc.id,
                            "content": "检测到重复工具调用，本次已跳过。",
                        })
                        yield {
                            "type": EventType.TOOL_RESULT,
                            "tool": tc.name,
                            "output": "检测到重复工具调用，本次已跳过。",
                            "duration_ms": 0,
                            "is_error": True,
                        }
                    messages.append({"role": "user", "content": skipped})
                    if self._loop_recoveries < 1:
                        self._loop_recoveries += 1
                        self._append_user_note(messages, LOOP_RECOVERY_PROMPT)
                        self._messages = messages
                        continue
                    self._force_no_tools = True
                    self._append_user_note(messages, WRAP_UP_PROMPT)
                    async for event in self._finish_without_tools(messages, step):
                        yield event
                    return

                self._tool_call_count += len(response.tool_calls)
                tool_results = []
                has_error = False
                async for event in self.execute_actions(response.tool_calls):
                    if isinstance(event, _Value):
                        tool_results, has_error = event.value
                    else:
                        yield event

                async for event in self.after_actions(
                    messages, tool_results, response.tool_calls, step, has_error,
                ):
                    if isinstance(event, _Value):
                        messages = event.value
                    elif isinstance(event, _Terminal):
                        if event.event is not None:
                            yield event.event
                        self._messages = messages
                        return
                    else:
                        yield event
                self._messages = messages
                ready = _successful_plan(response.tool_calls, tool_results)
                if ready:
                    event = {
                        "type": EventType.PLAN_READY,
                        "path": ready["path"],
                        "overview": ready["overview"],
                        "plan_kind": ready["plan_kind"],
                        "status": "pending_approval",
                    }
                    if ready.get("plan_id"):
                        event["plan_id"] = ready["plan_id"]
                    if ready.get("version"):
                        event["version"] = ready["version"]
                    yield event
                    yield self.build_done_event()
                    return
        else:
            self._append_user_note(messages, WRAP_UP_PROMPT)
            async for event in self._finish_without_tools(messages, step):
                yield event

    # ── 公共辅助方法 ─────────────────────────────────────────────────

    @classmethod
    def _strip_date_note(cls, text: str) -> str:
        """去掉已有的日期说明，避免快照回放时叠多层。"""
        return DATE_NOTE_RE.sub("", text, count=1)

    @classmethod
    def _inject_date(cls, messages: list[dict]) -> None:
        """将当前日期注入到第一条消息开头（避免破坏 system prompt cache）。"""
        from datetime import datetime
        now = datetime.now()
        date_note = DATE_NOTE.format(
            year=now.year,
            month=now.month,
            day=now.day,
            hour=now.hour,
            minute=now.minute,
        )
        msg = messages[0]
        content = msg.get("content", "")
        if isinstance(content, str):
            msg["content"] = date_note + cls._strip_date_note(content)
        elif isinstance(content, list):
            if content and isinstance(content[0], dict) and content[0].get("type") == "text":
                first = dict(content[0])
                first["text"] = date_note + cls._strip_date_note(str(first.get("text", "")))
                msg["content"] = [first] + content[1:]
            else:
                msg["content"] = [{"type": "text", "text": date_note}] + content

    async def _finish_without_tools(
        self, messages: list[dict], step: int,
    ) -> AsyncGenerator:
        """额度用尽或死循环二次触发时，强制无工具收尾。"""
        self._force_no_tools = True
        response = None
        async for event in self.call_model(messages, step):
            if isinstance(event, _Value):
                response = event.value
            else:
                yield event
        self._force_no_tools = False
        if not response:
            self._messages = messages
            yield {
                "type": EventType.ERROR,
                "message": f"Max steps ({self.max_steps}) reached.",
            }
            return
        if response.tool_calls:
            response.tool_calls = []
        assistant_msg = self._build_assistant_message(response)
        messages.append(assistant_msg)
        self._messages = messages
        if not (response.content or "").strip():
            yield {
                "type": EventType.TEXT_DELTA,
                "step": step,
                "content": "本轮执行额度已用尽，已根据现有结果收尾。",
            }
        yield self.build_done_event()

    async def _call_llm(self, messages: list[dict], step: int) -> AsyncGenerator:
        """调用 LLM，yield llm_request / llm_response / text_delta 事件。"""
        yield {
            "type": EventType.LLM_REQUEST,
            "step": step,
            "messages": messages,
        }
        system = self.system_prompt
        tools = None if self._force_no_tools else (list(self.tools) if self.tools else None)

        chat_kwargs: dict = {
            "messages": self.provider.convert_messages(messages),
            "system": system,
            "tools": tools,
        }
        if self._force_no_tools:
            chat_kwargs["tool_choice"] = "none"
        if self.temperature is not None:
            chat_kwargs["temperature"] = self.temperature
        if self.max_single_turn_output_tokens is not None:
            chat_kwargs["max_tokens"] = self.max_single_turn_output_tokens
        if self.think_mode is not None:
            chat_kwargs["thinking"] = self.think_mode
            if self.think_mode and self.reasoning_effort:
                chat_kwargs["reasoning_effort"] = self.reasoning_effort

        try:
            response: LLMResponse = await self.provider.chat(**chat_kwargs)
        except Exception as e:
            yield {"type": EventType.ERROR, "message": str(e)}
            return

        self.tokens.add_response(response)
        self._last_input_tokens = response.input_tokens
        self._llm_call_count += 1

        yield {
            "type": EventType.LLM_RESPONSE,
            "step": step,
            "input_tokens": response.input_tokens,
            "output_tokens": response.output_tokens,
            "cache_read_tokens": response.cache_read_tokens,
            "cache_creation_tokens": response.cache_creation_tokens,
            "content": response.content or "",
            "reasoning": response.reasoning_content or "",
            "tool_calls": [
                {"name": tc.name, "input": tc.input}
                for tc in (response.tool_calls or [])
            ],
        }

        if response.reasoning_content:
            yield {
                "type": EventType.REASONING,
                "step": step,
                "content": response.reasoning_content,
            }

        if response.content:
            yield {
                "type": EventType.TEXT_DELTA,
                "step": step,
                "content": response.content,
            }

        yield _Value(response)

    async def _process_response(
        self, messages: list[dict], response: LLMResponse, step: int,
    ) -> AsyncGenerator:
        """处理 LLM 响应：构造 assistant 消息，处理截断或完成。"""
        if not response.tool_calls:
            if response.stop_reason == StopReason.LENGTH:
                if response.content:
                    messages.append({"role": "assistant", "content": response.content})
                messages.append({"role": "user", "content": TRUNCATION_CONTINUE_PROMPT})
                yield {
                    "type": EventType.TEXT_DELTA,
                    "step": step,
                    "content": "\n\n[输出被截断，自动请求继续...]\n\n",
                }
                yield _Terminal(None)
                return

            assistant_msg = self._build_assistant_message(response)
            messages.append(assistant_msg)
            yield _Terminal(self.build_done_event())
            return

        assistant_content = []
        if response.reasoning_content:
            assistant_content.append({
                "type": "reasoning",
                "content": self._store_reasoning(response.reasoning_content),
            })
        if response.extra_blocks:
            assistant_content.extend(response.extra_blocks)
        if response.content:
            assistant_content.append({"type": "text", "text": response.content})
        for tc in response.tool_calls:
            assistant_content.append({
                "type": "tool_use", "id": tc.id, "name": tc.name, "input": tc.input,
            })
        messages.append({"role": "assistant", "content": assistant_content})
        yield _Value(True)

    def _build_assistant_message(self, response: LLMResponse) -> dict:
        """构造 assistant 消息（兼容 Anthropic content block 格式）。"""
        if response.reasoning_content or response.extra_blocks:
            blocks = []
            if response.reasoning_content:
                blocks.append({
                    "type": "reasoning",
                    "content": self._store_reasoning(response.reasoning_content),
                })
            blocks.extend(response.extra_blocks)
            if response.content:
                blocks.append({"type": "text", "text": response.content})
            return {"role": "assistant", "content": blocks}
        return {"role": "assistant", "content": response.content}

    def _extract_role_from_system(self) -> str:
        """从 system_prompt 中提取角色定义（第一段），用于精简 system。"""
        if self._cached_role_system is not None:
            return self._cached_role_system

        prompt = self.system_prompt or ""
        if isinstance(prompt, list):
            for block in prompt:
                if isinstance(block, dict) and block.get("type") == "text":
                    prompt = block.get("text", "")
                    break
            else:
                return PROGRESS_EVAL

        for marker in ("\n\n", "\n##", "\n# "):
            idx = prompt.find(marker)
            if idx != -1:
                prompt = prompt[:idx]
                break

        prompt = prompt.strip()
        max_chars = self.SYSTEM_PROMPT_EXCERPT_CHARS
        if len(prompt) > max_chars:
            prompt = prompt[:max_chars].rsplit("。", 1)[0] + "。"
        result = prompt + " " + PROGRESS_EVAL
        self._cached_role_system = result
        return result

    def _store_reasoning(self, content: str) -> str:
        """写入对话历史的推理内容。

        Think Mode 开启时保留全文（DeepSeek 带 tools 时要求回传完整 reasoning_content）；
        否则按 REASONING_MAX_CHARS 截断以节省上下文。
        """
        if self.think_mode:
            return content
        return self._truncate_reasoning(content)

    def _truncate_reasoning(self, content: str, max_chars: int | None = None) -> str:
        """截断推理内容：短于 max_chars 完整保留，否则保留首尾各一半。"""
        if max_chars is None:
            max_chars = self.REASONING_MAX_CHARS
        if len(content) <= max_chars:
            return content
        half = max_chars // 2
        return content[:half] + "\n...[推理已截断]...\n" + content[-half:]
