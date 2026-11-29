"""Subagent 用的安全文本搜索工具。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Iterator

from .base import BaseTool
from .file_scope_policy import FileScopePolicy
from .result_formatter import format_tool_result

# 授权目录内可能混有 PDF / Excel / 数据库等二进制文件，按后缀跳过，避免读出乱码命中
_BINARY_SUFFIXES = {
    ".pdf", ".xls", ".xlsx", ".doc", ".docx",
    ".png", ".jpg", ".jpeg", ".gif", ".bmp",
    ".zip", ".7z", ".rar", ".gz",
    ".db", ".sqlite", ".pyc", ".so", ".dll", ".exe",
}

# 定位工具：命中行前后各一行足够判断，正文交给 read_file 按行区间读
_CONTEXT_LINES = 1


class SearchTextTool(BaseTool):
    name = "search_text"
    description = (
        "在授权范围内按字面关键词搜索文本，可限定行号区间，"
        "返回命中行及前后各一行。命中过多时用 path 或行区间收窄后重搜。"
    )
    risk_level = 0
    trim_max_chars = 12000

    def __init__(self, scope: FileScopePolicy):
        self.scope = scope

    @property
    def schema(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "要搜索的字面关键词，不做正则解释",
                    },
                    "path": {
                        "type": "string",
                        "description": "授权范围内的目录或文件；留空则搜索全部授权 targets",
                    },
                    "start_line": {
                        "type": "integer",
                        "description": "从该行号开始搜（从 1 开始，含），默认 1",
                    },
                    "end_line": {
                        "type": "integer",
                        "description": "搜到该行号为止（含）；留空表示不限",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "最多返回多少个命中，默认 50",
                    },
                },
                "required": ["query"],
            },
        }

    def _iter_hits(
        self,
        files: list[Path],
        compiled: re.Pattern,
        line_from: int,
        line_to: int | None,
        counter: dict,
    ) -> Iterator[tuple[Path, list[str], int]]:
        """按文件顺序惰性产出 (文件, 全部行, 命中行下标)。"""
        for file_path in files:
            if file_path.suffix.lower() in _BINARY_SUFFIXES:
                counter["skipped"] += 1
                continue
            try:
                text = file_path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                text = file_path.read_text(encoding="utf-8", errors="replace")
            counter["scanned"] += 1
            lines = text.splitlines()
            for idx, line in enumerate(lines):
                line_no = idx + 1
                if line_no < line_from:
                    continue
                if line_to is not None and line_no > line_to:
                    break
                if compiled.search(line):
                    yield file_path, lines, idx

    async def run(
        self,
        query: str,
        path: str | None = None,
        start_line: int | None = None,
        end_line: int | None = None,
        max_results: int = 50,
    ) -> str:
        if not query or not query.strip():
            return format_tool_result(
                self.name, "(query 不能为空)", query=query, complete=False,
            )

        compiled = re.compile(re.escape(query), re.IGNORECASE)
        max_results = max(1, min(max_results or 50, 200))

        line_from = max(1, start_line or 1)
        line_to = end_line if end_line and end_line > 0 else None
        invalid_range = line_to is not None and line_to < line_from

        files = self.scope.iter_search_files(path)

        results: list[str] = []
        has_more = False
        counter = {"scanned": 0, "skipped": 0}

        if not invalid_range:
            for file_path, lines, idx in self._iter_hits(
                files, compiled, line_from, line_to, counter,
            ):
                if len(results) >= max_results:
                    # 已收满且还能取到下一个命中，才说明确实有更多结果
                    has_more = True
                    break
                start = max(idx - _CONTEXT_LINES, line_from - 1)
                stop = min(len(lines), idx + _CONTEXT_LINES + 1)
                if line_to is not None:
                    stop = min(stop, line_to)
                chunk = []
                for i in range(start, stop):
                    prefix = ">" if i == idx else " "
                    chunk.append(f"{prefix}{i + 1}\t{lines[i]}")
                results.append(
                    f"## {self.scope._to_rel(file_path)}\n" + "\n".join(chunk)
                )

        if results:
            body = "\n\n".join(results)
            if has_more:
                # 跨文件的命中游标无法用行号表达，只提示收窄，不给会漏读的续搜位置
                body += (
                    f"\n\n(命中已达上限 {max_results} 条，仅显示前 {len(results)} 条；"
                    "请用 path 指定文件，或加 start_line/end_line 收窄区间后重搜)"
                )
        elif invalid_range:
            body = f"(行范围无效：end_line={line_to} 小于 start_line={line_from})"
        elif line_from > 1:
            body = "(该行号区间内未找到匹配文本)"
        else:
            body = "(未找到匹配文本)"

        return format_tool_result(
            self.name,
            body,
            query=query,
            path=path or "(all_targets)",
            start_line=line_from,
            end_line=line_to,
            returned_matches=len(results),
            searched_files=counter["scanned"],
            skipped_binary=counter["skipped"],
            complete=not has_more,
            has_more=has_more,
            truncated_by="max_results" if has_more else "none",
        )
