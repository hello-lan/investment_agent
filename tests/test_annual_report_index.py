from __future__ import annotations

import json
import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "extensions" / "skills" / "annual-report-prepare" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from anchor_evidence import (  # noqa: E402
    AnchorCandidate,
    AnchorResolution,
    EvidenceNode,
    _extract_pdf_financial_signatures,
    build_page_index,
    build_review_packet,
    resolve_anchor,
)
from build_outline_index import (  # noqa: E402
    _select_resolution,
    build_expected_top_specs,
    build_index,
    main,
)
from index_common import locate_note_children, parse_note_item_heading  # noqa: E402
from validate_sections_index import validate, validate_audit  # noqa: E402


class AnchorResolutionTests(unittest.TestCase):
    def test_section_prefix_does_not_accept_subheading(self) -> None:
        lines = [
            "## Page 1",
            "",
            "第四节 公司治理",
            "",
            "一、公司治理的基本状况",
            "",
        ]
        _ranges, page_by_line = build_page_index(lines)
        evidence = [
            EvidenceNode(
                title="第四节 公司治理",
                page=0,
                y=100,
                depth=0,
                path=("第四节 公司治理",),
                source="bookmark",
            )
        ]
        result = resolve_anchor(
            lines,
            chapter_id="chapter_04",
            expected_title="第四节 公司治理",
            aliases=["第四节 公司治理", "第四节公司治理", "公司治理"],
            evidence=evidence,
            page_by_line=page_by_line,
            toc_start=0,
            toc_end=0,
        )
        self.assertFalse(result.ambiguous)
        self.assertIsNotNone(result.selected)
        self.assertEqual(result.selected.title, "第四节 公司治理")
        self.assertEqual(result.selected.line, 3)

    def test_cross_reference_sentence_is_not_an_anchor(self) -> None:
        lines = [
            "## Page 1",
            "",
            "合并利润表",
            "",
            "现金流量已经包括在合并利润表和合并现金流量表中。",
            "",
        ]
        _ranges, page_by_line = build_page_index(lines)
        result = resolve_anchor(
            lines,
            chapter_id="financial_report_consolidated_income_statement",
            expected_title="合并利润表",
            aliases=["合并利润表"],
            evidence=[],
            page_by_line=page_by_line,
            toc_start=0,
            toc_end=0,
        )
        self.assertIsNotNone(result.selected)
        self.assertEqual(result.selected.line, 3)

    def test_pdf_body_recovers_heading_missing_from_markdown(self) -> None:
        lines = [
            "## Page 1",
            "",
            "公司2024年年度报告全文",
            "",
            "单位：元",
            "",
            "| 项目 | 本期 |",
            "| --- | --- |",
        ]
        _ranges, page_by_line = build_page_index(lines)
        evidence = [
            EvidenceNode(
                title="3、合并利润表",
                page=0,
                y=None,
                depth=2,
                path=("3、合并利润表",),
                source="pdf_body",
            )
        ]
        result = resolve_anchor(
            lines,
            chapter_id="financial_report_consolidated_income_statement",
            expected_title="合并利润表",
            aliases=["合并利润表"],
            evidence=evidence,
            page_by_line=page_by_line,
            toc_start=0,
            toc_end=0,
        )
        self.assertIsNotNone(result.selected)
        self.assertEqual(result.selected.line, 7)
        self.assertIn("pdf_body", result.selected.sources)
        self.assertIn("markdown_heading_missing", result.selected.warnings)

    def test_combined_company_statement_titles_resolve(self) -> None:
        lines = [
            "## Page 1",
            "",
            "合并及公司资产负债表",
            "",
            "## Page 2",
            "",
            "2025 年度合并及公司利润表",
            "",
            "## Page 3",
            "",
            "2025 年度合并及公司现金流量表",
            "",
        ]
        _ranges, page_by_line = build_page_index(lines)
        cases = [
            (
                "financial_report_consolidated_balance_sheet",
                "合并资产负债表",
                ["合并资产负债表", "合并及公司资产负债表"],
                3,
            ),
            (
                "financial_report_consolidated_income_statement",
                "合并利润表",
                ["合并利润表", "合并及公司利润表"],
                7,
            ),
            (
                "financial_report_consolidated_cash_flow_statement",
                "合并现金流量表",
                ["合并现金流量表", "合并及公司现金流量表"],
                11,
            ),
        ]
        for chapter_id, expected, aliases, line_no in cases:
            with self.subTest(chapter_id=chapter_id):
                result = resolve_anchor(
                    lines,
                    chapter_id=chapter_id,
                    expected_title=expected,
                    aliases=aliases,
                    evidence=[],
                    page_by_line=page_by_line,
                    toc_start=0,
                    toc_end=0,
                )
                self.assertIsNotNone(result.selected)
                self.assertEqual(result.selected.line, line_no)

    def test_parenthesized_note_items_are_parsed_and_deduplicated(self) -> None:
        self.assertEqual(
            parse_note_item_heading("(1) 货币资金"),
            ("1", "货币资金", "(1) 货币资金"),
        )
        self.assertEqual(
            parse_note_item_heading("（一）货币资金"),
            ("1", "货币资金", "（一）货币资金"),
        )
        lines = [
            "四 合并财务报表项目附注",
            "(1) 货币资金",
            "库存现金 1",
            "(1) 货币资金(续)",
            "银行存款 2",
            "(2) 交易性金融资产",
            "结构性存款 3",
            "母公司财务报表主要项目注释",
        ]
        children, parent_end = locate_note_children(lines, 1, len(lines))
        self.assertEqual(parent_end, 7)
        self.assertEqual(
            [(child.title, child.line_start) for child in children],
            [
                ("(1) 货币资金", 2),
                ("(2) 交易性金融资产", 6),
            ],
        )

    def test_pdf_content_signatures_recover_missing_headings(self) -> None:
        pages = [
            "封面",
            "审计报告 审计意见 关键审计事项 注册会计师",
            "合并及公司资产负债表 资产总计 负债和股东权益总计",
            "合并及公司利润表 营业总收入 营业利润 利润总额 净利润",
            "合并及公司现金流量表 经营活动 投资活动 筹资活动 现金及现金等价物净增加额",
            "主要会计政策和会计估计 会计政策 会计估计",
            "合并财务报表项目附注 (1) 货币资金 (2) 交易性金融资产",
        ]

        class FakePage:
            def __init__(self, text: str) -> None:
                self.text = text

            def get_text(self, _mode: str) -> str:
                return self.text

        class FakeDoc:
            page_count = len(pages)

            def load_page(self, index: int) -> FakePage:
                return FakePage(pages[index])

        nodes = _extract_pdf_financial_signatures(
            FakeDoc(),
            start_order=0,
            heading_nodes=[],
            start_page=1,
        )
        by_id = {
            node.title: node.page
            for node in nodes
        }
        self.assertEqual(by_id["合并资产负债表"], 2)
        self.assertEqual(by_id["合并利润表"], 3)
        self.assertEqual(by_id["合并现金流量表"], 4)
        self.assertEqual(by_id["合并财务报表主要项目注释"], 6)

    def test_review_packet_contains_five_lines_each_side(self) -> None:
        lines = [f"line {index}" for index in range(1, 21)]
        lines[9] = "审计报告"
        lines[12] = "审计报告"
        result = AnchorResolution(
            chapter_id="financial_report_audit_report",
            expected_title="审计报告",
            aliases=["审计报告"],
            candidates=[
                AnchorCandidate(10, "审计报告", "审计报告", 1.0, 90.0, None, ["body"]),
                AnchorCandidate(13, "审计报告正文", "审计报告", 0.96, 85.0, None, ["body"]),
            ],
            ambiguous=True,
        )
        self.assertTrue(result.ambiguous)
        packet = build_review_packet(
            [result],
            lines,
            fingerprint="test",
            warnings=[],
        )
        context = packet["pending"][0]["candidates"][0]["context"]
        self.assertEqual(context[0]["line"], 5)
        self.assertEqual(context[-1]["line"], 15)
        self.assertEqual(len(context), 11)

    def test_model_choice_selects_exact_candidate(self) -> None:
        lines = ["", "审计报告", "", "审计报告正文"]
        selected_candidate = AnchorCandidate(
            2, "审计报告", "审计报告", 1.0, 90.0, None, ["body"]
        )
        resolution = AnchorResolution(
            chapter_id="financial_report_audit_report",
            expected_title="审计报告",
            aliases=["审计报告"],
            candidates=[
                selected_candidate,
                AnchorCandidate(
                    4, "审计报告正文", "审计报告", 0.96, 85.0, None, ["body"]
                ),
            ],
            ambiguous=True,
        )
        selected, mode, _warnings, needs_review = _select_resolution(
            resolution,
            lines=lines,
            page_by_line=[None] * len(lines),
            choice="cand_L2",
            manual_line=None,
        )
        self.assertIs(selected, selected_candidate)
        self.assertEqual(mode, "model_choice")
        self.assertFalse(needs_review)

    def test_financial_root_does_not_become_normal_top_level(self) -> None:
        lines = ["## Page 1", "", "第十节", "财务报告"]
        _ranges, page_by_line = build_page_index(lines)
        specs, _roots, _warnings = build_expected_top_specs(
            lines=lines,
            evidence=[],
            page_by_line=page_by_line,
            toc_entries=[
                {
                    "title": "第十节 财务报告",
                    "order": 10,
                }
            ],
            toc_start=0,
            toc_end=0,
        )
        self.assertFalse(any("财务报告" in spec.title for spec in specs))


