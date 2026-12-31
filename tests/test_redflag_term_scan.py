from __future__ import annotations

import importlib.util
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
    / "scan_terms.py"
)
SPEC = importlib.util.spec_from_file_location("scan_terms", SCRIPT)
assert SPEC and SPEC.loader
scan_terms = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(scan_terms)


class RedflagTermScanTests(unittest.TestCase):
    def test_scan_returns_all_terms_with_one_file_read(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "report.md"
            target.write_text(
                "控股股东质押\n"
                "对外担保\n"
                "关联交易\n",
                encoding="utf-8",
            )

            result = scan_terms.scan(
                path=target,
                terms=["质押", "担保", "关联交易"],
            )

            self.assertEqual(result["status"], "ok")
            self.assertEqual(result["scan_count"], 1)
            self.assertEqual(result["total_hits"], 3)
            self.assertEqual(result["term_counts"]["质押"], 1)
            self.assertTrue(result["complete"])

    def test_invalid_range_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "report.md"
            target.write_text("质押\n", encoding="utf-8")

            result = scan_terms.scan(
                path=target,
                terms=["质押"],
                start_line=20,
                end_line=10,
            )

            self.assertEqual(result["status"], "invalid_range")
            self.assertFalse(result["range_valid"])
            self.assertEqual(result["hits"], [])

    def test_truncation_keeps_full_counts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "report.md"
            target.write_text("质押\n质押\n担保\n", encoding="utf-8")

            result = scan_terms.scan(
                path=target,
                terms=["质押", "担保"],
                max_hits=1,
            )

            self.assertFalse(result["complete"])
            self.assertEqual(result["total_hits"], 3)
            self.assertEqual(result["returned_hits"], 1)
            self.assertEqual(result["term_counts"]["质押"], 2)
            self.assertEqual(result["term_counts"]["担保"], 1)


if __name__ == "__main__":
    unittest.main()
