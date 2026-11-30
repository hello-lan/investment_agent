#!/usr/bin/env python
"""从年报 Markdown 抽取「排雷分块」的最小阅读包（主表 + 高优先级附注 + 附注索引）。

用法（项目根 cwd）：
    python extensions/skills/annual-report-redflag-scanner/scripts/extract_block_excerpts.py \
        --report data/reports/md/000661/xxx.md \
        --index data/reports/md/000661/xxx.sections.json \
        --out-dir data/tmp/redflag/excerpts_000661_2025

产物（每块两个文件，行首保留原报告行号，便于证据定位）：
    {block}_main.md   合并主表原文 + 本块额外必读页 + 附注索引（默认 ≤ 9,000 字符）
    {block}_notes.md  本块优先级最高的附注页（默认 ≤ 22,000 字符）
    manifest.json

为什么主表按「行区间」抽、附注按「整页」抽：
- 主表本身就是表格，标题到下一张报表标题之间就是要读的全部内容，按行区间最精确，
  不会把母公司报表或下一张表的行带进来。
- 附注的文字和表格在转录时被打散：PDF 转出的 Markdown 把整页表格统一堆在页面末尾，
  表格常常排在后续几个附注标题之后。只有按整页取（标题页 + 下一页）才能把
  标题和它的表格凑到一起，按行截取只能拿到标题。

为什么按字符而不是按行配额：
同样 1,000 行，表格行与叙述行的字符数差 3~5 倍。旧版按 1,500 行配额，单块会膨胀到
8 万字符以上，子 Agent 要分 5~7 次读取；读满后上下文逼近压缩阈值，压缩会把超长的
tool_result 卸载成 200 字摘要、数值全部丢失，子 Agent 只能再读卸载文件，形成
「读 → 卸载 → 回读 → 再卸载」循环，最终烧穿 token 预算。按字符配额 + 只摘高优先级
附注，可以让每块 2 次读取读完，上下文保持在压缩阈值以下。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

# 每块：主表标题、额外必读页标题、附注优先级（越靠前越先占预算，超出预算的只进索引）
#
# 资产负债表按「流动资产 / 非流动资产 / 负债权益」拆成三个块：主表是同一张合并资产负债表，
# 但附注优先级各自独立。三块是三个独立执行单元，各读自己那份 notes，
# 不再让执行单元读同一份全表附注（那会把单块上下文顶到压缩阈值以上）。
_BS_STATEMENTS = ["合并资产负债表"]

# 流动资产端：按风险权重排序，预算内的页优先摘录，其余按主文件附注索引回查。
# 顺序即优先级：货币资金 / 应收 / 存货 / 受限资产 最靠前，
# 长尾科目（合同资产、其他流动资产、持有待售）只在预算有剩余时才会被摘录。
_BS_NOTES_CURRENT = [
    "货币资金",
    "应收账款",
    "应收票据",
    "存货",
    "所有权或使用权受到限制的资产",
    "其他应收款",
    "预付款项",
    "合同资产",
    "交易性金融资产",
    "应收款项融资",
    "其他流动资产",
    "持有待售资产",
]

# 非流动资产端：先减值高发项（商誉 / 在建工程 / 固定资产）与长投，再长尾科目。
_BS_NOTES_NONCURRENT = [
    "商誉",
    "在建工程",
    "固定资产",
    "无形资产",
    "长期股权投资",
    "长期应收款",
    "所有权或使用权受到限制的资产",
    "递延所得税资产",
    "工程物资",
    "其他非流动资产",
    "投资性房地产",
    "使用权资产",
    "长期待摊费用",
    "生物资产",
    "债权投资",
    "其他债权投资",
    "其他权益工具投资",
]

# 负债与权益端：先成本与杠杆（借款），再拖欠与税费，最后或有与权益工具
_BS_NOTES_LIABILITIES = [
    "短期借款",
    "应付账款",
    "应交税费",
    "其他应付款",
    "预计负债",
    "长期借款",
    "递延收益",
    "应付职工薪酬",
    "合同负债",
    "应付债券",
    "长期应付款",
]

BLOCK_SPECS: dict[str, dict] = {
    "balance_sheet_assets_current": {
        "statements": _BS_STATEMENTS,
        "extras": [],
        "notes": _BS_NOTES_CURRENT,
    },
    "balance_sheet_assets_noncurrent": {
        "statements": _BS_STATEMENTS,
        "extras": [],
        "notes": _BS_NOTES_NONCURRENT,
    },
    "balance_sheet_liabilities": {
        "statements": _BS_STATEMENTS,
        "extras": [],
        "notes": _BS_NOTES_LIABILITIES,
    },
    "income_statement": {
        "statements": ["合并利润表"],
        "extras": [
            "主要会计数据和财务指标",
            "分季度主要财务指标",
            "非经常性损益项目及金额",
        ],
        "notes": [
            "营业收入和营业成本",
            "销售费用",
            "管理费用",
            "研发费用",
            "财务费用",
            "其他收益",
            "投资收益",
            "信用减值损失",
            "资产减值损失",
            "所得税费用",
            "当期非经常性损益明细表",
        ],
    },
    "cashflow": {
        "statements": ["合并现金流量表"],
        "extras": ["现金流量表补充资料"],
        "notes": [
            "应收票据",
            "现金流量表项目",
            "短期借款",
            "长期借款",
            "货币资金",
        ],
    },
}

DEFAULT_MAX_MAIN_CHARS = 9_000
DEFAULT_MAX_NOTE_CHARS = 22_000
# 页数上限是单块附注的硬闸门（字符预算是另一道闸门）。
# 资产负债表拆成流动资产 / 非流动资产 / 负债权益三块后，各块按自己的 9 页计，
# 单块不会再背整张表的附注；包外的科目按主文件文末「附注索引」定向回查，不要靠调大这个值来省读取。
MAX_NOTE_PAGES = 9
MAX_STATEMENT_LINES = 260

ALL_STATEMENTS = [
    "合并资产负债表", "母公司资产负债表",
    "合并利润表", "母公司利润表",
    "合并现金流量表", "母公司现金流量表",
]

# 主表定位兜底：标题抓不到时按「报表行特征词」给页打分
# 资产端两侧与负债权益端共用同一张合并资产负债表，特征词相同
_BS_MARKERS = [
    "货币资金", "应收账款", "存货", "固定资产", "在建工程", "商誉",
    "短期借款", "长期借款", "应付账款", "合同负债",
    "资产总计", "负债合计", "所有者权益合计",
]

BLOCK_MARKERS: dict[str, list[str]] = {
    "balance_sheet_assets_current": _BS_MARKERS,
    "balance_sheet_assets_noncurrent": _BS_MARKERS,
    "balance_sheet_liabilities": _BS_MARKERS,
    "income_statement": [
        "营业总收入", "营业收入", "营业成本", "销售费用", "管理费用",
        "研发费用", "财务费用", "其他收益", "投资收益", "营业利润",
        "利润总额", "净利润", "归属于母公司所有者的净利润",
    ],
    "cashflow": [
        "销售商品、提供劳务收到的现金", "经营活动产生的现金流量净额",
        "购建固定资产", "取得借款收到的现金", "偿还债务支付的现金",
        "分配股利、利润或偿付利息支付的现金", "投资活动产生的现金流量净额",
        "筹资活动产生的现金流量净额", "现金及现金等价物净增加额",
    ],
}

# 附注区（合并口径）的起止标题关键词
_NOTES_START_KEYS = ("合并财务报表项目注释", "合并财务报表主要项目注释", "财务报表项目注释")
_NOTES_END_KEYS = (
    "母公司财务报表主要项目注释",
    "母公司财务报表项目注释",
    "母公司财务报表",
)

_PAGE_RE = re.compile(r"^##\s*Page\s+(\d+)\s*$", re.IGNORECASE)
_HEADING_RES = (
    re.compile(r"^\s*(\d{1,3})、\s*(\S.*)$"),
    re.compile(r"^\s*([一二三四五六七八九十]{1,3})、\s*(\S.*)$"),
    re.compile(r"^\s*[（(](\d{1,2})[)）]\s*(\S.*)$"),
)
_L1_RE = re.compile(r"^(\d{1,2})、\s*(\S.*)$")
_NUMERIC_RE = re.compile(r"^\d{1,4}$")


# ── 页面切分 / 噪声 ────────────────────────────────────────────────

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
    if _PAGE_RE.match(text):
        return True
    return False


def page_cost(lines: list[str], page: dict, noise: set[str]) -> int:
    """页面正文（剔除噪声后）的近似字符数，含行号前缀。"""
    total = 0
    for lineno in range(page["start"], page["end"] + 1):
        if not (1 <= lineno <= len(lines)):
            continue
        raw = lines[lineno - 1].rstrip()
        if _is_noise(raw, noise):
            continue
        total += len(raw) + len(str(lineno)) + 2
    return total


def page_of(pages: list[dict], lineno: int) -> int:
    for i, page in enumerate(pages):
        if page["start"] <= lineno <= page["end"]:
            return i
    return 0


def render_range(lines: list[str], start: int, end: int, noise: set[str]) -> str:
    out: list[str] = []
    for lineno in range(max(1, start), min(end, len(lines)) + 1):
        raw = lines[lineno - 1].rstrip()
        if _is_noise(raw, noise):
            continue
        out.append(f"{lineno}|{raw}")
    return "\n".join(out)


def render_pages(lines: list[str], pages: list[dict], indices: list[int], noise: set[str]) -> str:
    out: list[str] = []
    for idx in indices:
        page = pages[idx]
        out.append(f"### 原报告第 {page['page']} 页 (L{page['start']}-{page['end']})")
        body = render_range(lines, page["start"], page["end"], noise)
        if body:
            out.append(body)
        out.append("")
    return "\n".join(out)


# ── 标题定位 ──────────────────────────────────────────────────────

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


def _norm(text: str) -> str:
    return re.sub(r"[\s　]+", "", text or "")


def find_section_line(lines: list[str], keys: tuple[str, ...], start: int = 0) -> int:
    """返回首个包含任一关键词的非表格行（0-based 索引），找不到返回 -1。"""
    for i in range(start, len(lines)):
        text = lines[i].strip()
        if not text or text.startswith("|") or len(text) > 60:
            continue
        if any(key in text for key in keys):
            return i
    return -1


def find_heading(
    headings: list[dict], title: str, after: int = 0, before: int | None = None,
) -> dict | None:
    """在标题表中找目标标题：先精确匹配，再按包含匹配；取区间内最后一个。"""
    target = _norm(title)
    before = before if before is not None else 10 ** 9
    exact = [h for h in headings if _norm(h["title"]) == target and after < h["line"] <= before]
    if exact:
        return exact[-1]
    fuzzy = [h for h in headings if target and target in _norm(h["title"]) and after < h["line"] <= before]
    return fuzzy[-1] if fuzzy else None


def note_headings_in_region(lines: list[str], start_line: int, end_line: int) -> list[dict]:
    """附注区的一级标题（`N、科目`），附行号。"""
    out: list[dict] = []
    for i in range(start_line - 1, min(end_line, len(lines))):
        text = lines[i].strip()
        if not text or text.startswith("|") or len(text) > 40:
            continue
        m = _L1_RE.match(text)
        if m:
            out.append({"line": i + 1, "title": m.group(2).strip()})
    return out


def note_region(lines: list[str]) -> tuple[int, int]:
    """合并附注区行号区间 [start_line, end_line]；找不到时退化为全文。"""
    start_idx = find_section_line(lines, _NOTES_START_KEYS)
    if start_idx < 0:
        return 0, len(lines)
    end_idx = find_section_line(lines, _NOTES_END_KEYS, start=start_idx + 1)
    end_line = end_idx + 1 if end_idx > start_idx else len(lines)
    return start_idx + 1, end_line


# ── 主表定位 ──────────────────────────────────────────────────────

def score_pages(
    lines: list[str], pages: list[dict], markers: list[str], noise: set[str], min_score: int = 3,
) -> list[int]:
    scored: list[tuple[int, int]] = []
    for idx, page in enumerate(pages):
        body = [
            lines[i - 1]
            for i in range(page["start"], page["end"] + 1)
            if 1 <= i <= len(lines) and not _is_noise(lines[i - 1], noise)
        ]
        if sum(1 for line in body if line.lstrip().startswith("|")) < 8:
            continue
        text = "\n".join(body)
        present = sum(1 for marker in markers if marker in text)
        if present >= min_score:
            scored.append((present, idx))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [idx for _, idx in scored]


def statement_spans(
    lines: list[str], headings: list[dict], titles: list[str], boundary: int,
) -> list[tuple[str, int, int]]:
    """主表行区间：标题行 → 下一张报表标题行之前（附注区或行数上限封顶）。"""
    hits = []
    for title in ALL_STATEMENTS:
        hit = find_heading(headings, title, before=boundary)
        if hit:
            hits.append((hit["line"], title))
    hits.sort()
    lines_at = [line for line, _ in hits]

    spans: list[tuple[str, int, int]] = []
    for title in titles:
        hit = find_heading(headings, title, before=boundary)
        if not hit:
            continue
        start = hit["line"]
        later = [line for line in lines_at if line > start]
        end = (later[0] - 1) if later else (boundary - 1)
        end = min(end, start + MAX_STATEMENT_LINES)
        end = min(end, len(lines))
        spans.append((hit["title"], start, end))
    return spans


# ── 组装 ──────────────────────────────────────────────────────────

def _pages_for_heading(pages: list[dict], heading_line: int, max_pages: int = 2) -> list[int]:
    """附注标题对应的页：标题页 + 下一页（表格滞后到页末或下一页）。"""
    first = page_of(pages, heading_line)
    return list(range(first, min(first + max_pages, len(pages))))


def _append_new_pages(
    lines: list[str], pages: list[dict], idxs: list[int], chosen: list[int],
    noise: set[str], budget: int, used: int,
) -> tuple[str, int, list[int]]:
    """把尚未收录的页追加进输出；预算不足则整页跳过（不截断表格）。"""
    new = [i for i in idxs if i not in chosen]
    cost = sum(page_cost(lines, pages[i], noise) for i in new)
    if new and used + cost > budget:
        return "", used, []
    text = render_pages(lines, pages, new, noise) if new else ""
    chosen.extend(new)
    return text, used + cost, new


def build_main_file(
    lines: list[str], pages: list[dict], headings: list[dict], noise: set[str],
    spec: dict, block: str, report_name: str, notes_name: str, max_chars: int,
) -> tuple[str, list[dict], list[dict]]:
    boundary = find_section_line(lines, _NOTES_START_KEYS)
    boundary = boundary + 1 if boundary >= 0 else len(lines)

    header = [
        f"# 排雷阅读包｜{block}｜{report_name}",
        "",
        "> 合并口径原文，行号即原报告行号，可直接作为证据位置引用。",
        "> 主表与必读页在本文件；本块高优先级附注在 "
        f"`{notes_name}`；其余附注按文末索引定向回查（read_file 一次一页）。",
        "",
        "## 一、合并主表",
        "",
    ]
    body: list[str] = []
    covered: list[dict] = []
    used = 0

    spans = statement_spans(lines, headings, spec["statements"], boundary)
    if spans:
        for title, start, end in spans:
            text = render_range(lines, start, end, noise)
            body.append(f"### {title}（L{start}-L{end}）\n")
            body.append(text + "\n")
            used += len(text)
    else:
        # 标题抓不到：按报表行特征词打分取前三页
        fallback = score_pages(lines, pages, BLOCK_MARKERS.get(block, []), noise)[:3]
        for idx in fallback:
            body.append(render_pages(lines, pages, [idx], noise))
            used += page_cost(lines, pages[idx], noise)
            covered.append({
                "page": pages[idx]["page"],
                "line_start": pages[idx]["start"],
                "line_end": pages[idx]["end"],
            })

    omitted_extras: list[str] = []
    if spec["extras"]:
        body.append("## 二、本块必读页\n")
        chosen_pages: list[int] = []
        for title in spec["extras"]:
            hit = find_heading(headings, title, before=boundary)
            if not hit:
                omitted_extras.append(title)
                continue
            idxs = _pages_for_heading(pages, hit["line"])
            text, used, new = _append_new_pages(
                lines, pages, idxs, chosen_pages, noise, max_chars, used,
            )
            if not new:
                omitted_extras.append(f"{title}（超出字符预算或已收录）")
                continue
            body.append(f"### {hit['title']}（标题 L{hit['line']}）\n")
            body.append(text)
            covered.extend({
                "page": pages[i]["page"],
                "line_start": pages[i]["start"],
                "line_end": pages[i]["end"],
            } for i in new)

    # 附注索引：全量一级附注标题（含未摘录项），供定向回查
    start_line, end_line = note_region(lines)
    note_index: list[dict] = []
    if start_line:
        for item in note_headings_in_region(lines, start_line, end_line):
            note_index.append({
                "title": item["title"],
                "line": item["line"],
                "page": pages[page_of(pages, item["line"])]["page"],
            })

    index_lines = [
        "## 三、附注索引（定向回查用）",
        "",
        "| 附注 | 标题行 | 页 |",
        "|------|--------|----|",
    ]
    index_lines += [f"| {it['title']} | L{it['line']} | {it['page']} |" for it in note_index]
    index_lines += [
        "",
        "> 回查方法：`read_file(path=report_path, start_line=<标题行>, max_lines=60)`，",
        "> 表格通常在本页末尾或下一页；同一附注只读一次，读完立即判断。",
    ]
    if omitted_extras:
        index_lines.append("> 本次未摘录的必读页：" + "、".join(omitted_extras))

    return "\n".join(header) + "\n".join(body) + "\n" + "\n".join(index_lines) + "\n", covered, note_index


def build_notes_file(
    lines: list[str], pages: list[dict], noise: set[str],
    spec: dict, block: str, report_name: str, main_name: str, max_chars: int,
) -> tuple[str, list[dict], list[str], list[str]]:
    start_line, end_line = note_region(lines)
    all_notes = note_headings_in_region(lines, start_line, end_line) if start_line else []
    if not all_notes:
        return (
            f"# 排雷附注摘录｜{block}｜{report_name}\n\n"
            f"> 未定位到合并附注区，请按 `{main_name}` 文末索引回查。\n",
            [], [], list(spec["notes"]),
        )

    def locate(title: str) -> dict | None:
        exact = [n for n in all_notes if _norm(n["title"]) == _norm(title)]
        if exact:
            return exact[0]
        fuzzy = [n for n in all_notes if _norm(title) in _norm(n["title"])]
        return fuzzy[0] if fuzzy else None

    header = [
        f"# 排雷附注摘录｜{block}｜{report_name}",
        "",
        "> 只含本块优先级最高的附注页，已按字符预算裁剪；表格统一排在本页末尾或下一页。",
        f"> 清单外的附注按 `{main_name}` 文末「附注索引」定向回查，单页读取即可。",
        "",
    ]
    chosen: list[int] = []
    used = 0
    included: list[str] = []
    omitted: list[str] = []
    blocks: list[str] = []

    for title in spec["notes"]:
        if len(chosen) >= MAX_NOTE_PAGES:
            omitted.append(title)
            continue
        hit = locate(title)
        if not hit:
            omitted.append(title)
            continue
        idxs = _pages_for_heading(pages, hit["line"])
        text, used, new = _append_new_pages(
            lines, pages, idxs, chosen, noise, max_chars, used,
        )
        if not new:
            # 页已被前面的附注收录（同页多科目）：不重复渲染，也不再单独列出
            omitted.append(title)
            continue
        blocks.append(f"## {hit['title']}（标题 L{hit['line']}）\n")
        blocks.append(text)
        included.append(hit["title"])

    tail: list[str] = []
    if omitted:
        tail = [
            "## 未摘录的优先附注（按索引回查）",
            "",
            "、".join(omitted),
            "",
        ]
    text = "\n".join(header) + "\n".join(blocks + tail)
    covered = [
        {"page": pages[i]["page"], "line_start": pages[i]["start"], "line_end": pages[i]["end"]}
        for i in sorted(chosen)
    ]
    return text, covered, included, omitted


# ── 入口 ──────────────────────────────────────────────────────────

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", required=True, help="年报 Markdown 路径")
    parser.add_argument("--index", required=True, help="章节索引 .sections.json 路径")
    parser.add_argument("--out-dir", required=True, help="片段输出目录（data/ 下）")
    parser.add_argument("--max-main-chars", type=int, default=DEFAULT_MAX_MAIN_CHARS,
                        help=f"每块主文件字符上限（默认 {DEFAULT_MAX_MAIN_CHARS}）")
    parser.add_argument("--max-note-chars", type=int, default=DEFAULT_MAX_NOTE_CHARS,
                        help=f"每块附注文件字符上限（默认 {DEFAULT_MAX_NOTE_CHARS}）")
    parser.add_argument("--blocks", default=",".join(BLOCK_SPECS), help="要抽取的块，逗号分隔")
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

    manifest: dict[str, dict] = {}
    for block in [b.strip() for b in args.blocks.split(",") if b.strip()]:
        spec = BLOCK_SPECS.get(block)
        if not spec:
            print(f"WARN: 未知块 {block}，跳过", file=sys.stderr)
            continue

        main_name = f"{block}_main.md"
        notes_name = f"{block}_notes.md"
        main_text, main_pages, note_index = build_main_file(
            lines, pages, headings, noise, spec, block,
            report_path.name, notes_name, args.max_main_chars,
        )
        notes_text, notes_pages, included, omitted = build_notes_file(
            lines, pages, noise, spec, block,
            report_path.name, main_name, args.max_note_chars,
        )

        (out_dir / main_name).write_text(main_text, encoding="utf-8")
        (out_dir / notes_name).write_text(notes_text, encoding="utf-8")
        manifest[block] = {
            "main": {
                "file": str(out_dir / main_name).replace("\\", "/"),
                "chars": len(main_text),
                "pages": main_pages,
            },
            "notes": {
                "file": str(out_dir / notes_name).replace("\\", "/"),
                "chars": len(notes_text),
                "pages": notes_pages,
                "included": included,
                "omitted": omitted,
            },
            "note_index": note_index,
        }

    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print("阅读包已生成（每块两个文件，main 默认一次可读完；notes 用 max_chars=30000）：")
    for block, info in manifest.items():
        print(f"- {block}: main={info['main']['chars']} 字符 | notes={info['notes']['chars']} 字符")
        print(f"  附注已摘录：{'、'.join(info['notes']['included']) or '无'}")
        if info["notes"]["omitted"]:
            print(f"  附注未摘录（按索引回查）：{'、'.join(info['notes']['omitted'])}")
    print(f"- manifest: {str(out_dir / 'manifest.json').replace(chr(92), '/')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
