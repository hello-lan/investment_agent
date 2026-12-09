from __future__ import annotations

import unittest
from types import SimpleNamespace

from investment_agent.agent.core.execution.token_meter import TokenMeter
from investment_agent.agent.core.loop.safety_checker import SafetyChecker


class TokenBudgetSnapshotTests(unittest.TestCase):
    def test_snapshot_separates_own_budget_and_billed_usage(self) -> None:
        meter = TokenMeter(
            input=100,
            output=10,
            billed_input=50,
            billed_output=5,
        )

        snapshot = meter.budget_snapshot(200)

        self.assertEqual(snapshot["own_used"], 110)
        self.assertEqual(snapshot["billed_used"], 55)
        self.assertEqual(snapshot["total_used"], 165)
        self.assertEqual(snapshot["remaining"], 90)
        self.assertEqual(snapshot["aggregate_remaining"], 35)

    def test_hard_limit_uses_own_usage_and_reports_breakdown(self) -> None:
        engine = SimpleNamespace(
            interrupted=False,
            token_budget=100,
            max_steps=10,
            tokens=TokenMeter(
                input=95,
                output=5,
                billed_input=500,
                billed_output=50,
            ),
        )

        result = SafetyChecker().check(engine, step=3, messages=[])

        self.assertIsNotNone(result.stop_event)
        self.assertEqual(result.stop_event["type"], "error")
        status = result.stop_event["budget_status"]
        self.assertEqual(status["own_used"], 100)
        self.assertEqual(status["billed_used"], 550)
        self.assertEqual(status["total_used"], 650)
        self.assertEqual(status["remaining"], 0)


if __name__ == "__main__":
    unittest.main()
