from __future__ import annotations

import unittest
from types import SimpleNamespace

from investment_agent.agent.llm.provider import (
    ClaudeProvider,
    OpenAICompatProvider,
    _looks_like_tool_choice_error,
)
from investment_agent.agent.llm.response_parser import OpenAIResponseParser


TOOLS = [{
    "name": "propose_group_plan",
    "description": "plan",
    "input_schema": {"type": "object", "properties": {}},
}]


class ToolChoiceProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_openai_compat_passes_required_tool_choice(self) -> None:
        captured = {}

        async def create(**kwargs):
            captured.update(kwargs)
            return SimpleNamespace(
                choices=[SimpleNamespace(
                    message=SimpleNamespace(
                        content="", tool_calls=None, reasoning_content=None,
                    ),
                    finish_reason="stop",
                )],
                usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1),
            )

        provider = object.__new__(OpenAICompatProvider)
        provider.model = "deepseek-flash"
        provider.supports_cache_control = False
        provider.client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(create=create)
            )
        )

        await provider.chat(
            [{"role": "user", "content": "plan"}],
            tools=TOOLS,
            tool_choice="required",
        )

        self.assertEqual(captured["tool_choice"], "required")

    async def test_anthropic_maps_required_to_any(self) -> None:
        captured = {}

        async def create(**kwargs):
            captured.update(kwargs)
            return SimpleNamespace(
                content=[],
                usage=SimpleNamespace(
                    input_tokens=1,
                    output_tokens=1,
                    cache_read_input_tokens=0,
                    cache_creation_input_tokens=0,
                ),
                stop_reason="end_turn",
            )

        provider = object.__new__(ClaudeProvider)
        provider.model = "claude-test"
        provider.client = SimpleNamespace(
            messages=SimpleNamespace(create=create)
        )

        await provider.chat(
            [{"role": "user", "content": "plan"}],
            tools=TOOLS,
            tool_choice="required",
        )

        self.assertEqual(captured["tool_choice"], {"type": "any"})

    def test_tool_choice_error_detection(self) -> None:
        self.assertTrue(
            _looks_like_tool_choice_error("unsupported parameter: tool_choice")
        )
        self.assertFalse(_looks_like_tool_choice_error("invalid api key"))


class ResponseDiagnosticTests(unittest.TestCase):
    def _response(self, arguments: str, finish_reason: str):
        call = SimpleNamespace(
            id="call-1",
            function=SimpleNamespace(
                name="propose_group_plan",
                arguments=arguments,
            ),
        )
        return SimpleNamespace(
            choices=[SimpleNamespace(
                message=SimpleNamespace(
                    content="",
                    tool_calls=[call],
                    reasoning_content=None,
                ),
                finish_reason=finish_reason,
            )],
            usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1),
        )

    def test_malformed_arguments_are_reported(self) -> None:
        parsed = OpenAIResponseParser.parse(
            self._response("{", "tool_calls"), "test"
        )
        self.assertEqual(parsed.raw_tool_call_count, 1)
        self.assertEqual(parsed.discarded_tool_call_count, 1)
        self.assertTrue(
            any(item.startswith("malformed_tool_arguments")
                for item in parsed.parse_warnings)
        )

    def test_truncated_tool_call_is_reported(self) -> None:
        parsed = OpenAIResponseParser.parse(
            self._response('{"overview":"x"}', "length"), "test"
        )
        self.assertEqual(parsed.raw_tool_call_count, 1)
        self.assertEqual(parsed.discarded_tool_call_count, 1)
        self.assertIn("response_truncated", parsed.parse_warnings)


if __name__ == "__main__":
    unittest.main()
