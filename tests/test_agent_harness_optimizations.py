from __future__ import annotations

import unittest

from investment_agent.agent.context.context_offloader import (
    DEFAULT_TOOL_OFFLOAD_THRESHOLDS,
    ContextOffloader,
)
from investment_agent.agent.context.manager import ContextManager
from investment_agent.agent.tools.access_policy import AccessPolicy


class ContextTrimTests(unittest.TestCase):
    def test_keeps_tool_use_and_result_together(self) -> None:
        mgr = ContextManager({"model_max_tokens": 200, "safety_margin": 0})
        messages = [
            {"role": "user", "content": "分析茅台"},
            {
                "role": "assistant",
                "content": [
                    {"type": "tool_use", "id": "t1", "name": "read_file", "input": {"path": "a.md"}},
                ],
            },
            {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": "t1", "content": "很长的年报内容" * 80},
                ],
            },
            {"role": "assistant", "content": "结论"},
        ]
        fitted, _, warning = mgr._fit_messages(messages, budget=40)
        self.assertEqual(warning, "messages_trimmed")
        roles = [m["role"] for m in fitted]
        self.assertEqual(fitted[0]["content"], "分析茅台")
        # 结构化回合要么整组保留，要么整组丢掉，不能只剩 tool_result
        has_use = any(
            isinstance(m.get("content"), list)
            and any(b.get("type") == "tool_use" for b in m["content"] if isinstance(b, dict))
            for m in fitted
        )
        has_result = any(
            isinstance(m.get("content"), list)
            and any(b.get("type") == "tool_result" for b in m["content"] if isinstance(b, dict))
            for m in fitted
        )
        self.assertEqual(has_use, has_result)
        self.assertIn("assistant", roles)


class OffloadThresholdTests(unittest.TestCase):
    def test_default_and_tool_thresholds(self) -> None:
        offloader = ContextOffloader(offload_dir="data/tmp/offload-test")
        self.assertEqual(offloader.limit_for("run_command"), 8000)
        self.assertEqual(offloader.limit_for("Skill"), 20_000)
        self.assertEqual(offloader.limit_for("run_python_script"), 12_000)
        self.assertFalse(offloader.should_offload("x" * 1000, "run_command"))
        self.assertTrue(offloader.should_offload("x" * 9000, "run_command"))
        self.assertGreaterEqual(DEFAULT_TOOL_OFFLOAD_THRESHOLDS["search_text"], 8000)


class AccessPolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.policy = AccessPolicy.for_agent("d:/project/investment_agent", ["demo"])

    def test_blocks_source_path_inside_python_code(self) -> None:
        err = self.policy.check("python -c \"print(open('investment_agent/main.py').read())\"")
        self.assertIsNotNone(err)
        self.assertIn("investment_agent", err)

    def test_blocks_db_file(self) -> None:
        err = self.policy.check("type data/agent.db")
        self.assertIsNotNone(err)

    def test_allows_data_read(self) -> None:
        self.assertIsNone(self.policy.check("cat data/reports/a.md"))

    def test_detects_redirect_write_to_skill_dir(self) -> None:
        err = self.policy.check("echo hi > extensions/skills/demo/SKILL.md")
        self.assertIsNotNone(err)


if __name__ == "__main__":
    unittest.main()
