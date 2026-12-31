from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (
    ROOT
    / "extensions"
    / "skills"
    / "annual-report-redflag-scanner"
    / "scripts"
    / "validate_handoffs.py"
)
SPEC = importlib.util.spec_from_file_location("validate_handoffs", SCRIPT)
assert SPEC and SPEC.loader
validate_handoffs = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(validate_handoffs)


def _block_payload(block: str) -> dict:
    return {
        "schema_version": 1,
        "block": block,
        "status": "ok",
        "artifact": f"data/reports/result/demo/{block}.md",
        "coverage": {
            "checked": 2,
            "triggered": 1,
            "untriggered": 1,
            "pending": 0,
            "dimensions": ["test"],
        },
        "risks": [
            {
                "id": "R1",
                "category": "test",
                "status": "hit",
                "rule": "test-rule",
                "severity": "medium",
                "fact": "fact",
                "evidence": [
                    {
                        "path": "data/reports/demo.md",
                        "section": "section",
                        "line": "1-2",
                    }
                ],
                "meaning": "meaning",
                "priority": "P1",
                "cross_block": False,
            }
        ],
        "exceptions": [],
        "external": [],
        "handoff": [],
        "missing": [],
    }


class HandoffValidationTests(unittest.TestCase):
    def _write_valid_set(self, directory: Path) -> None:
        for block in validate_handoffs.EXPECTED_BLOCKS:
            payload = _block_payload(block)
            if block == "cross_statement":
                payload.update({
                    "loops": [
                        {
                            "name": f"loop-{i}",
                            "status": "closed",
                            "reason": "reason",
                        }
                        for i in range(4)
                    ],
                    "premises": {
                        "profit_truth": "yes",
                        "profit_sustainability": "yes",
                        "capital_intensity": "no",
                    },
                    "dupont": "profit-driven",
                    "rating": {
                        "level": "low",
                        "reason": "reason",
                        "thesis": "thesis",
                    },
                })
            (directory / f"{block}.handoff.json").write_text(
                json.dumps(payload, ensure_ascii=False),
                encoding="utf-8",
            )

    def test_complete_six_handoffs_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            self._write_valid_set(directory)

            result = validate_handoffs.validate_handoffs(directory)

            self.assertEqual(result["status"], "ok")
            self.assertEqual(result["errors"], [])
            self.assertEqual(len(result["loaded_blocks"]), 6)

    def test_missing_block_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            self._write_valid_set(directory)
            (directory / "cashflow.handoff.json").unlink()

            result = validate_handoffs.validate_handoffs(directory)

            self.assertEqual(result["status"], "incomplete")
            self.assertTrue(
                any("cashflow.handoff.json" in item for item in result["errors"])
            )

    def test_partial_analysis_only_requires_running_blocks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            self._write_valid_set(directory)
            for block in validate_handoffs.EXPECTED_BLOCKS:
                if block in {"income_statement", "cross_statement"}:
                    continue
                (directory / f"{block}.handoff.json").unlink()

            result = validate_handoffs.validate_handoffs(
                directory,
                ["income_statement", "cross_statement"],
            )

            self.assertEqual(result["status"], "ok")
            self.assertEqual(
                result["expected_blocks"],
                ["income_statement", "cross_statement"],
            )


if __name__ == "__main__":
    unittest.main()
