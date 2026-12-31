"""ReAct loop adapter for the group-chat host.

The generic model/tool loop comes from ``ReactLoopEngine``. This adapter only
bridges controlled group-host tools to the existing ``GroupEngine`` task waves.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, AsyncGenerator, Callable

from ..config import EngineConfig
from ..constants import EventType, LoopMode
from ..core.loop._signals import _Terminal, _Value
from ..core.loop.react_loop import ReactLoopEngine
from ..llm.provider import ModelProvider, ToolCall


@dataclass
class HostActionResult:
    """Result returned by a group-host action batch."""

    tool_results: list[dict] = field(default_factory=list)
    has_error: bool = False
    terminal: dict | None = None


ActionExecutor = Callable[[list[ToolCall]], AsyncGenerator[Any, None]]


class GroupHostReactEngine(ReactLoopEngine):
    """Run the generic ReAct loop with group-chat controlled tools."""

    def __init__(
        self,
        *,
        session_id: str,
        provider: ModelProvider,
        tools: list[dict],
        system_prompt: str,
        max_steps: int,
        max_tokens: int,
        action_executor: ActionExecutor,
        planning: bool = False,
    ):
        super().__init__(
            session_id=session_id,
            config=EngineConfig(
                max_steps=max(1, int(max_steps or 8)),
                loop_mode=LoopMode.REACT,
            ),
            system_prompt=system_prompt,
            provider=provider,
            temperature=0.3,
            max_single_turn_output_tokens=max_tokens,
        )
        self.tools = list(tools)
        self.planning = planning
        self.action_executor = action_executor
        self.final_text = ""
        self.stop_reason = ""
        self._action_terminal: dict | None = None

    async def call_model(
        self, messages: list[dict], step: int,
    ) -> AsyncGenerator[Any, None]:
        """Reuse the base provider call while exposing only host diagnostics."""
        started = time.monotonic()
        response = None
        async for event in self._call_llm(messages, step):
            if isinstance(event, _Value):
                response = event.value
            elif event.get("type") == EventType.ERROR:
                yield event

        if response is None:
            return
        yield {
            "type": EventType.COORDINATOR_LLM,
            "purpose": "react_planning" if self.planning else "react_discussion",
            "mode": "react",
            "loop_mode": "react",
            "step": step,
            "success": True,
            "stop_reason": getattr(response, "stop_reason", ""),
            "content_chars": len(getattr(response, "content", "") or ""),
            "tool_names": [
                call.name for call in (getattr(response, "tool_calls", None) or [])
            ],
            "raw_tool_call_count": int(
                getattr(response, "raw_tool_call_count", 0) or 0
            ),
            "discarded_tool_call_count": int(
                getattr(response, "discarded_tool_call_count", 0) or 0
            ),
            "parse_warnings": list(
                getattr(response, "parse_warnings", None) or []
            ),
            "max_tokens": self.max_single_turn_output_tokens,
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        }
        yield _Value(response)

    async def after_llm_response(
        self,
        messages: list[dict],
        response: Any,
        step: int,
    ) -> AsyncGenerator[Any, None]:
        """Capture normal completion and prevent text-only planning responses."""
        if not response.tool_calls:
            content = (response.content or "").strip()
            if self.planning:
                messages.append({
                    "role": "assistant",
                    "content": content or "（未调用规划工具）",
                })
                messages.append({
                    "role": "user",
                    "content": (
                        "规划模式必须继续使用群聊工具：可派发只读调研或追问，"
                        "调研充分后调用 propose_group_plan。"
                    ),
                })
                yield _Value(False)
                return
            self.final_text = content
            self.stop_reason = "final"

        async for event in super().after_llm_response(messages, response, step):
            yield event

    async def execute_actions(
        self, tool_calls: list[ToolCall],
    ) -> AsyncGenerator[Any, None]:
        """Delegate group actions without duplicating the generic tool executor."""
        action_result: HostActionResult | None = None
        async for event in self.action_executor(tool_calls):
            if isinstance(event, _Value):
                action_result = event.value
            else:
                yield event

        if action_result is None:
            action_result = HostActionResult(
                tool_results=[
                    {
                        "type": "tool_result",
                        "tool_use_id": call.id,
                        "content": "Tool error: group action executor returned no result.",
                    }
                    for call in tool_calls
                ],
                has_error=True,
            )
        self._action_terminal = action_result.terminal
        yield _Value((action_result.tool_results, action_result.has_error))

    async def after_actions(
        self,
        messages: list[dict],
        tool_results: list[dict],
        tool_calls: list[ToolCall],
        step: int,
        has_error: bool,
    ) -> AsyncGenerator[Any, None]:
        """Append tool results, then honor an explicit finish/plan terminal."""
        self.on_tool_results(tool_calls, has_error)
        messages.append({"role": "user", "content": tool_results})
        if self._action_terminal is not None:
            terminal = self._action_terminal
            self._action_terminal = None
            self.stop_reason = str(terminal.get("stop_reason") or "")
            yield _Terminal(terminal)
            return
        yield _Value(messages)
