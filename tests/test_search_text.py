from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from investment_agent.agent.tools.file_scope_policy import FileScopePolicy
from investment_agent.agent.tools.search_text import SearchTextTool


class MultiQuerySearchTests(unittest.IsolatedAsyncioTestCase):
    def _tool(self, root: Path) -> SearchTextTool:
        (root / "data").mkdir(parents=True, exist_ok=True)
        scope = FileScopePolicy.for_main_agent(project_root=root)
        return SearchTextTool(scope)

    async def test_multiple_queries_scan_file_once_and_merge_line_hits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "data" / "sample.md"
            target.parent.mkdir(parents=True)
            target.write_text(
                "第一行\n"
                "控股股东质押和担保同时出现\n"
                "重大诉讼\n"
                "第四行\n",
                encoding="utf-8",
            )
            tool = self._tool(root)

            output = await tool.run(
                queries=["质押", "担保", "诉讼"],
                path="data/sample.md",
            )

            self.assertIn("searched_files=1", output)
            self.assertIn("returned_matches=2", output)
            self.assertIn("matched=质押, 担保", output)
            self.assertIn("matched=诉讼", output)
            self.assertIn("range_valid=true", output)

    async def test_invalid_range_fails_before_scanning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "data" / "sample.md"
            target.parent.mkdir(parents=True)
            target.write_text("质押\n", encoding="utf-8")
            tool = self._tool(root)

            output = await tool.run(
                query="质押",
                path="data/sample.md",
                start_line=20,
                end_line=10,
            )

            self.assertIn("range_valid=false", output)
            self.assertIn("searched_files=0", output)
            self.assertIn("truncated_by=invalid_range", output)
            self.assertIn("行范围无效", output)


if __name__ == "__main__":
    unittest.main()
