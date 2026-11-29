#!/usr/bin/env python
"""从年报 Markdown + 章节索引中抽取「排雷分块」所需的最小阅读片段（按页抽取）。

用法（项目根 cwd）：
    python extensions/skills/annual-report-redflag-scanner/scripts/extract_block_excerpts.py \
        --report data/reports/md/000661/xxx.md \
        --index data/reports/md/000661/xxx.sections.json \
        --out-dir data/tmp/redflag/excerpts_000661_2025

产物（每个块一个文件，行首保留原报告行号，便于证据定位）：
    balance_sheet.md / income_statement.md / cashflow.md + manifest.json

为什么要按页抽：PDF 转出的 Markdown 里表格统一滞后于标题（同一页的表格排在文字之后，
甚至翻到下一页），按索引行号截取只能拿到标题、拿不到表格。按「标题所在页 + 下一页」
抽取，才能把标题和它的表格一起交给子 Agent，避免它们再逐科目跳读或全文搜索。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

# 每块关键词按优先级排列：命中的标题按此顺序纳入，超过行数上限即停止纳入
BLOCK_KEYWORDS: dict[str, list[str]] = {
    "balance_sheet": [
        "合并资产负债表",
        "母公司资产负债表",
        "主要会计数据和财务指标",
        "货币资金",
        "应收账款",
        "应收票据",
        "应收款项融资",
        "其他应收款",
        "预付款项",
        "存货",
        "合同资产",
        "长期股权投资",
        "投资性房地产",
        "固定资产",
        "在建工程",
        "无形资产",
        "商誉",
        "所有权或使用权受到限制的资产",
        "短期借款",
        "应付票据",
        "应付账款",
        "合同负债",
        "其他应付款",
        "一年内到期的非流动负债",
        "长期借款",
        "应付债券",
        "预计负债",
        "库存股",
        "未分配利润",
    ],
    "income_statement": [
        "合并利润表",
        "母公司利润表",
        "主要会计数据和财务指标",
        "分季度主要财务指标",
        "非经常性损益项目及金额",
        "营业收入和营业成本",
        "税金及附加",
        "管理费用",
        "销售费用",
        "研发费用",
        "财务费用",
        "其他收益",
        "投资收益",
        "公允价值变动收益",
        "信用减值损失",
        "资产减值损失",
        "营业外收入",
        "营业外支出",
        "所得税费用",
        "政府补助",
    ],
    "cashflow": [
        "合并现金流量表",
        "母公司现金流量表",
        "现金流量表补充资料",
        "营业收入和营业成本",
        "收到其他与经营活动有关的现金",
        "支付其他与经营活动有关的现金",
        "购建固定资产、无形资产和其他长期资产支付的现金",
        "取得借款收到的现金",
        "偿还债务支付的现金",
        "分配股利、利润或偿付利息支付的现金",
        "所有权或使用权受到限制的资产",
    ],
}

DEFAULT_CAP_LINES = 1500

# 各块「报表行」特征词：同一页命中 ≥3 个即视为该块的主表/关键附注页。
# 不依赖标题文本，避免不同公司/不同转换器把「合并现金流量表」写成别的标题。
BLOCK_MARKERS: dict[str, list[str]] = {
    "balance_sheet": [
        "货币资金",
        "应收账款",
        "存货",
        "固定资产",
        "在建工程",
        "商誉",
        "短期借款",
        "长期借款",
        "应付账款",
        "合同负债",
        "资产总计",
        "负债合计",
        "所有者权益合计",
    ],
    "income_statement": [
        "营业总收入",
        "营业收入",
        "营业成本",
        "销售费用",
        "管理费用",
        "研发费用",
        "财务费用",
        "其他收益",
        "投资收益",
        "营业利润",
        "利润总额",
        "净利润",
        "归属于母公司所有者的净利润",
    ],
    "cashflow": [
        "销售商品、提供劳务收到的现金",
        "经营活动产生的现金流量净额",
        "购建固定资产",
        "取得借款收到的现金",
        "偿还债务支付的现金",
        "分配股利、利润或偿付利息支付的现金",
        "投资活动产生的现金流量净额",
        "筹资活动产生的现金流量净额",
        "现金及现金等价物净增加额",
    ],
}

_PAGE_RE = re.compile(r"^##\s*Page\s+(\d+)\s*$", re.IGNORECASE)
_HEADING_RES = (
    re.compile(r"^\s*(\d{1,3})、\s*(\S.*)$"),
    re.compile(r"^\s*([一二三四五六七八九十]{1,3})、\s*(\S.*)$"),
    re.compile(r"^\s*[（(](\d{1,2})[)）]\s*(\S.*)$"),
)


def build_pages(lines: list[str]) -> list[dict]:
    """按 `## Page N` 标记切页；没有标记时退化为单页。"""
    pages: list[dict] = []
    starts = [(i, int(m.group(1))) for i, line in enumerate(lines) if (m := _PAGE_RE.match(line.strip()))]
    if not starts:
        return [{"page": 1, "start": 1, "end": len(lines)}]
    for idx, (line_idx, page_no) in enumerate(starts):
        start = line_idx + 1
        end = (starts[idx + 1][0] - 1) if idx + 1 < len(starts) else len(lines)
        if end >= start:
            pages.append({"page": page_no, "start": start, "end": end})
    if pages and pages[0]["start"] > 1:
        pages.insert(0, {"page": 0, "start": 1, "end": pages[0]["start"] - 1})
    return pages


def collect_headings(lines: list[str]) -> list[dict]:
    out: list[dict] = []
    for idx, raw in enumerate(lines):
        text = raw.strip()
        if not text or text.startswith("|") or len(text) > 60:
            continue
        for pattern in _HEADING_RES:
            m = pattern.match(text)
            if m:
                out.append({"line": idx + 1, "title": m.group(2).strip(), "raw": text})
                break
    return out


def page_of(pages: list[dict], lineno: int) -> int:
    for i, page in enumerate(pages):
        if page["start"] <= lineno <= page["end"]:
            return i
    return 0


def score_pages(
    lines: list[str], pages: list[dict], markers: list[str], noise: set[str], min_score: int = 3
) -> list[int]:
    """按「报表行特征词」给每页打分，返回得分达标的页索引（高分在前）。

    只认报表/附注页：要求该页既是表格页（避免把管理层讨论的叙述段落抽进来），
    又命中足够多的报表行特征词。
    """
    scored: list[tuple[int, int]] = []
    for idx, page in enumerate(pages):
        body = [
            lines[i - 1]
            for i in range(page["start"], page["end"] + 1)
            if 1 <= i <= len(lines) and not _is_noise(lines[i - 1], noise)
        ]
        table_rows = sum(1 for line in body if line.lstrip().startswith("|"))
        if table_rows < 8:
            continue
        text = "\n".join(body)
        present = sum(1 for marker in markers if marker in text)
        if present >= min_score:
            scored.append((present, idx))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [idx for _, idx in scored]


def pick_pages(
    lines: list[str],
    pages: list[dict],
    headings: list[dict],
    keywords: list[str],
    cap_lines: int,
    report_pages: list[int] | None = None,
    noise: set[str] | None = None,
    marker_pages: list[int] | None = None,
) -> list[int]:
    """按「主表页 → 报表特征页 → 关键词标题页」优先级挑选页码，返回页索引（升序）。"""
    noise = noise or set()

    def cost(page_idx: int) -> int:
        page = pages[page_idx]
        return sum(
            1
            for lineno in range(page["start"], page["end"] + 1)
            if 1 <= lineno <= len(lines) and not _is_noise(lines[lineno - 1], noise)
        )

    chosen: list[int] = []
    used: set[int] = set()
    total = 0

    def add(page_idx: int, with_next: bool = False) -> None:
        nonlocal total
        for offset in range(2 if with_next else 1):
            idx = page_idx + offset
            if idx >= len(pages) or idx in used:
                continue
            size = cost(idx)
            if total + size > cap_lines:
                return
            chosen.append(idx)
            used.add(idx)
            total += size

    # 1) 财务报告主表所在页：没有它们，任何块都无法开工
    for page_idx in report_pages or []:
        add(page_idx, with_next=True)

    # 2) 报表特征页（按命中数排序）：不同公司的表标题写法不一，靠行内容兜底
    for page_idx in marker_pages or []:
        add(page_idx, with_next=True)

    # 3) 关键词标题页
    for kw in keywords:
        hits = [h for h in headings if kw in h["title"]]
        if not hits:
            continue
        # 关键词越靠后越可能是正文标题；目录页的标题行更靠前，故取最靠后的命中
        add(page_of(pages, hits[-1]["line"]), with_next=True)
    return sorted(chosen)


def render_block(
    lines: list[str], pages: list[dict], chosen: list[int], block: str, report_name: str
) -> tuple[str, list[dict]]:
    out: list[str] = [
        f"# 排雷片段｜{block}｜{report_name}",
        "",
        "> 由脚本按「标题所在页 + 下一页」抽取，行号即原报告行号，可直接作为证据位置引用。",
        "> PDF 转换会把表格排在同页文字之后，所以表格常出现在标题的下一页，属正常现象。",
        "> 空行、页眉、页码已剔除，行号会跳号但内容连续；本块所需主表与附注已尽量覆盖。",
        "> 确实缺失时才按行号回查 report_path，不要整章通读。",
        "",
    ]
    noise = _noise_lines(lines)
    covered: list[dict] = []
    for page_idx in chosen:
        page = pages[page_idx]
        out.append(f"## 原报告第 {page['page']} 页 (L{page['start']}-{page['end']})")
        for lineno in range(page["start"], page["end"] + 1):
            if not (1 <= lineno <= len(lines)):
                continue
            raw = lines[lineno - 1].rstrip()
            if _is_noise(raw, noise):
                continue
            out.append(f"{lineno}|{raw}")
        out.append("")
        covered.append({"page": page["page"], "line_start": page["start"], "line_end": page["end"]})
    return "\n".join(out) + "\n", covered


_NUMERIC_RE = re.compile(r"^\d{1,4}$")


def _noise_lines(lines: list[str]) -> set[str]:
    """识别页面噪声：出现频率最高的那行（通常是页眉/公司名）。"""
    counts: dict[str, int] = {}
    for raw in lines:
        text = raw.strip()
        if 6 <= len(text) <= 60:
            counts[text] = counts.get(text, 0) + 1
    if not counts:
        return set()
    top = max(counts.items(), key=lambda kv: kv[1])
    return {top[0]} if top[1] >= 10 else set()


def _is_noise(raw: str, noise: set[str]) -> bool:
    text = raw.strip()
    if not text:
        return True
    if text in noise:
        return True
    if _NUMERIC_RE.match(text):
        return True
    return False



def find_report_pages(pages: list[dict], headings: list[dict], statement: str) -> list[int]:
    """财务报告主表（合并/母公司资产负债表等）所在页。"""
    hits = [h for h in headings if h["title"] == statement or h["title"].endswith(statement)]
    if not hits:
        return []
    return [page_of(pages, hits[-1]["line"])]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", required=True, help="年报 Markdown 路径")
    parser.add_argument("--index", required=True, help="章节索引 .sections.json 路径")
    parser.add_argument("--out-dir", required=True, help="片段输出目录（data/ 下）")
    parser.add_argument("--cap-lines", type=int, default=DEFAULT_CAP_LINES, help="每块正文行数上限")
    parser.add_argument("--blocks", default=",".join(BLOCK_KEYWORDS), help="要抽取的块，逗号分隔")
    args = parser.parse_args()

    report_path = Path(args.report)
    index_path = Path(args.index)
    out_dir = Path(args.out_dir)
    for path, label in ((report_path, "report"), (index_path, "index")):
        if not path.is_file():
            print(f"ERROR: {label} 不存在: {path}", file=sys.stderr)
            return 2
    out_dir.mkdir(parents=True, exist_ok=True)

    lines = report_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    pages = build_pages(lines)
    headings = collect_headings(lines)
    noise = _noise_lines(lines)

    # 主表页：三块都先塞进对应主表，缺表就没法判断
    statement_pages: dict[str, list[int]] = {
        "balance_sheet": find_report_pages(pages, headings, "合并资产负债表")
        + find_report_pages(pages, headings, "母公司资产负债表"),
        "income_statement": find_report_pages(pages, headings, "合并利润表")
        + find_report_pages(pages, headings, "母公司利润表"),
        "cashflow": find_report_pages(pages, headings, "合并现金流量表")
        + find_report_pages(pages, headings, "母公司现金流量表"),
    }

    manifest: dict[str, dict] = {}
    for block in [b.strip() for b in args.blocks.split(",") if b.strip()]:
        keywords = BLOCK_KEYWORDS.get(block)
        if not keywords:
            print(f"WARN: 未知块 {block}，跳过", file=sys.stderr)
            continue
        # 标题能定位到主表时，不额外做内容兜底：多抽只会把 MD&A 的重复数据带进来
        marker_pages = (
            []
            if statement_pages.get(block)
            else score_pages(lines, pages, BLOCK_MARKERS.get(block, []), noise)
        )
        chosen = pick_pages(
            lines,
            pages,
            headings,
            keywords,
            args.cap_lines,
            statement_pages.get(block),
            noise=noise,
            marker_pages=marker_pages,
        )
        text, covered = render_block(lines, pages, chosen, block, report_path.name)
        out_file = out_dir / f"{block}.md"
        out_file.write_text(text, encoding="utf-8")
        manifest[block] = {
            "file": str(out_file).replace("\\", "/"),
            "lines": text.count("\n"),
            "pages": covered,
        }

    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print("片段已生成：")
    for block, info in manifest.items():
        page_list = ", ".join(str(p["page"]) for p in info["pages"])
        print(f"- {block}: {info['file']} ({info['lines']} 行) 页: {page_list}")
    print(f"- manifest: {str(out_dir / 'manifest.json').replace(chr(92), '/')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
