#!/usr/bin/env python3
"""Shared rules and locate helpers for annual-report section indexes."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable


FINANCIAL_REPORT_SPECS = [
    {
        "chapter_id": "financial_report_audit_report",
        "aliases": ["审计报告", "审计报告正文", "独立审计报告"],
        "content_signatures": [
            ["审计意见", "关键审计事项"],
            ["审计报告", "注册会计师"],
        ],
    },
    {
        "chapter_id": "financial_report_review_report",
        "aliases": [
            "审阅报告",
            "中期审阅报告",
            "独立审阅报告",
            "审阅报告正文",
        ],
        "content_signatures": [
            ["审阅报告", "注册会计师"],
            ["审阅报告", "有限保证"],
        ],
    },
    {
        "chapter_id": "financial_report_consolidated_balance_sheet",
        "aliases": [
            "合并资产负债表",
            "合并及公司资产负债表",
            "合并及母公司资产负债表",
            "中期合并资产负债表",
            "中期合并及公司资产负债表",
            "未经审计合并资产负债表",
            "未经审计合并及公司资产负债表",
        ],
        "content_signatures": [
            ["资产总计", "负债和股东权益总计"],
            ["资产总计", "负债合计", "股东权益合计"],
        ],
    },
    {
        "chapter_id": "financial_report_consolidated_income_statement",
        "aliases": [
            "合并利润表",
            "合并及公司利润表",
            "合并及母公司利润表",
            "中期合并利润表",
            "中期合并及公司利润表",
            "未经审计合并利润表",
            "未经审计合并及公司利润表",
        ],
        "content_signatures": [
            ["营业总收入", "营业利润", "利润总额", "净利润"],
            ["营业收入", "营业成本", "营业利润", "净利润"],
        ],
    },
    {
        "chapter_id": "financial_report_consolidated_cash_flow_statement",
        "aliases": [
            "合并现金流量表",
            "合并及公司现金流量表",
            "合并及母公司现金流量表",
            "中期合并现金流量表",
            "中期合并及公司现金流量表",
            "未经审计合并现金流量表",
            "未经审计合并及公司现金流量表",
        ],
        "content_signatures": [
            ["经营活动", "投资活动", "筹资活动", "现金及现金等价物净增加"],
        ],
    },
    {
        "chapter_id": "financial_report_accounting_policy",
        "aliases": [
            "重要会计政策及会计估计",
            "重要会计政策和会计估计",
            "主要会计政策及会计估计",
            "主要会计政策和会计估计",
            "会计政策及会计估计",
            "会计政策和会计估计",
            "公司重要会计政策、会计估计",
            "公司重要会计政策及会计估计",
            "重要会计政策、会计估计",
            "财务报表编制基础及重要会计政策",
            "财务报表的编制基础及重要会计政策",
        ],
        "content_signatures": [["会计政策", "会计估计"]],
    },
    {
        "chapter_id": "financial_report_notes",
        "aliases": [
            "合并财务报表主要项目注释",
            "合并财务报表项目注释",
            "合并财务报表主要项目附注",
            "合并财务报表项目附注",
            "合并财务报表附注",
            "合并财务报表附注中的项目注释",
            "合并报表附注",
            "财务报表主要项目注释",
            "财务报表附注",
            "中期简要财务报表附注",
            "中期财务报表附注",
            "中期简要合并财务报表附注",
            "中期简要合并财务报表项目附注",
            "中期简要合并财务报表项目注释",
        ],
        "content_signatures": [
            ["合并财务报表项目附注", "货币资金", "交易性金融资产"],
            ["合并财务报表项目注释", "货币资金", "交易性金融资产"],
        ],
    },
]

ANNUAL_FINANCIAL_IDS = {
    "financial_report_audit_report",
    "financial_report_consolidated_balance_sheet",
    "financial_report_consolidated_income_statement",
    "financial_report_consolidated_cash_flow_statement",
    "financial_report_accounting_policy",
    "financial_report_notes",
}
SEMIANNUAL_FINANCIAL_IDS = {
    "financial_report_review_report",
    "financial_report_consolidated_balance_sheet",
    "financial_report_consolidated_income_statement",
    "financial_report_consolidated_cash_flow_statement",
    "financial_report_accounting_policy",
    "financial_report_notes",
}


def financial_report_specs(report_type: str | None) -> list[dict]:
    if report_type == "annual":
        allowed = ANNUAL_FINANCIAL_IDS
    elif report_type in {"semiannual", "quarterly"}:
        allowed = SEMIANNUAL_FINANCIAL_IDS
    else:
        allowed = ANNUAL_FINANCIAL_IDS | SEMIANNUAL_FINANCIAL_IDS
    return [spec for spec in FINANCIAL_REPORT_SPECS if spec["chapter_id"] in allowed]

PUNCT_TRANSLATION = str.maketrans(
    "",
    "",
    " \t\r\n　-—_()（）[]【】{}《》<>:：;；,.，。!?！？'\"“”‘’|/\\·•",
)
TOP_LEVEL_TOC_PATTERN = re.compile(
    r"^(?:\d+\s+)?(第[一二三四五六七八九十]+[章节])\s*(.+?)\s*(?:[.．·… ]+\d+)?$"
)
FLEX_HEADING_PATTERN = re.compile(
    r"^(第[一二三四五六七八九十]+[章节]|[一二三四五六七八九十百]+、|\d+、|\d+\.\d+\s+)"
)
PAGE_HEADER_PATTERN = re.compile(r"^##\s*Page\s+(\d+)\s*$", re.IGNORECASE)
NOTE_ITEM_PATTERN = re.compile(r"^(\d+)(?:、|[.．])\s*(.+)$")
PAREN_ARABIC_NOTE_ITEM_PATTERN = re.compile(r"^[（(](\d+)[）)]\s*(.+)$")
PAREN_NOTE_ITEM_PATTERN = re.compile(r"^[（(]([一二三四五六七八九十百零〇]+)[）)]\s*(.+)$")
CN_CHILD_HEADING_PATTERN = re.compile(r"^([一二三四五六七八九十百]+、)\s*(.+)$")
SECTION_PREFIX_PATTERN = re.compile(r"^(第[一二三四五六七八九十]+[章节])\s*(.*)$")
FINANCIAL_STATEMENT_HEADING_PATTERN = re.compile(
    r"^(?:(?:20\d{2}\s*(?:年度|半年度|中期)|[一二三四五六七八九十百]+)[\s、.]*)?"
    r"(?:(?:中期|未经审计)\s*)?"
    r"(?:(?:合并|公司|母公司)(?:及(?:公司|母公司))?|合并财务报表)?"
    r"(?:资产负债表|利润表|现金流量表|股东权益变动表)"
    r"(?:\s*[（(]续[）)])?$"
)
FINANCIAL_NOTE_ROOT_PATTERN = re.compile(
    r"^(?:(?:20\d{2}\s*(?:年度|半年度|中期)|[一二三四五六七八九十百]+)[\s、.]*)?"
    r"(?:(?:中期)?(?:简要)?(?:合并)?财务报表)"
    r"(?:项目附注|项目注释|主要项目附注|主要项目注释)$"
)
ACCOUNTING_POLICY_HEADING_PATTERN = re.compile(
    r"^(?:(?:[一二三四五六七八九十百]+|\d+(?:\.\d+)?)[\s、.]*)?"
    r"(?:主要|重要)?会计政策(?:和|及|、)?会计估计"
    r"(?:\s*[（(]续[）)])?$"
)

CHINESE_NUMERAL_MAP = {
    "一": 1,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
}

_TOC_DOTTED_PAGE_RE = re.compile(r"[.．·…\s]{4,}\d+\s*$")
_BOOKMARK_NOISE = re.compile(
    r"[\s□■☑☒√✔✕×]*适用[\s□■☑☒√✔✕×]*不适用|"
    r"[\s□■☑☒√✔✕×]*是[\s□■☑☒√✔✕×]*否|"
    r"\s*无\s*$"
)
_BOOKMARK_CHECKBOX = re.compile(r"[□■☑☒√✔✕×]+")


@dataclass
class ChapterNode:
    chapter_id: str
    title: str
    line_start: int
    line_end: int
    children: list["ChapterNode"] = field(default_factory=list)
    chapter_role: str | None = None
    contained_in: str | None = None

    def to_json(self) -> dict:
        payload = {
            "chapter_id": self.chapter_id,
            "title": self.title,
            "line_start": self.line_start,
            "line_end": self.line_end,
        }
        if self.children:
            payload["children"] = [child.to_json() for child in self.children]
        if self.chapter_role:
            payload["chapter_role"] = self.chapter_role
        if self.contained_in:
            payload["contained_in"] = self.contained_in
        return payload


@dataclass
class LocatedNode:
    chapter_id: str
    line_start: int
    title: str
    matched_alias: str
    located_in_pass: str
    line_end: int = 0
    children: list[ChapterNode] = field(default_factory=list)
    chapter_role: str | None = None
    contained_in: str | None = None

    def to_chapter(self) -> ChapterNode:
        return ChapterNode(
            chapter_id=self.chapter_id,
            title=self.title,
            line_start=self.line_start,
            line_end=self.line_end,
            children=self.children,
            chapter_role=self.chapter_role,
            contained_in=self.contained_in,
        )


@dataclass
class TopLevelSpec:
    chapter_id: str
    aliases: list[str]
    toc_title: str
    toc_name: str
    toc_prefix: str
    order: int
    role: str = "other"


def normalize(text: str) -> str:
    return text.translate(PUNCT_TRANSLATION)


def classify_report_type(text: str) -> str | None:
    value = normalize(text)
    if not value:
        return None
    if any(token in value for token in ("半年度报告", "半年报", "中期报告", "中报")):
        return "semiannual"
    if any(token in value for token in ("第一季度报告", "第三季度报告", "季度报告", "季报")):
        return "quarterly"
    if "年度报告" in value or "年报" in value:
        return "annual"
    return None


def infer_report_type(report_path: Path, lines: list[str]) -> str:
    report_type = classify_report_type(report_path.stem)
    if report_type:
        return report_type
    header = "\n".join(line for _, line in non_empty_lines(lines, 0, 120))
    return classify_report_type(header) or "annual"


def period_metadata(report_type: str, year: int | None) -> dict:
    if year is None:
        return {
            "period_start": None,
            "period_end": None,
            "period_label": None,
        }
    if report_type == "semiannual":
        return {
            "period_start": f"{year}-01-01",
            "period_end": f"{year}-06-30",
            "period_label": f"{year}年半年度",
        }
    if report_type == "annual":
        return {
            "period_start": f"{year}-01-01",
            "period_end": f"{year}-12-31",
            "period_label": f"{year}年年度",
        }
    return {
        "period_start": None,
        "period_end": None,
        "period_label": f"{year}年季度",
    }


def chapter_role_for_title(title: str) -> str:
    core = strip_heading_prefix(title)
    if "管理层讨论与分析" in core or "经营情况讨论及分析" in core:
        return "mda"
    if (
        "公司简介" in core
        or "公司基本情况" in core
        or "主要财务指标" in core
        or "会计数据和财务指标" in core
        or core in {"关于我们", "重要提示及释义"}
    ):
        return "profile"
    if "公司治理" in core or "公司管治" in core or "环境、社会与治理" in core:
        return "governance"
    if "重要事项" in core or "重大事项" in core:
        return "important_matters"
    if "股份变动" in core or "股东情况" in core or "股东信息" in core:
        return "share_capital"
    if "债券" in core:
        return "bonds"
    return "other"


def is_financial_root_title(title: str) -> bool:
    core = strip_heading_prefix(title).strip()
    return core in {"财务报告", "财务会计报告", "财务报表"}


def non_empty_lines(lines: list[str], start: int, stop: int) -> Iterable[tuple[int, str]]:
    for index in range(max(0, start), min(len(lines), stop)):
        line = lines[index].strip()
        if line:
            yield index + 1, line


def chinese_numeral_to_int(text: str) -> int | None:
    if not text:
        return None
    if text == "十":
        return 10
    if text.startswith("十"):
        tail = text[1:]
        return 10 + CHINESE_NUMERAL_MAP.get(tail, 0)
    if text.endswith("十"):
        head = CHINESE_NUMERAL_MAP.get(text[0])
        if head is None:
            return None
        return head * 10
    if "十" in text:
        head, tail = text.split("十", 1)
        head_value = CHINESE_NUMERAL_MAP.get(head, 1)
        tail_value = CHINESE_NUMERAL_MAP.get(tail, 0)
        return head_value * 10 + tail_value
    return CHINESE_NUMERAL_MAP.get(text)


def chapter_order_from_prefix(prefix: str) -> int:
    match = re.match(r"^第([一二三四五六七八九十]+)[章节]$", prefix)
    if not match:
        return 0
    return chinese_numeral_to_int(match.group(1)) or 0


def _looks_like_toc_entry(line: str) -> re.Match[str] | None:
    stripped = line.strip()
    if not stripped:
        return None
    match = TOP_LEVEL_TOC_PATTERN.match(stripped)
    if not match:
        return None
    if _TOC_DOTTED_PAGE_RE.search(stripped):
        return match
    return None


def detect_toc(lines: list[str], chunk_size: int = 200, max_chunks: int = 10) -> tuple[int, int, list[dict]]:
    toc_start = 0
    toc_end = 0
    entries: list[dict] = []
    seen_titles: set[str] = set()

    upper = min(len(lines), chunk_size * max_chunks)
    for chunk_end in range(chunk_size, upper + chunk_size, chunk_size):
        chunk_end = min(chunk_end, len(lines))
        chunk_lines = lines[:chunk_end]

        if not toc_start:
            for idx, raw in enumerate(chunk_lines, start=1):
                if raw.strip() == "目录":
                    toc_start = idx
                    break
            if not toc_start:
                dotted_hits = [
                    idx for idx, raw in enumerate(chunk_lines, start=1) if _looks_like_toc_entry(raw)
                ]
                if len(dotted_hits) >= 3:
                    toc_start = dotted_hits[0]

        if not toc_start:
            continue

        entries = []
        seen_titles = set()
        toc_end = 0
        has_toc_heading = lines[toc_start - 1].strip() == "目录"
        for idx, raw in enumerate(chunk_lines[toc_start - 1 :], start=toc_start):
            stripped = raw.strip()
            if not stripped:
                continue
            match = (
                TOP_LEVEL_TOC_PATTERN.match(stripped)
                if has_toc_heading
                else _looks_like_toc_entry(stripped)
            )
            if not match:
                continue
            name = match.group(2).strip()
            name = _TOC_DOTTED_PAGE_RE.sub("", name).strip(" .．·…")
            if not name:
                continue
            full_title = f"{match.group(1)} {name}".strip()
            normalized_title = normalize(full_title)
            if normalized_title in seen_titles:
                continue
            seen_titles.add(normalized_title)
            entries.append(
                {
                    "line": idx,
                    "prefix": match.group(1),
                    "name": name,
                    "title": full_title,
                    "order": chapter_order_from_prefix(match.group(1)),
                }
            )
            toc_end = idx

        if entries and any(is_financial_root_title(entry["title"]) for entry in entries):
            break

        if len(entries) >= 6 and toc_end and chunk_end - toc_end >= 20:
            break

    return toc_start, toc_end, entries


def line_looks_like_heading(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return False
    if PAGE_HEADER_PATTERN.match(stripped):
        return False
    if stripped.isdigit():
        return False
    if "|" in stripped:
        return False
    if len(stripped) > 80:
        return False
    if "......" in stripped or "……" in stripped:
        return False
    if stripped.startswith(
        (
            "合并财务报表主要项目注释",
            "合并财务报表项目注释",
            "合并财务报表主要项目附注",
            "合并财务报表项目附注",
            "合并财务报表附注",
            "合并报表附注",
            "财务报表主要项目注释",
            "财务报表附注",
            "中期简要财务报表附注",
        )
    ):
        return True
    unnumbered = strip_heading_prefix(stripped)
    if (
        FINANCIAL_STATEMENT_HEADING_PATTERN.match(unnumbered)
        or FINANCIAL_NOTE_ROOT_PATTERN.match(unnumbered)
        or ACCOUNTING_POLICY_HEADING_PATTERN.match(unnumbered)
    ):
        return True
    return bool(FLEX_HEADING_PATTERN.match(stripped)) or stripped.startswith(
        ("审计报告正文", "审阅报告", "合并资产负债表", "合并利润表", "合并现金流量表")
    )


def build_windows(lines: list[str], start_index: int, span: int = 3) -> list[tuple[int, str]]:
    windows = []
    for offset in range(span):
        real_index = start_index + offset
        if real_index >= len(lines):
            break
        joined = "".join(lines[real_index : min(len(lines), real_index + span)])
        windows.append((real_index + 1, normalize(joined)))
    return windows


def find_candidates(
    lines: list[str], aliases: list[str], search_start: int = 1, search_end: int | None = None
) -> list[int]:
    search_end = search_end or len(lines)
    alias_norms = [normalize(alias) for alias in aliases]
    candidates: list[int] = []
    last_added = -99

    for index in range(max(0, search_start - 1), min(len(lines), search_end)):
        for candidate_line, normalized_window in build_windows(lines, index):
            if any(alias in normalized_window for alias in alias_norms):
                if candidate_line - last_added > 2:
                    candidates.append(candidate_line)
                    last_added = candidate_line
                break

    return candidates


def strip_heading_prefix(text: str) -> str:
    stripped = text.strip()
    stripped = re.sub(r"^第[一二三四五六七八九十]+[章节]\s*", "", stripped)
    stripped = re.sub(r"^[一二三四五六七八九十百]+、\s*", "", stripped)
    stripped = re.sub(r"^\d+(?:\.\d+)*[、.．]\s*", "", stripped)
    return stripped.strip()


def line_looks_like_peer_heading(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return False
    if PAGE_HEADER_PATTERN.match(stripped):
        return False
    if stripped.isdigit() or "|" in stripped:
        return False
    if len(stripped) > 80:
        return False
    if stripped.startswith(("母公司财务报表主要项目注释", "母公司财务报表附注", "母公司报表附注")):
        return True
    return bool(
        re.match(
            r"^第[一二三四五六七八九十]+[章节]",
            stripped,
        )
    )


def clean_note_item_name(text: str) -> str:
    cleaned = re.sub(r"\s+[√□▢■].*$", "", text.strip())
    cleaned = re.sub(r"\s+(适用|不适用).*$", "", cleaned)
    cleaned = re.sub(r"\s*[（(]\s*续\s*[）)]\s*$", "", cleaned)
    return cleaned.strip()


def parse_note_item_heading(line: str) -> tuple[str, str, str] | None:
    stripped = line.strip()
    if not stripped:
        return None
    if PAGE_HEADER_PATTERN.match(stripped):
        return None
    if "|" in stripped or len(stripped) > 80:
        return None

    item_no: str | None = None
    raw_title: str | None = None
    display_prefix: str | None = None

    match = NOTE_ITEM_PATTERN.match(stripped)
    if match:
        item_no = match.group(1)
        raw_title = match.group(2)
        display_prefix = (
            f"{item_no}. "
            if re.match(r"^\d+[.．]", stripped)
            else f"{item_no}、"
        )
    else:
        paren_arabic = PAREN_ARABIC_NOTE_ITEM_PATTERN.match(stripped)
        if paren_arabic:
            item_no = paren_arabic.group(1)
            raw_title = paren_arabic.group(2)
            display_prefix = f"({item_no}) "
        else:
            paren_cn = PAREN_NOTE_ITEM_PATTERN.match(stripped)
            if paren_cn:
                cn_no = paren_cn.group(1)
                arabic = chinese_numeral_to_int(cn_no)
                if arabic is not None:
                    item_no = str(arabic)
                    raw_title = paren_cn.group(2)
                    display_prefix = f"（{cn_no}）"
    if not item_no or raw_title is None or display_prefix is None:
        return None

    normalized_title = clean_note_item_name(raw_title)
    if not normalized_title:
        return None
    if len(normalized_title) > 30:
        return None
    if any(token in normalized_title for token in ("。", "；", "：", "因此", "由于")):
        return None
    display_title = f"{display_prefix}{normalized_title}"
    return item_no, normalized_title, display_title


def note_heading_style(line: str) -> str | None:
    stripped = line.strip()
    if re.match(r"^\d+、", stripped):
        return "numbered"
    if re.match(r"^\d+[.．]\s*", stripped):
        return "decimal"
    if PAREN_ARABIC_NOTE_ITEM_PATTERN.match(stripped):
        return "paren_arabic"
    if PAREN_NOTE_ITEM_PATTERN.match(stripped):
        return "paren_chinese"
    return None


def score_candidate(
    lines: list[str], candidate_line: int, aliases: list[str], toc_start: int, toc_end: int
) -> tuple[int, str]:
    if toc_start and toc_start <= candidate_line <= toc_end + 2:
        return -100, "inside_toc"

    alias_norms = [normalize(alias) for alias in aliases]
    start = max(0, candidate_line - 3)
    end = min(len(lines), candidate_line + 2)
    joined = normalize("".join(lines[start:end]))
    line = lines[candidate_line - 1].strip()
    line_core = normalize(strip_heading_prefix(line))
    window = lines[max(0, candidate_line - 21) : min(len(lines), candidate_line + 20)]
    score = 0

    if any(alias in normalize(line) for alias in alias_norms):
        score += 6
    if any(alias in joined for alias in alias_norms):
        score += 5
    if line_looks_like_heading(line):
        score += 5
    elif candidate_line < len(lines) and line_looks_like_heading(lines[candidate_line].strip()):
        score += 3

    if any(line_core == alias for alias in alias_norms):
        score += 12
    elif any(line_core.startswith(alias) for alias in alias_norms):
        score += 6
    elif any(alias in line_core for alias in alias_norms):
        score += 2

    stripped_window = [item.strip() for item in window if item.strip()]
    if any("目录" == item for item in stripped_window[:3]):
        score -= 8
    if any("......" in item or "……" in item for item in stripped_window[:5]):
        score -= 8
    if any(item.startswith("浙江") and "年度报告全文" in item for item in stripped_window[:4]):
        score -= 1
    if any(token in line for token in ("详见", "附注（", "项目注释（")):
        score -= 6
    if line.isdigit() or "|" in line:
        score -= 4

    return score, "ok" if score >= 7 else "weak"


def canonical_title_from_window(
    lines: list[str], candidate_line: int, aliases: list[str]
) -> tuple[int, str, str]:
    alias_norms = [(alias, normalize(alias)) for alias in aliases]
    for offset in range(3):
        start = candidate_line - 1 + offset
        if start >= len(lines):
            break
        segment = "".join(lines[start : min(len(lines), start + 3)])
        normalized_segment = normalize(segment)
        for alias, alias_norm in alias_norms:
            if alias_norm in normalized_segment:
                for look_ahead in range(3):
                    line_index = start + look_ahead
                    if line_index >= len(lines):
                        break
                    candidate_title = lines[line_index].strip()
                    if candidate_title and alias_norm in normalize(candidate_title):
                        return line_index + 1, candidate_title, alias
                first_non_empty_index = next(
                    (i for i in range(start, min(len(lines), start + 3)) if lines[i].strip()), start
                )
                return first_non_empty_index + 1, lines[first_non_empty_index].strip(), alias
    fallback_title = lines[candidate_line - 1].strip() or aliases[0]
    return candidate_line, fallback_title, aliases[0]


def locate_node(
    lines: list[str],
    chapter_id: str,
    aliases: list[str],
    toc_start: int,
    toc_end: int,
    search_start: int = 1,
    search_end: int | None = None,
    pass_name: str = "first_pass",
) -> LocatedNode | None:
    candidates = find_candidates(lines, aliases, search_start=search_start, search_end=search_end)
    best_match: tuple[int, int, str, str] | None = None
    seen_lines: set[int] = set()

    for candidate_line in candidates:
        resolved_line, title, matched_alias = canonical_title_from_window(
            lines, candidate_line, aliases
        )
        if resolved_line in seen_lines:
            continue
        seen_lines.add(resolved_line)
        score, _ = score_candidate(lines, resolved_line, aliases, toc_start, toc_end)
        if best_match is None or score > best_match[0] or (
            score == best_match[0] and resolved_line < best_match[1]
        ):
            best_match = (score, resolved_line, title, matched_alias)

    if best_match is None or best_match[0] < 7:
        return None

    _, line_start, title, matched_alias = best_match
    return LocatedNode(
        chapter_id=chapter_id,
        line_start=line_start,
        title=title,
        matched_alias=matched_alias,
        located_in_pass=pass_name,
    )


def infer_company(lines: list[str]) -> str:
    for _, line in non_empty_lines(lines, 0, 120):
        if "股份有限公司" not in line:
            continue
        match = re.search(r"[\u4e00-\u9fffA-Za-z0-9（）()·]{2,80}股份有限公司", line)
        if match:
            return match.group(0).strip()
        return line.replace("全文", "").strip()
    return ""


def extract_report_year_from_text(text: str) -> int | None:
    """Parse a report year without eating ticker digits (e.g. 002027 → 2027)."""
    if not text:
        return None
    with_suffix = re.search(r"(?<!\d)((?:19|20)\d{2})\s*年", text)
    if with_suffix:
        return int(with_suffix.group(1))
    standalone = re.search(r"(?<!\d)((?:19|20)\d{2})(?!\d)", text)
    if standalone:
        return int(standalone.group(1))
    return None


def infer_ticker_and_year(report_path: Path, lines: list[str]) -> tuple[str, int | None]:
    stem = report_path.stem
    ticker_match = re.search(r"(\d{6})", stem)
    ticker = ticker_match.group(1) if ticker_match else ""

    year = extract_report_year_from_text(stem)
    if year is not None:
        return ticker, year

    for _, line in non_empty_lines(lines, 0, 120):
        inline_year = re.search(
            r"((?:19|20)\d{2})\s*年(?:年度|半年度|中期|第[一三]季度)?(?:报告|报)",
            line,
        )
        if inline_year:
            return ticker, int(inline_year.group(1))

    return ticker, None


def default_output_path(report_path: Path) -> Path:
    return report_path.with_name(f"{report_path.stem}.sections.json")


def report_file_value(report_path: Path) -> str:
    parts = list(report_path.parts)
    if "annual_report" in parts:
        start = parts.index("annual_report")
        return str(Path(*parts[start:]))
    if "data" in parts and "reports" in parts:
        start = parts.index("data")
        return str(Path(*parts[start:]))
    return str(report_path)


def top_level_aliases(entry: dict) -> list[str]:
    return [
        entry["title"],
        f"{entry['prefix']} {entry['name']}",
        f"{entry['prefix']}{entry['name']}",
        entry["name"],
    ]


def build_top_level_specs(toc_entries: list[dict]) -> tuple[list[TopLevelSpec], dict | None]:
    specs: list[TopLevelSpec] = []
    financial_entry: dict | None = None
    for entry in toc_entries:
        if is_financial_root_title(entry["title"]):
            financial_entry = entry
            continue
        order = entry.get("order") or len(specs) + 1
        specs.append(
            TopLevelSpec(
                chapter_id=f"chapter_{order:02d}",
                aliases=top_level_aliases(entry),
                toc_title=entry["title"],
                toc_name=entry["name"],
                toc_prefix=entry["prefix"],
                order=order,
                role=chapter_role_for_title(entry["title"]),
            )
        )
    return specs, financial_entry


def assign_top_level_line_ends(nodes: list[LocatedNode], total_lines: int) -> None:
    nodes.sort(key=lambda item: item.line_start)
    for index, node in enumerate(nodes):
        next_start = nodes[index + 1].line_start if index < len(nodes) - 1 else total_lines + 1
        node.line_end = max(node.line_start, next_start - 1)


def parse_cn_child_heading(lines: list[str], start_index: int, end_line: int) -> tuple[int, str, int] | None:
    if start_index + 1 > end_line:
        return None
    first = lines[start_index].strip()
    if not first:
        return None
    if PAGE_HEADER_PATTERN.match(first):
        return None
    if "|" in first or len(first) > 80:
        return None

    match = CN_CHILD_HEADING_PATTERN.match(first)
    if match:
        return start_index + 1, first, 1
    if re.match(r"^\d+\.\d+\s+\S+", first):
        return start_index + 1, first, 1

    if not re.match(r"^[一二三四五六七八九十百]+、", first):
        return None

    pieces: list[str] = []
    max_index = min(len(lines), start_index + 3, end_line)
    for index in range(start_index, max_index):
        piece = lines[index].strip()
        if not piece:
            if pieces:
                break
            continue
        if PAGE_HEADER_PATTERN.match(piece) or "|" in piece:
            break
        if index > start_index and len(piece) > 24:
            break
        pieces.append(piece)
        joined = "".join(pieces)
        if len(joined) > 80:
            break
        if CN_CHILD_HEADING_PATTERN.match(joined):
            return start_index + 1, joined, index - start_index + 1

    return None


def extract_chapter_children(parent: LocatedNode, lines: list[str]) -> list[ChapterNode]:
    children: list[ChapterNode] = []
    consumed_until = -1
    child_index = 1

    for index in range(parent.line_start, parent.line_end):
        zero_based = index - 1
        if zero_based <= consumed_until:
            continue
        parsed = parse_cn_child_heading(lines, zero_based, parent.line_end)
        if not parsed:
            continue
        line_start, title, consumed_lines = parsed
        if line_start <= parent.line_start:
            continue
        children.append(
            ChapterNode(
                chapter_id=f"{parent.chapter_id}_item_{child_index:02d}",
                title=title,
                line_start=line_start,
                line_end=0,
            )
        )
        child_index += 1
        consumed_until = zero_based + consumed_lines - 1

    for index, child in enumerate(children):
        next_start = children[index + 1].line_start if index < len(children) - 1 else parent.line_end + 1
        child.line_end = max(child.line_start, next_start - 1)

    return children


def locate_note_children(
    lines: list[str], notes_start: int, search_end: int
) -> tuple[list[ChapterNode], int]:
    stop_line = search_end
    seen_titles: set[str] = set()
    used_ids: set[str] = set()
    candidate_rows: list[tuple[int, str, str, str, str]] = []
    first_notes_line = lines[notes_start - 1].strip() if notes_start <= len(lines) else ""
    notes_peer_match = re.match(
        r"^([一二三四五六七八九十百]+)(?:、|\s)",
        first_notes_line,
    )
    notes_peer_level = (
        chinese_numeral_to_int(notes_peer_match.group(1))
        if notes_peer_match
        else None
    )

    for index in range(notes_start + 1, min(len(lines), search_end) + 1):
        stripped = lines[index - 1].strip()
        if not stripped:
            continue
        if line_looks_like_peer_heading(stripped):
            stop_line = index - 1
            break
        if notes_peer_level is not None:
            peer_match = re.match(
                r"^([一二三四五六七八九十百]+)(?:、|\s)",
                stripped,
            )
            if peer_match:
                peer_level = chinese_numeral_to_int(peer_match.group(1))
                if peer_level is not None and peer_level > notes_peer_level:
                    stop_line = index - 1
                    break
        parsed = parse_note_item_heading(stripped)
        if not parsed:
            continue
        style = note_heading_style(stripped)
        if style is None:
            continue
        item_no, normalized_title, display_title = parsed
        candidate_rows.append((index, item_no, normalized_title, display_title, style))

    style_counts: dict[str, int] = {}
    for row in candidate_rows:
        style_counts[row[4]] = style_counts.get(row[4], 0) + 1
    preferred_style = ""
    for style in ("numbered", "decimal", "paren_arabic", "paren_chinese"):
        if style_counts.get(style, 0) >= 2:
            preferred_style = style
            break
    if not preferred_style and candidate_rows:
        preferred_style = candidate_rows[0][4]

    children: list[ChapterNode] = []
    for index, item_no, normalized_title, display_title, style in candidate_rows:
        if style != preferred_style:
            continue
        if children and children[-1].line_start == index:
            continue
        title_key = normalize(normalized_title)
        if title_key in seen_titles:
            continue
        seen_titles.add(title_key)
        chapter_id = f"financial_report_notes_item_{item_no}"
        if chapter_id in used_ids:
            chapter_id = f"financial_report_notes_item_{item_no}_L{index}"
        used_ids.add(chapter_id)
        children.append(
            ChapterNode(
                chapter_id=chapter_id,
                title=display_title,
                line_start=index,
                line_end=0,
            )
        )

    parent_end = max(notes_start, stop_line)
    for idx, child in enumerate(children):
        next_start = children[idx + 1].line_start if idx < len(children) - 1 else parent_end + 1
        child.line_end = max(child.line_start, next_start - 1)

    return children, parent_end


def locate_financial_report_nodes(
    lines: list[str],
    toc_start: int,
    toc_end: int,
    finance_entry: dict | None,
    report_type: str | None = None,
) -> tuple[list[LocatedNode], list[str]]:
    if finance_entry is None:
        return [], ["financial_report"]

    finance_aliases = top_level_aliases(finance_entry)
    finance_root = locate_node(
        lines,
        chapter_id="financial_report_root",
        aliases=finance_aliases,
        toc_start=toc_start,
        toc_end=toc_end,
    )
    if finance_root is None:
        return [], ["financial_report"]

    located: list[LocatedNode] = []
    missing: list[str] = []
    for spec in financial_report_specs(report_type):
        aliases = list(spec["aliases"])
        if spec["chapter_id"] == "financial_report_notes":
            preferred = [
                alias
                for alias in aliases
                if "项目附注" in alias or "项目注释" in alias
            ]
            if preferred:
                aliases = preferred
        found = locate_node(
            lines,
            chapter_id=spec["chapter_id"],
            aliases=aliases,
            toc_start=toc_start,
            toc_end=toc_end,
            search_start=finance_root.line_start,
            search_end=len(lines),
        )
        if found is None and aliases != list(spec["aliases"]):
            found = locate_node(
                lines,
                chapter_id=spec["chapter_id"],
                aliases=spec["aliases"],
                toc_start=toc_start,
                toc_end=toc_end,
                search_start=finance_root.line_start,
                search_end=len(lines),
            )
        if found is None:
            missing.append(spec["chapter_id"])
            continue
        # Evidence titles locate the node; output uses the canonical alias.
        found.title = f"财务报告-{spec['aliases'][0]}"
        located.append(found)

    return located, missing


def find_page_line_window(lines: list[str], page_1based: int) -> tuple[int, int] | None:
    """Return 1-based [start, end) line window for `## Page N`, if present."""
    if page_1based < 1:
        return None
    start: int | None = None
    end = len(lines) + 1
    for index, raw in enumerate(lines, start=1):
        match = PAGE_HEADER_PATTERN.match(raw.strip())
        if not match:
            continue
        page_no = int(match.group(1))
        if page_no == page_1based and start is None:
            start = index
        elif start is not None and page_no > page_1based:
            end = index
            break
    if start is None:
        return None
    return start, end


def clean_bookmark_title(title: str) -> str:
    text = (title or "").replace("\u3000", " ").strip()
    text = _BOOKMARK_NOISE.sub("", text)
    text = _BOOKMARK_CHECKBOX.sub("", text)
    text = re.sub(r"\s+", " ", text).strip(" .-–—\t")
    return text


def split_section_title(title: str) -> tuple[str, str]:
    """Return (第X节/第X章 prefix or '', name)."""
    match = SECTION_PREFIX_PATTERN.match(title.strip())
    if not match:
        return "", title.strip()
    return match.group(1), (match.group(2) or "").strip()


def match_financial_spec(title: str) -> dict | None:
    core = normalize(strip_heading_prefix(title))
    if not core:
        return None
    for spec in FINANCIAL_REPORT_SPECS:
        for alias in spec["aliases"]:
            alias_norm = normalize(alias)
            if core == alias_norm or core.startswith(alias_norm) or alias_norm in core:
                return spec
    return None


def is_expandable_profile_or_mda(title: str, chapter_role: str | None = None) -> bool:
    if chapter_role in {"profile", "mda"}:
        return True
    return chapter_role_for_title(title) in {"profile", "mda"}


def semantic_key_for_chapter(chapter: dict) -> str:
    """Stable merge key across outline / MD-fallback indexes."""
    chapter_id = str(chapter.get("chapter_id") or "")
    if chapter_id.startswith("financial_report_"):
        # Drop notes item suffixes; top-level financial ids are stable.
        if chapter_id.startswith("financial_report_notes_item_"):
            return chapter_id
        return chapter_id

    title = strip_heading_prefix(str(chapter.get("title") or ""))
    normalized = normalize(title)
    keyword_keys = [
        ("管理层讨论与分析", "mda"),
        ("主要财务指标", "profile"),
        ("公司简介", "profile"),
        ("重要事项", "material"),
        ("重大事项", "material"),
        ("股份变动", "shareholders"),
        ("股东情况", "shareholders"),
        ("债券相关", "bonds"),
        ("优先股", "preferred"),
        ("环境和社会", "esg"),
        ("公司治理", "governance"),
        ("重要提示", "notice"),
        ("释义", "definitions"),
        ("目录", "toc"),
    ]
    for keyword, key in keyword_keys:
        if normalize(keyword) in normalized:
            return key
    return f"title:{normalized}" if normalized else f"id:{chapter_id}"


def fix_top_level_ranges(chapters: list[dict], total_lines: int | None = None) -> list[dict]:
    """Sort by line_start and make ranges contiguous / non-overlapping."""
    cleaned = [ch for ch in chapters if isinstance(ch, dict)]
    cleaned.sort(key=lambda item: int(item.get("line_start") or 0))
    boundary_chapters = [chapter for chapter in cleaned if not chapter.get("contained_in")]
    by_id = {str(chapter.get("chapter_id")): chapter for chapter in cleaned}
    for index, chapter in enumerate(boundary_chapters):
        chapter.pop("priority", None)
        chapter.pop("reason", None)
        line_start = int(chapter.get("line_start") or 0)
        if index < len(boundary_chapters) - 1:
            next_start = int(boundary_chapters[index + 1].get("line_start") or line_start)
            chapter["line_end"] = max(line_start, next_start - 1)
        elif total_lines is not None:
            chapter["line_end"] = max(line_start, total_lines)
        else:
            chapter["line_end"] = max(line_start, int(chapter.get("line_end") or line_start))

    for chapter in cleaned:
        contained_in = chapter.get("contained_in")
        if contained_in:
            parent = by_id.get(str(contained_in))
            if parent is not None:
                line_start = int(chapter.get("line_start") or 0)
                chapter["line_end"] = max(
                    line_start,
                    min(
                        int(chapter.get("line_end") or line_start),
                        int(parent.get("line_end") or line_start),
                    ),
                )

        children = chapter.get("children") or []
        if not isinstance(children, list):
            continue
        parent_end = int(chapter["line_end"])
        kept: list[dict] = []
        for child in children:
            if not isinstance(child, dict):
                continue
            child.pop("priority", None)
            child.pop("reason", None)
            child_start = int(child.get("line_start") or 0)
            child_end = int(child.get("line_end") or child_start)
            if child_start < line_start or child_start > parent_end:
                continue
            child["line_end"] = min(max(child_start, child_end), parent_end)
            kept.append(child)
        kept.sort(key=lambda item: int(item.get("line_start") or 0))
        for child_index, child in enumerate(kept):
            child_start = int(child.get("line_start") or 0)
            if child_index < len(kept) - 1:
                next_start = int(kept[child_index + 1].get("line_start") or child_start)
                child["line_end"] = max(child_start, next_start - 1)
            else:
                child["line_end"] = max(child_start, min(int(child.get("line_end") or child_start), parent_end))
        if kept:
            chapter["children"] = kept
        elif "children" in chapter:
            chapter.pop("children", None)
    return cleaned
