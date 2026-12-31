#!/usr/bin/env python3
"""索引驱动的年报章节定位器（只读）。

把「要找什么」翻译成「读哪几行」：一级章节 → 二级小节 → 附注科目 → 行号。
只读 `.sections.json` 与同 stem 的 `.md`，不写文件、不改索引。

子命令
    outline   列出顶层章节地图
    children  列出指定章节的二级节点
    find      按项目名命中章节，返回路径/行号/校验/分段
    at-line   反查某一行属于哪些章节
    scan      在指定行区间内搜索标题或关键词（仅校验失败时用）
    resolve   由股票代码/年份找候选索引与正文
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

CHUNK_MAX = 400
SIBLING_LIMIT = 60
TITLE_MAX_LEN = 40

try:  # Windows 控制台编码兜底
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")  # type: ignore[attr-defined]
    sys.stderr.reconfigure(encoding="utf-8", newline="\n")  # type: ignore[attr-defined]
except Exception:  # pragma: no cover
    pass


FIN_IDS = (
    "financial_report_audit_report",
    "financial_report_consolidated_balance_sheet",
    "financial_report_consolidated_income_statement",
    "financial_report_consolidated_cash_flow_statement",
    "financial_report_accounting_policy",
    "financial_report_notes",
)

FIN_ALIASES: dict[str, list[str]] = {
    "financial_report_audit_report": ["审计报告", "审计意见", "标准无保留意见"],
    "financial_report_consolidated_balance_sheet": ["合并资产负债表", "资产负债表"],
    "financial_report_consolidated_income_statement": ["合并利润表", "利润表"],
    "financial_report_consolidated_cash_flow_statement": [
        "合并现金流量表",
        "现金流量表",
        "现金流表",
    ],
    "financial_report_accounting_policy": [
        "重要会计政策及会计估计",
        "重要会计政策和会计估计",
        "会计政策",
        "会计估计",
    ],
    "financial_report_notes": [
        "合并财务报表项目注释",
        "合并财务报表主要项目注释",
        "合并财务报表附注",
        "合并报表附注",
        "财务报表附注",
        "项目注释",
        "附注",
    ],
}

# 顶层财务报告条目的最小行数：区间明显过短即视为标题未捕获
MIN_LINES: dict[str, int] = {
    "financial_report_audit_report": 20,
    "financial_report_consolidated_balance_sheet": 20,
    "financial_report_consolidated_income_statement": 20,
    "financial_report_consolidated_cash_flow_statement": 20,
    "financial_report_accounting_policy": 40,
    "financial_report_notes": 60,
}

PUNCT_TABLE = str.maketrans(
    "",
    "",
    " \t\r\n　-—_()（）[]【】{}《》<>:：;；,.，。!?！？'\"“”‘’|/\\·•…",
)
SENTENCE_PUNCT = "，。；：,;"
CONT_PATTERN = re.compile(r"[\s\-—–－]*[（(]?续[）)]?\s*$")
PREFIX_RULES = (
    re.compile(r"^财务报告-"),
    re.compile(r"^第[一二三四五六七八九十]+节\s*"),
    re.compile(r"^[一二三四五六七八九十百]+、\s*"),
    re.compile(r"^\d+、\s*"),
    re.compile(r"^[（(][一二三四五六七八九十百零〇\d]+[）)]\s*"),
)
PARENT_COMPANY_MARK = "母公司"


# ---------------------------------------------------------------- 基础工具


def norm(text: str) -> str:
    return (text or "").translate(PUNCT_TABLE)


def strip_prefix(title: str) -> str:
    """剥离 财务报告- / 第X节 / 一、 / 3、 / （五） 等前缀。"""
    text = (title or "").strip()
    changed = True
    while changed:
        changed = False
        for rule in PREFIX_RULES:
            new = rule.sub("", text).strip()
            if new != text:
                text, changed = new, True
    return text


def is_continuation(title: str) -> bool:
    text = (title or "").strip()
    return len(text) > 2 and bool(CONT_PATTERN.search(text))


def continuation_base(title: str) -> str:
    return CONT_PATTERN.sub("", (title or "").strip()).strip(" -—–－")


def display_path(path: Path) -> str:
    try:
        return path.resolve().relative_to(Path.cwd().resolve()).as_posix()
    except Exception:
        return path.as_posix()


def truncate(text: str, limit: int = 70) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


# ---------------------------------------------------------------- 数据结构


@dataclass
class Node:
    chapter_id: str
    title: str
    line_start: int
    line_end: int
    depth: int = 0
    parent: "Node | None" = None
    children: list["Node"] = field(default_factory=list)
    conts: list["Node"] = field(default_factory=list)
    cont_of: "Node | None" = None

    @property
    def total_lines(self) -> int:
        return max(0, self.line_end - self.line_start + 1)

    @property
    def core(self) -> str:
        return strip_prefix(self.title)

    def path_titles(self) -> list[str]:
        chain: list[str] = []
        node: Node | None = self
        while node is not None:
            chain.append(node.title)
            node = node.parent
        return list(reversed(chain))

    def path_text(self) -> str:
        return " > ".join(self.path_titles())

    def siblings(self) -> list["Node"]:
        if self.parent is None:
            return []
        return self.parent.children


@dataclass
class IndexBundle:
    path: Path
    md_path: Path | None
    data: dict
    roots: list[Node]
    flat: list[Node]
    md_lines: list[str] | None = None
    md_error: str = ""

    def ensure_md(self) -> list[str]:
        if self.md_lines is not None:
            return self.md_lines
        if self.md_path is None or not self.md_path.exists():
            self.md_error = self.md_error or "找不到同 stem 的 Markdown"
            self.md_lines = []
            return self.md_lines
        try:
            self.md_lines = self.md_path.read_text(
                encoding="utf-8", errors="replace"
            ).splitlines()
        except OSError as exc:  # pragma: no cover
            self.md_error = f"读取 Markdown 失败: {exc}"
            self.md_lines = []
        return self.md_lines


def _int(value: object, default: int = 0) -> int:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _build_nodes(raw_nodes: list, depth: int, parent: Node | None) -> list[Node]:
    nodes: list[Node] = []
    for item in raw_nodes or []:
        if not isinstance(item, dict):
            continue
        node = Node(
            chapter_id=str(item.get("chapter_id") or "<unknown>"),
            title=str(item.get("title") or "").strip(),
            line_start=_int(item.get("line_start")),
            line_end=_int(item.get("line_end")),
            depth=depth,
            parent=parent,
        )
        node.children = _build_nodes(item.get("children") or [], depth + 1, node)
        nodes.append(node)
    return nodes


def _link_continuations(nodes: list[Node]) -> None:
    """把同一父节点下 `xxx - 续` 挂到主节点上，避免被当成独立命中。"""
    for node in nodes:
        if node.children:
            _link_continuations(node.children)

    bases: dict[str, Node] = {}
    for node in nodes:
        if is_continuation(node.title):
            continue
        bases.setdefault(norm(node.core), node)

    for node in nodes:
        if not is_continuation(node.title):
            continue
        base = bases.get(norm(strip_prefix(continuation_base(node.title))))
        if base is not None and base is not node:
            base.conts.append(node)
            node.cont_of = base


def load_index(path: Path) -> IndexBundle:
    if not path.exists():
        raise SystemExit(f"索引不存在: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SystemExit(f"索引不是合法 JSON: {path}: {exc}") from exc

    roots = _build_nodes(data.get("chapters") or [], 0, None)
    _link_continuations(roots)

    flat: list[Node] = []

    def walk(nodes: list[Node]) -> None:
        for node in nodes:
            flat.append(node)
            walk(node.children)

    walk(roots)

    md_path = path.with_name(path.name[: -len(".sections.json")] + ".md")
    if not md_path.exists():
        report_file = str(data.get("report_file") or "").strip()
        if report_file:
            candidate = Path(report_file.replace("\\", "/"))
            if not candidate.is_absolute():
                candidate = Path.cwd() / candidate
            if candidate.exists():
                md_path = candidate

    return IndexBundle(path=path, md_path=md_path, data=data, roots=roots, flat=flat)


# ---------------------------------------------------------------- 校验


def heading_aliases(node: Node) -> list[str]:
    if node.chapter_id in FIN_ALIASES:
        return FIN_ALIASES[node.chapter_id]
    core = node.core
    return [core] if core else [node.title]


def title_equals(text: str, node: Node) -> bool:
    """行文本与索引标题（或财务报告章节官方别名）逐字相等时直接判为标题。

    真实年报里大量小节标题自带逗号/冒号或超过 40 字，例如
    「七、公司因不适用准则规定或国家秘密、商业秘密等特殊原因，未按准则披露的情况和原因说明」，
    只靠长度与标点启发式会把正确节点误判成正文残句。
    这里只比对完整标题与官方别名，**不比对 node.core**：
    索引标题本身是正文残句时（如 000858/2024 合并利润表），core 恰等于首行，比对 core 会掩盖缺陷。
    """
    text_norm = norm(text)
    if not text_norm:
        return False
    if text_norm == norm(node.title):
        return True
    if node.chapter_id in FIN_ALIASES:
        return any(text_norm == norm(alias) for alias in FIN_ALIASES[node.chapter_id])
    return False


def looks_like_heading(line: str, aliases: list[str]) -> tuple[bool, str]:
    text = (line or "").strip()
    if not text:
        return False, "空行"
    if text.startswith("|"):
        return False, "表格行"
    if text.lower().startswith("## page"):
        return False, "页眉"
    if re.fullmatch(r"[\d.]+", text):
        return False, "页码/数字行"
    if len(text) > TITLE_MAX_LEN:
        return False, f"长度 {len(text)} 超过 {TITLE_MAX_LEN}，像正文"
    if any(ch in text for ch in SENTENCE_PUNCT):
        return False, "含句读标点，像正文"
    normalized = norm(text)
    for alias in aliases:
        alias_norm = norm(alias)
        if alias_norm and alias_norm in normalized:
            return True, ""
    return False, "不含目标标题关键词"


def verify_node(bundle: IndexBundle, node: Node) -> dict:
    lines = bundle.ensure_md()
    info: dict = {
        "ok": False,
        "reasons": [],
        "heading": "",
        "exact": False,
        "preview": [],
        "min_lines": MIN_LINES.get(node.chapter_id, 0),
    }
    reasons: list[str] = info["reasons"]

    if node.line_start < 1:
        reasons.append("line_start < 1")
    if node.line_end < node.line_start:
        reasons.append("line_end 小于 line_start")
    if lines:
        if node.line_end > len(lines):
            reasons.append(f"line_end {node.line_end} 超出 Markdown 总行数 {len(lines)}")

    if lines and 1 <= node.line_start <= len(lines):
        start = node.line_start - 1
        probe = lines[start : start + 4]
        first_text = ""
        heading_text = ""
        for offset, raw in enumerate(probe):
            text = (raw or "").strip()
            if not text:
                continue
            if not first_text:
                first_text = text
            if title_equals(text, node):
                heading_text = text
                info["exact"] = True
                break
            ok, _ = looks_like_heading(text, heading_aliases(node))
            if ok:
                heading_text = text
                break
            if offset >= 1:
                break

        info["heading"] = heading_text
        info["preview"] = [
            f"L{node.line_start + i} {truncate(raw)}" for i, raw in enumerate(probe[:2])
        ]

        if heading_text:
            pass
        else:
            ok, why = looks_like_heading(first_text, heading_aliases(node))
            reasons.append(f"L{node.line_start} 不是目标标题（{why}）: {truncate(first_text)}")

    else:
        reasons.append("Markdown 不可读")
        info["preview"] = []

    min_lines = info["min_lines"]
    if min_lines and node.total_lines < min_lines:
        reasons.append(f"区间仅 {node.total_lines} 行，少于该章节下限 {min_lines} 行")

    info["ok"] = not reasons
    return info


def siblings_for(bundle: IndexBundle, node: Node) -> list[Node]:
    if node.depth == 0:
        return bundle.roots
    if node.parent is not None:
        return node.parent.children
    return []


def sibling_window(bundle: IndexBundle, node: Node) -> tuple[list[Node], bool]:
    siblings = siblings_for(bundle, node)
    if node.depth == 0 or len(siblings) <= SIBLING_LIMIT:
        return siblings, False
    try:
        pos = siblings.index(node)
    except ValueError:
        return siblings[:SIBLING_LIMIT], True
    half = SIBLING_LIMIT // 2
    start = max(0, pos - half)
    return siblings[start : start + SIBLING_LIMIT], True


def suspect_ranges(bundle: IndexBundle, node: Node) -> list[Node]:
    siblings = siblings_for(bundle, node)
    try:
        pos = siblings.index(node)
    except ValueError:
        return []
    out: list[Node] = []
    for back in (1, 2):
        if pos - back >= 0:
            out.append(siblings[pos - back])
    return out


# ---------------------------------------------------------------- 输出格式化


def chunks_for(node: Node) -> list[tuple[int, int]]:
    parts: list[tuple[int, int]] = []
    current = node.line_start
    while current <= node.line_end:
        end = min(current + CHUNK_MAX - 1, node.line_end)
        parts.append((current, end))
        current = end + 1
    return parts or [(node.line_start, node.line_end)]


def node_line(node: Node, marker: str = "-") -> str:
    extra = f" children={len(node.children)}" if node.children else ""
    return (
        f"{marker} [{node.chapter_id}] {node.title} | "
        f"L{node.line_start}-{node.line_end} | {node.total_lines} 行{extra}"
    )


def print_header(bundle: IndexBundle) -> None:
    data = bundle.data
    md_text = (
        f"{display_path(bundle.md_path)}（{len(bundle.ensure_md())} 行）"
        if bundle.md_path and bundle.md_path.exists()
        else f"缺失（{bundle.md_error or '未找到同 stem 的 .md'}）"
    )
    print(f"INDEX: {display_path(bundle.path)}")
    print(f"MD:    {md_text}")
    print(
        "REPORT: "
        f"company={data.get('company') or '?'} | ticker={data.get('ticker') or '?'} | "
        f"year={data.get('year') or '?'} | index_version={data.get('index_version') or '?'}"
    )


def print_warnings(bundle: IndexBundle) -> None:
    present = {node.chapter_id for node in bundle.flat}
    missing = [cid for cid in FIN_IDS if cid not in present]
    if missing:
        print("WARN 索引缺少财务报告章节: " + ", ".join(missing))
        print("WARN 这些章节无法定位；重跑 annual-report-prepare 的补缺与校验，不要在正文里猜行号")
    if not bundle.md_path or not bundle.md_path.exists():
        print("WARN 找不到与索引同 stem 的 Markdown，校验与 scan 不可用")


def print_verify(bundle: IndexBundle, node: Node, indent: str = "  ") -> None:
    info = verify_node(bundle, node)
    if info["ok"]:
        heading = info["heading"] or node.title
        print(f"{indent}verify: ok（L{node.line_start} 标题 \"{truncate(heading, 50)}\"）")
        return

    print(f"{indent}verify: fail（{'；'.join(info['reasons'])}）")
    if info["preview"]:
        print(f"{indent}preview:")
        for line in info["preview"]:
            print(f"{indent}  {line}")

    siblings, truncated = sibling_window(bundle, node)
    sibling_name = "顶层章节" if node.depth == 0 else f"{node.parent.title if node.parent else '?'} 的二级节点"
    print(f"{indent}siblings（{sibling_name}，共 {len(siblings_for(bundle, node))} 个）:")
    for sibling in siblings:
        mark = "*" if sibling is node else "-"
        print(f"{indent}  {node_line(sibling, mark)}")
    if truncated:
        print(f"{indent}  …（仅显示邻近 {len(siblings)} 个，其余略）")

    suspects = suspect_ranges(bundle, node)
    if suspects:
        print(f"{indent}suspect:（标题漏捕获时，正文通常并入前一个同级节点）")
        for suspect in suspects:
            print(f"{indent}  L{suspect.line_start}-{suspect.line_end} [{suspect.chapter_id}] {suspect.title}")
        scan_query = (FIN_ALIASES.get(node.chapter_id) or [node.core or node.title])[0]
        for suspect in suspects:
            print(
                f"{indent}hint: scan --index <index> --range {suspect.line_start}-{suspect.line_end} "
                f"--query {scan_query}"
            )
    print(f"{indent}hint: 索引失准，不要直接用该行号硬读；先 scan 再按正文行号读取")
    print(
        f"{indent}hint: 标题关键词无命中时，改用该表首行科目名（「营业总收入」「资产总计」"
        "「经营活动产生的现金流量净额」）在同一区间 scan，命中行号即正文起点"
    )


# ---------------------------------------------------------------- 子命令


def iter_without_cont(bundle: IndexBundle) -> list[Node]:
    return [node for node in bundle.flat if node.cont_of is None]


def chapter_candidates(bundle: IndexBundle, spec: str) -> list[Node]:
    key = (spec or "").strip()
    if not key:
        return []
    key_norm = norm(key)
    scored: list[tuple[int, Node]] = []
    for node in bundle.flat:
        score = 0
        if key == node.chapter_id:
            score = 120
        elif norm(node.chapter_id) == key_norm:
            score = 110
        else:
            core_norm = norm(node.core)
            title_norm = norm(node.title)
            if core_norm and core_norm == key_norm:
                score = 100
            elif title_norm and title_norm == key_norm:
                score = 95
            elif core_norm and core_norm.startswith(key_norm):
                score = 80
            elif key_norm and key_norm in core_norm:
                score = 60
            elif key_norm and key_norm in title_norm:
                score = 50
        if score:
            scored.append((score, node))
    scored.sort(key=lambda item: (-item[0], item[1].depth, item[1].line_start))
    return [node for _, node in scored]


def cmd_outline(args: argparse.Namespace) -> int:
    bundle = load_index(Path(args.index))
    if args.json:
        payload = {
            "index": display_path(bundle.path),
            "report": {
                key: bundle.data.get(key)
                for key in ("company", "ticker", "year", "index_version")
            },
            "chapters": [
                {
                    "chapter_id": node.chapter_id,
                    "title": node.title,
                    "line_start": node.line_start,
                    "line_end": node.line_end,
                    "children": len(node.children),
                }
                for node in bundle.roots
            ],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print_header(bundle)
    print(f"CHAPTERS {len(bundle.roots)}")
    print()
    for node in bundle.roots:
        print(node_line(node))
    print()
    print_warnings(bundle)
    return 0


def cmd_children(args: argparse.Namespace) -> int:
    bundle = load_index(Path(args.index))
    candidates = chapter_candidates(bundle, args.chapter)
    if not candidates:
        print_header(bundle)
        print(f"NOT_FOUND 索引里没有匹配 \"{args.chapter}\" 的章节")
        print("可用顶层章节:")
        for node in bundle.roots:
            print(node_line(node))
        print("hint: 先用 outline 确认章节标题，再用 --chapter 传 id 或标题片段")
        return 0

    node = candidates[0]
    if len(candidates) > 1:
        print(f"AMBIGUOUS 命中 {len(candidates)} 个章节，取第一个；其余候选:")
        for extra in candidates[1:5]:
            print(node_line(extra, "?"))

    if args.json:
        payload = {
            "chapter": {
                "chapter_id": node.chapter_id,
                "title": node.title,
                "line_start": node.line_start,
                "line_end": node.line_end,
            },
            "children": [
                {
                    "chapter_id": child.chapter_id,
                    "title": child.title,
                    "line_start": child.line_start,
                    "line_end": child.line_end,
                    "continuation": is_continuation(child.title),
                }
                for child in node.children
            ],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print_header(bundle)
    print(f"CHAPTER [{node.chapter_id}] {node.title} | L{node.line_start}-{node.line_end} | {node.total_lines} 行")
    print_verify(bundle, node)

    if not node.children:
        print("CHILDREN 0（该章节没有二级节点，直接按 chapter 行号读取）")
        return 0

    print(f"CHILDREN {len(node.children)}")
    for child in node.children:
        mark = "+" if child.cont_of is not None else ("?" if is_continuation(child.title) else "-")
        print(node_line(child, mark))
    print("hint: 标题前的 + 表示已挂到主项的 `- 续` 续节，读主项时一并读；? 表示无主项的续节，按需确认")
    return 0


def score_title_match(node: Node, query: str) -> tuple[int, str]:
    query_norm = norm(query)
    if not query_norm:
        return 0, ""
    core_norm = norm(node.core)
    title_norm = norm(node.title)

    score = 0
    kind = ""
    if core_norm and core_norm == query_norm:
        score, kind = 95, "exact"
    elif title_norm == query_norm:
        score, kind = 92, "exact"
    elif core_norm.startswith(query_norm):
        score, kind = 80, "prefix"
    elif query_norm in core_norm:
        score, kind = 62, "substring"
    elif query_norm in title_norm:
        score, kind = 50, "substring"

    if score and node.chapter_id in FIN_ALIASES:
        for alias in FIN_ALIASES[node.chapter_id]:
            alias_norm = norm(alias)
            if alias_norm == query_norm:
                score = max(score, 120)
                kind = "chapter_id_alias"
                break
            if query_norm and query_norm in alias_norm:
                score = max(score, 100)
                kind = kind or "chapter_id_alias"
                break
    return score, kind


def under_filter(bundle: IndexBundle, scope: Node, under: str) -> bool:
    if not under:
        return True
    key_norm = norm(under)
    if key_norm in (norm(scope.chapter_id),):
        return True
    node: Node | None = scope
    while node is not None:
        if norm(under) in norm(node.title) or under == node.chapter_id:
            return True
        node = node.parent
    return key_norm in norm(scope.path_text())


def cmd_find(args: argparse.Namespace) -> int:
    bundle = load_index(Path(args.index))
    query = (args.query or "").strip()
    if not query:
        print("ERROR --query 不能为空", file=sys.stderr)
        return 2

    limit = 50 if args.all else max(1, args.limit)
    matches: list[tuple[int, str, Node]] = []
    excluded_parent = 0

    for node in iter_without_cont(bundle):
        title = node.title
        if not args.include_parent and PARENT_COMPANY_MARK in title:
            if query in title or query in node.core:
                excluded_parent += 1
            continue
        if not under_filter(bundle, node, args.under):
            continue
        if args.exclude and any(norm(item) in norm(title) for item in args.exclude):
            continue
        score, kind = score_title_match(node, query)
        if score:
            matches.append((score, kind, node))

    matches.sort(key=lambda item: (-item[0], item[2].depth, item[2].line_start))
    total_matches = len(matches)
    truncated = total_matches > limit
    matches = matches[:limit]

    if args.json:
        payload = {
            "query": query,
            "under": args.under or None,
            "excluded_parent_company": excluded_parent,
            "matches": [
                {
                    "chapter_id": node.chapter_id,
                    "path": node.path_text(),
                    "title": node.title,
                    "line_start": node.line_start,
                    "line_end": node.line_end,
                    "match": kind,
                    "score": score,
                    "verify": verify_node(bundle, node),
                    "chunks": chunks_for(node),
                    "continuations": [
                        {
                            "chapter_id": cont.chapter_id,
                            "title": cont.title,
                            "line_start": cont.line_start,
                            "line_end": cont.line_end,
                        }
                        for cont in node.conts
                    ],
                }
                for score, kind, node in matches
            ],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print_header(bundle)
    scope = f" under \"{args.under}\"" if args.under else ""
    print(f"FIND \"{query}\"{scope}")
    if not matches:
        print("MATCH 0")
        print("未命中。hint: 先用 outline / children 看候选标题，再换同义词重试（见 references/chapter-map.md）")
        key2 = query[:2]
        pool = [
            node
            for node in bundle.flat
            if node.cont_of is None
            and under_filter(bundle, node, args.under)
            and key2
            and key2 in node.title
        ]
        if pool:
            print(f"相近标题（含「{key2}」，共 {len(pool)} 个，取前 8）:")
            for node in pool[:8]:
                print(f"  {node_line(node)}")
        elif args.under:
            print(f"note: \"{args.under}\" 范围内没有相近标题；该科目可能本报告期无披露（先确认主表是否为空）")
        if excluded_parent:
            print(f"note: 已排除 {excluded_parent} 个母公司口径节点；确需母公司口径加 --include-parent")
        print_warnings(bundle)
        return 0

    print(f"MATCHES {len(matches)}{'（共 %d 条，已截断，--all 展开）' % total_matches if truncated else ''}")
    for rank, (score, kind, node) in enumerate(matches, start=1):
        tag = " (recommended)" if rank == 1 else ""
        print()
        print(f"MATCH {rank}{tag} match={kind} score={score}")
        print(f"  path: {node.path_text()}")
        print(f"  id: {node.chapter_id}")
        print(f"  lines: L{node.line_start}-{node.line_end}（{node.total_lines} 行）")
        chunks = chunks_for(node)
        chunk_text = " ".join(f"[{a}-{b}]" for a, b in chunks)
        print(f"  chunks: {len(chunks)} 段 {chunk_text}")
        if node.conts:
            for cont in node.conts:
                print(
                    f"  cont: [{cont.chapter_id}] {cont.title} L{cont.line_start}-{cont.line_end}"
                    f"（{cont.total_lines} 行，需一并读取）"
                )
        else:
            print("  cont: 无")
        print_verify(bundle, node)

    if excluded_parent:
        print()
        print(f"note: 已排除 {excluded_parent} 个母公司口径节点；确需母公司口径加 --include-parent")

    print()
    first = matches[0][2]
    if verify_node(bundle, first)["ok"]:
        print(
            "next: read_file(path=\"<同 stem 的 .md>\", start_line="
            f"{first.line_start}, max_lines={min(CHUNK_MAX, first.total_lines)})"
        )
    else:
        print(f"next: 不要直接读取 L{first.line_start}-{first.line_end}；先按 suspect 用 scan 定位真实标题行")
    print_warnings(bundle)
    return 0


def cmd_at_line(args: argparse.Namespace) -> int:
    bundle = load_index(Path(args.index))
    line = args.line
    hits = [node for node in bundle.flat if node.line_start <= line <= node.line_end]
    hits.sort(key=lambda node: (node.depth, node.line_start))

    if not hits:
        print(f"LINE {line} 不属于索引里的任何章节")
        if bundle.roots:
            nearest = min(bundle.roots, key=lambda node: abs(node.line_start - line))
            print(f"nearest: [{nearest.chapter_id}] {nearest.title} L{nearest.line_start}-{nearest.line_end}")
        print_warnings(bundle)
        return 0

    print(f"LINE {line} 属于:")
    for node in hits:
        indent = "  " * node.depth
        print(f"{indent}{node_line(node)}")
    top = hits[-1]
    print()
    print_verify(bundle, top)
    for node in hits:
        if node.conts:
            for cont in node.conts:
                coverage = "覆盖" if cont.line_start <= line <= cont.line_end else "未覆盖"
                print(f"cont: [{cont.chapter_id}] {cont.title} L{cont.line_start}-{cont.line_end}（{coverage}本行）")
    return 0


def parse_range(text: str) -> tuple[int, int]:
    match = re.fullmatch(r"\s*[Ll]?(\d+)\s*[-:~]\s*[Ll]?(\d+)\s*", text or "")
    if not match:
        raise ValueError(f"--range 需要 A-B 形式，收到: {text}")
    start, end = int(match.group(1)), int(match.group(2))
    if start > end:
        start, end = end, start
    return max(1, start), end


def cmd_scan(args: argparse.Namespace) -> int:
    bundle = load_index(Path(args.index))
    lines = bundle.ensure_md()
    if not lines:
        print(f"ERROR {bundle.md_error or 'Markdown 不可读'}", file=sys.stderr)
        return 2

    if args.line_range:
        try:
            start, end = parse_range(args.line_range)
        except ValueError as exc:
            print(f"ERROR {exc}", file=sys.stderr)
            return 2
    else:
        start, end = 1, len(lines)
    end = min(end, len(lines))

    query = (args.query or "").strip()
    if not query:
        print("ERROR --query 不能为空", file=sys.stderr)
        return 2
    query_norm = norm(query)

    hits: list[tuple[int, str, str]] = []
    for line_no in range(start, end + 1):
        raw = lines[line_no - 1]
        text = raw.strip()
        if not text:
            continue
        if query in text or (query_norm and query_norm in norm(text)):
            ok, _ = looks_like_heading(text, [query])
            hits.append((line_no, text, "H" if ok else " "))

    print(f"SCAN L{start}-L{end}（{end - start + 1} 行）query=\"{query}\"")
    print(f"MATCHES {len(hits)}（H = 像标题行）")
    for line_no, text, flag in hits[: args.max]:
        print(f"  {flag} L{line_no} {truncate(text, 90)}")
    if len(hits) > args.max:
        print(f"  …（还有 {len(hits) - args.max} 处，调大 --max）")
    if not hits:
        print("未命中。hint: 换更短的关键词（如只搜「利润表」），或扩大 --range")
        print(
            "hint: 若该标题在建 Markdown 时已丢失，改用目标表首行科目名"
            "（「营业总收入」「资产总计」「经营活动产生的现金流量净额」）在区间内 scan"
        )
    elif not any(flag == "H" for _, _, flag in hits):
        print(
            "note: 只命中正文句子，没有独立标题行 → 该标题在建 Markdown 时已丢失。"
            "改用目标表首行科目名（如「营业总收入」「资产总计」「经营活动产生的现金流量净额」）"
            "在可疑区间再 scan 一次，命中的行号即为正文起点；仍无命中再报索引缺陷"
        )
    return 0


def cmd_resolve(args: argparse.Namespace) -> int:
    md_root = Path(args.md_root)
    code = (args.code or "").strip()
    if not code:
        print("ERROR --code 不能为空", file=sys.stderr)
        return 2

    code_dir = md_root / code
    if not code_dir.exists():
        available = sorted(p.name for p in md_root.glob("*") if p.is_dir()) if md_root.exists() else []
        print(f"NO_MATCH {display_path(code_dir)} 不存在")
        if available:
            print("可用的 code 目录: " + ", ".join(available))
        return 0

    candidates = sorted(code_dir.glob("*.sections.json"))
    if args.stem:
        stem_key = args.stem[:-len(".sections.json")] if args.stem.endswith(".sections.json") else args.stem
        candidates = [p for p in candidates if p.name[: -len(".sections.json")] == stem_key]
    if args.year:
        candidates = [
            p for p in candidates if str(args.year) in p.name[: -len(".sections.json")]
        ]

    print(f"RESOLVE code={code}" + (f" year={args.year}" if args.year else "") + f" dir={display_path(code_dir)}")
    print(f"CANDIDATES {len(candidates)}")
    if not candidates:
        years = sorted(
            {
                match.group(0)
                for p in code_dir.glob("*.sections.json")
                for match in [re.search(r"20\d{2}", p.name)]
                if match
            }
        )
        print("NO_MATCH 没有匹配索引。hint: 用 annual-report-prepare 先准备该报告期")
        if years:
            print("该目录已有年份: " + ", ".join(years))
        md_only = sorted(
            p.name
            for p in code_dir.glob("*.md")
            if not p.with_name(p.name[: -len(".md")] + ".sections.json").exists()
        )
        if md_only:
            print("已有 Markdown 但缺索引: " + ", ".join(md_only[:5]))
        return 0

    for index_path in candidates:
        try:
            bundle = load_index(index_path)
        except SystemExit:
            continue
        md_ok = bool(bundle.md_path and bundle.md_path.exists())
        md_text = (
            f"{display_path(bundle.md_path)}（{len(bundle.ensure_md())} 行）"
            if md_ok and bundle.md_path
            else "缺失"
        )
        print()
        print(f"CANDIDATE {index_path.name}")
        print(f"  index: {display_path(index_path)}")
        print(f"  md:    {md_text}")
        print(
            "  report: "
            f"company={bundle.data.get('company') or '?'} | ticker={bundle.data.get('ticker') or '?'} | "
            f"year={bundle.data.get('year') or '?'} | index_version={bundle.data.get('index_version') or '?'}"
        )
        present = {node.chapter_id for node in bundle.flat}
        missing = [cid for cid in FIN_IDS if cid not in present]
        if missing:
            print("  warn: 缺少章节 " + ", ".join(missing))

    if len(candidates) > 1:
        print()
        print("note: 多个候选，先让用户确认；不要自己挑一个")
    return 0


# ---------------------------------------------------------------- 入口


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="索引驱动的年报章节定位器（只读）")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--index", required=True, help="*.sections.json 路径")
        p.add_argument("--json", action="store_true", help="输出 JSON")

    p_outline = sub.add_parser("outline", help="列出顶层章节")
    add_common(p_outline)
    p_outline.set_defaults(func=cmd_outline)

    p_children = sub.add_parser("children", help="列出指定章节的二级节点")
    add_common(p_children)
    p_children.add_argument("--chapter", required=True, help="chapter_id 或标题片段")
    p_children.set_defaults(func=cmd_children)

    p_find = sub.add_parser("find", help="按项目名命中章节")
    add_common(p_find)
    p_find.add_argument("--query", required=True, help="要查找的项目名")
    p_find.add_argument("--under", default="", help="限定在某章节内（id 或标题片段）")
    p_find.add_argument("--exclude", nargs="*", default=[], help="排除标题含这些词的节点")
    p_find.add_argument("--include-parent", action="store_true", help="纳入母公司口径节点")
    p_find.add_argument("--limit", type=int, default=5, help="最多返回条数，默认 5")
    p_find.add_argument("--all", action="store_true", help="展开全部候选")
    p_find.set_defaults(func=cmd_find)

    p_at = sub.add_parser("at-line", help="反查行号归属")
    add_common(p_at)
    p_at.add_argument("--line", type=int, required=True, help="行号（从 1 开始）")
    p_at.set_defaults(func=cmd_at_line)

    p_scan = sub.add_parser("scan", help="在行区间内搜索标题/关键词")
    add_common(p_scan)
    p_scan.add_argument("--range", dest="line_range", default="", help="A-B 行区间；省略则全篇")
    p_scan.add_argument("--query", required=True)
    p_scan.add_argument("--max", type=int, default=20)
    p_scan.set_defaults(func=cmd_scan)

    p_resolve = sub.add_parser("resolve", help="由代码/年份找候选索引")
    p_resolve.add_argument("--code", required=True)
    p_resolve.add_argument("--year", type=int, default=0)
    p_resolve.add_argument("--stem", default="")
    p_resolve.add_argument("--md-root", default="data/reports/md")
    p_resolve.set_defaults(func=cmd_resolve)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
