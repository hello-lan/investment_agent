#!/usr/bin/env python
"""一次扫描 Markdown，返回多个关键词的结构化命中结果。

用于年报综合排雷中的硬伤关键词组，避免模型为每个词各调用一次
``search_text``，从而反复提交同一份不断增长的上下文。
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path


def _parse_terms(raw_items: list[str] | None) -> list[str]:
    terms: list[str] = []
    for raw in raw_items or []:
        text = str(raw or "").strip()
        if not text:
            continue
        if text.startswith("[") and text.endswith("]"):
            try:
                value = json.loads(text)
            except json.JSONDecodeError:
                value = None
            if isinstance(value, list):
                terms.extend(str(item) for item in value)
                continue
        terms.extend(text.split(","))

    result: list[str] = []
    seen: set[str] = set()
    for item in terms:
        term = str(item).strip()
        key = term.casefold()
        if term and key not in seen:
            seen.add(key)
            result.append(term)
    return result


def scan(
    *,
    path: Path,
    terms: list[str],
    start_line: int = 1,
    end_line: int | None = None,
    context_lines: int = 1,
    max_hits: int = 200,
) -> dict:
    if not terms:
        return {
            "status": "invalid_terms",
            "message": "至少提供一个关键词",
            "hits": [],
        }
    if start_line < 1:
        return {
            "status": "invalid_range",
            "message": "start_line 必须 >= 1",
            "range_valid": False,
            "hits": [],
        }
    if end_line is not None and end_line < start_line:
        return {
            "status": "invalid_range",
            "message": (
                f"end_line={end_line} 小于 start_line={start_line}"
            ),
            "range_valid": False,
            "hits": [],
        }
    if not path.is_file():
        return {
            "status": "not_found",
            "message": f"文件不存在: {path.as_posix()}",
            "hits": [],
        }

    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    stop_line = end_line or len(lines)
    combined = re.compile(
        "|".join(
            re.escape(term)
            for term in sorted(terms, key=len, reverse=True)
        ),
        re.IGNORECASE,
    )
    context_lines = max(0, min(context_lines, 5))
    max_hits = max(1, min(max_hits, 500))

    hits: list[dict] = []
    term_counts = {term: 0 for term in terms}
    has_more = False
    total_hits = 0
    for idx, line in enumerate(lines, start=1):
        if idx < start_line or idx > stop_line:
            continue
        if not combined.search(line):
            continue
        folded = line.casefold()
        matched = [
            term for term in terms
            if term.casefold() in folded
        ]
        if not matched:
            continue
        for term in matched:
            term_counts[term] += 1
        total_hits += 1
        if len(hits) >= max_hits:
            has_more = True
            continue
        context_start = max(start_line, idx - context_lines)
        context_end = min(stop_line, idx + context_lines)
        hits.append({
            "line": idx,
            "matched_terms": matched,
            "text": line,
            "context": [
                {"line": line_no, "text": lines[line_no - 1]}
                for line_no in range(context_start, context_end + 1)
            ],
        })

    return {
        "status": "ok",
        "path": path.as_posix(),
        "terms": terms,
        "range": {
            "start_line": start_line,
            "end_line": end_line or min(stop_line, len(lines)),
            "valid": True,
        },
        "scan_count": 1,
        "total_hits": total_hits,
        "returned_hits": len(hits),
        "term_counts": term_counts,
        "complete": not has_more,
        "truncated_by": "max_hits" if has_more else "none",
        "hits": hits,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--path", required=True)
    parser.add_argument(
        "--terms",
        action="append",
        default=[],
        help="关键词；可重复传入，也可用逗号分隔或传 JSON 数组",
    )
    parser.add_argument("--start-line", type=int, default=1)
    parser.add_argument("--end-line", type=int)
    parser.add_argument("--context-lines", type=int, default=1)
    parser.add_argument("--max-hits", type=int, default=200)
    args = parser.parse_args()

    result = scan(
        path=Path(args.path),
        terms=_parse_terms(args.terms),
        start_line=args.start_line,
        end_line=args.end_line,
        context_lines=args.context_lines,
        max_hits=args.max_hits,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    # 范围/输入校验结果是正常的结构化输出；只有未处理异常才返回非零。
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