class ValidatorTests(unittest.TestCase):
    def test_financial_title_semantics(self) -> None:
        data = {
            "chapters": [
                {
                    "chapter_id": "financial_report_consolidated_income_statement",
                    "title": "财务报告-合并现金流量表",
                    "line_start": 10,
                    "line_end": 20,
                }
            ]
        }
        errors, _warnings = validate(data)
        self.assertTrue(
            any("title does not match expected financial section" in item for item in errors)
        )

    def test_pending_audit_is_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            index_path = Path(tmp) / "report.sections.json"
            index_path.write_text('{"chapters": []}', encoding="utf-8")
            (Path(tmp) / "report.sections.audit.json").write_text(
                json.dumps({"status": "needs_model_decision"}),
                encoding="utf-8",
            )
            errors = validate_audit(index_path)
            self.assertEqual(len(errors), 1)
            self.assertIn("needs_model_decision", errors[0])


class IntegrationTests(unittest.TestCase):
    def test_review_fingerprint_mismatch_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "report.pdf"
            markdown = Path(tmp) / "report.md"
            pdf.write_bytes(b"pdf")
            markdown.write_text("markdown", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "输入文件.*发生了变化"):
                build_index(
                    pdf,
                    markdown,
                    expect_fingerprint="stale-fingerprint",
                )

    def test_exit_two_writes_audit_but_not_final_index(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            pdf = tmp_path / "report.pdf"
            markdown = tmp_path / "report.md"
            output = tmp_path / "report.sections.json"
            pdf.write_bytes(b"%PDF-placeholder")
            markdown.write_text("# report", encoding="utf-8")
            result = {
                "status": "needs_model_decision",
                "audit": {"schema_version": 1, "status": "needs_model_decision"},
                "review_packet": {"status": "needs_model_decision", "pending": []},
            }
            argv = [
                "build_outline_index.py",
                "--pdf",
                str(pdf),
                "--md",
                str(markdown),
                "--output",
                str(output),
            ]
            with patch.object(sys, "argv", argv), patch(
                "build_outline_index.build_index",
                return_value=result,
            ), redirect_stdout(io.StringIO()):
                code = main()
            self.assertEqual(code, 2)
            self.assertFalse(output.exists())
            self.assertTrue((tmp_path / "report.sections.audit.json").is_file())

    def test_no_bookmark_report_builds_expected_financial_anchors(self) -> None:
        pdf = ROOT / "data/reports/pdf/002415/002415_2025年年度报告_2025.pdf"
        markdown = ROOT / "data/reports/md/002415/002415_2025年年度报告_2025.md"
        if not pdf.is_file() or not markdown.is_file():
            self.skipTest("sample annual report is not available")

        result = build_index(pdf, markdown)
        self.assertEqual(result["status"], "ready")
        by_id = {
            chapter["chapter_id"]: chapter
            for chapter in result["output"]["chapters"]
        }
        self.assertEqual(
            by_id["financial_report_consolidated_income_statement"]["line_start"],
            6854,
        )
        self.assertEqual(
            by_id["financial_report_consolidated_cash_flow_statement"]["line_start"],
            6949,
        )
        self.assertEqual(result["audit"]["status"], "ready")

    def test_midea_combined_statements_and_notes_are_indexed(self) -> None:
        expected = {
            2023: (7781, 7963, 8125, 8435, 11089),
            2024: (7420, 7602, 7766, 8078, 10766),
            2025: (6997, 7183, 7347, 7669, 10467),
        }
        for year, anchors in expected.items():
            pdf = (
                ROOT
                / "data/reports/pdf/000333"
                / f"000333_{year}年年度报告_{year}.pdf"
            )
            markdown = (
                ROOT
                / "data/reports/md/000333"
                / f"000333_{year}年年度报告_{year}.md"
            )
            if not pdf.is_file() or not markdown.is_file():
                self.skipTest(f"000333 {year} annual report is not available")

            with self.subTest(year=year):
                result = build_index(pdf, markdown)
                self.assertEqual(result["status"], "ready")
                by_id = {
                    chapter["chapter_id"]: chapter
                    for chapter in result["output"]["chapters"]
                }
                self.assertEqual(
                    by_id["financial_report_consolidated_balance_sheet"]["line_start"],
                    anchors[0],
                )
                self.assertEqual(
                    by_id["financial_report_consolidated_income_statement"]["line_start"],
                    anchors[1],
                )
                self.assertEqual(
                    by_id["financial_report_consolidated_cash_flow_statement"]["line_start"],
                    anchors[2],
                )
                self.assertEqual(
                    by_id["financial_report_accounting_policy"]["line_start"],
                    anchors[3],
                )
                notes = by_id["financial_report_notes"]
                self.assertEqual(notes["line_start"], anchors[4])
                self.assertEqual(notes["children"][0]["title"], "(1) 货币资金")


if __name__ == "__main__":
    unittest.main()
