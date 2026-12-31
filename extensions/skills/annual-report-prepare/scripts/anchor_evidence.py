#!/usr/bin/env python3
"""Multi-source anchor evidence and Markdown candidate resolution."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import unicodedata
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from typing import Iterable

from index_common import (
    FINANCIAL_REPORT_SPECS,
    PAGE_HEADER_PATTERN,
    clean_bookmark_title,
    line_looks_like_heading,
    normalize,
    split_section_title,
    strip_heading_prefix,
)


TOC_SCAN_PAGES = 20
CONTEXT_LINES = 5
MAX_REVIEW_CANDIDATES = 8
MAX_REVIEW_CHARS = 12_000
AMBIGUITY_GAP = 8.0
MIN_CANDIDATE_SCORE = 45.0

_TOP_HEADING = re.compile(r"^\s*第[一二三四五六七八九十百零〇\d]+[章节]")
_CN_SUBHEADING = re.compile(r"^\s*[一二三四五六七八九十百零〇]+、")
_TOC_PAGE_NUMBER = re.compile(r"(?:\.{2,}|…{2,}|\s{2,})\s*\d+\s*$")
_SENTENCE_END = re.compile(r"[。；;！？!?]$")
_REFERENCE_WORDS = (
    "详见",
    "参见",
    "见附注",
    "项目注释（",
    "项目注释(",
    "根据",
    "因此",
    "由于",
)
_SOURCE_PRIORITY = {
    "manual": 0,
    "bookmark": 1,
    "toc_link": 2,
    "toc_text": 3,
    "pdf_body": 4,
    "pdf_signature": 5,
    "body": 6,
}


@dataclass(frozen=True)
class EvidenceNode:
    title: str
    page: int  # 0-based, or -1 when unknown
    y: float | None
    depth: int
    path: tuple[str, ...]
    source: str
    order: int = 0


@dataclass
class AnchorCandidate:
    line: int  # 1-based
    title: str
    matched_alias: str
    similarity: float
    score: float
    page: int | None
    sources: list[str] = field(default_factory=list)
    evidence_pages: list[int] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def candidate_id(self) -> str:
        return f"cand_L{self.line}"

    def audit_payload(self) -> dict:
        payload = {
            "candidate_id": self.candidate_id,
            "line": self.line,
            "title": self.title,
            "matched_alias": self.matched_alias,
            "similarity": round(self.similarity, 4),
            "score": round(self.score, 2),
            "sources": sorted(set(self.sources), key=lambda item: _SOURCE_PRIORITY.get(item, 99)),
        }
        if self.page is not None:
            payload["page"] = self.page + 1
        if self.evidence_pages:
            payload["evidence_pages"] = sorted({page + 1 for page in self.evidence_pages})
        if self.warnings:
            payload["warnings"] = self.warnings
        return payload


@dataclass
class AnchorResolution:
    chapter_id: str
    expected_title: str
    aliases: list[str]
    candidates: list[AnchorCandidate]
    ambiguous: bool = False
    selected: AnchorCandidate | None = None


def atomic_write_json(path: Path, payload: dict, *, pretty: bool = True) -> None:
    """Write JSON through a same-directory temporary file, then replace atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2 if pretty else None)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    except Exception:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def audit_path_for_output(output_path: Path) -> Path:
    name = output_path.name
    if name.endswith(".sections.json"):
        return output_path.with_name(name[: -len(".sections.json")] + ".sections.audit.json")
    return output_path.with_name(output_path.stem + ".sections.audit.json")


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _compact_heading(text: str) -> str:
    value = unicodedata.normalize("NFKC", clean_bookmark_title(text or ""))
    return re.sub(r"\s+", "", value)


@lru_cache(maxsize=100_000)
def heading_key(text: str) -> str:
    return normalize(_compact_heading(text))


@lru_cache(maxsize=100_000)
def semantic_heading_key(text: str) -> str:
    """Normalize a report heading after removing common numbering prefixes."""
    value = strip_heading_prefix(clean_bookmark_title(text or ""))
    value = re.sub(r"^20\d{2}\s*年(?:度)?\s*", "", value)
    value = re.sub(
        r"^[（(][一二三四五六七八九十百零〇\d]+[）)]\s*",
        "",
        value,
    )
    value = re.sub(r"^\d+(?:\.\d+)*[、.)）]\s*", "", value)
    return heading_key(value)


@lru_cache(maxsize=20_000)
def clean_heading_for_output(text: str) -> str:
    """Remove chapter/subchapter numbering while preserving the report wording."""
    value = strip_heading_prefix(clean_bookmark_title(text or ""))
    value = re.sub(
        r"^[（(][一二三四五六七八九十百零〇\d]+[）)]\s*",
        "",
        value,
    )
    value = re.sub(r"^\d+(?:\.\d+)*[、.)）]\s*", "", value)
    return value.strip()


@lru_cache(maxsize=200_000)
def title_similarity(left: str, right: str) -> float:
    a = semantic_heading_key(left)
    b = semantic_heading_key(right)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    shorter, longer = sorted((a, b), key=len)
    if len(shorter) >= 4 and longer.startswith(shorter):
        return 0.96
    return SequenceMatcher(None, a, b).ratio()


@lru_cache(maxsize=20_000)
def aliases_for_title(title: str) -> list[str]:
    from index_common import split_section_title

    prefix, name = split_section_title(title)
    aliases = [title]
    if prefix and name:
        aliases.extend([f"{prefix} {name}", f"{prefix}{name}", name])
    elif name:
        aliases.append(name)
    core = strip_heading_prefix(title)
    if core:
        aliases.append(core)

    result: list[str] = []
    seen: set[str] = set()
    for alias in aliases:
        key = heading_key(alias)
        if not key or key in seen:
            continue
        seen.add(key)
        result.append(alias.strip())
    return result


def build_page_index(lines: list[str]) -> tuple[dict[int, tuple[int, int]], list[int | None]]:
    """Return 1-based page windows and the page for each 1-based Markdown line."""
    ranges: dict[int, tuple[int, int]] = {}
    page_by_line: list[int | None] = [None] * len(lines)
    starts: list[tuple[int, int]] = []
    for index, raw in enumerate(lines, start=1):
        matched = PAGE_HEADER_PATTERN.match(raw.strip())
        if matched:
            starts.append((index, int(matched.group(1))))

    for offset, (start, page_no) in enumerate(starts):
        end = starts[offset + 1][0] if offset + 1 < len(starts) else len(lines) + 1
        ranges[page_no] = (start, end)
        for line_no in range(start, end):
            page_by_line[line_no - 1] = page_no - 1
    return ranges, page_by_line


def detect_pdf_toc_pages(doc) -> tuple[set[int], list[str], list[list[dict]]]:
    page_texts: list[str] = []
    links_by_page: list[list[dict]] = []
    toc_pages: set[int] = set()
    scan_count = min(doc.page_count, TOC_SCAN_PAGES)
    for page_index in range(scan_count):
        page = doc.load_page(page_index)
        text = page.get_text("text") or ""
        page_texts.append(text)
        links = list(page.get_links() or [])
        links_by_page.append(links)
        top_entries = sum(
            1
            for raw in text.splitlines()
            if _TOP_HEADING.match(clean_bookmark_title(_TOC_PAGE_NUMBER.sub("", raw)))
        )
        goto_links = sum(
            1
            for link in links
            if link.get("kind") == 1 and int(link.get("page") or -1) > page_index
        )
        if top_entries >= 2 or goto_links >= 2:
            toc_pages.add(page_index)
    return toc_pages, page_texts, links_by_page


def _looks_like_directory_title(title: str, *, allow_subheading: bool = True) -> bool:
    text = clean_bookmark_title(title)
    if not 2 <= len(text) <= 120:
        return False
    if _TOP_HEADING.match(text):
        return True
    if allow_subheading and _CN_SUBHEADING.match(text):
        return True
    return any(
        key in text
        for key in (
            "公司简介",
            "主要财务指标",
            "管理层讨论",
            "经营情况讨论",
            "公司治理",
            "重要事项",
            "股份变动",
            "财务报告",
            "财务报表",
            "审计报告",
            "审阅报告",
            "释义",
            "致股东",
        )
    )


def extract_pdf_evidence(doc) -> list[EvidenceNode]:
    """Extract bookmarks, TOC GOTO links and TOC text without reading body text."""
    import pymupdf

    nodes: list[EvidenceNode] = []
    stack: list[str] = []
    order = 0
    try:
        toc = doc.get_toc(simple=False) or []
    except Exception:
        toc = []
    for entry in toc:
        if not isinstance(entry, (list, tuple)) or len(entry) < 3:
            continue
        try:
            level = int(entry[0])
            page = int(entry[2])
        except (TypeError, ValueError):
            continue
        if level < 1 or page < 1:
            continue
        title = clean_bookmark_title(str(entry[1]))
        if not title:
            continue
        depth = level - 1
        stack = stack[:depth]
        stack.append(title)
        y: float | None = None
        if len(entry) > 3 and isinstance(entry[3], dict):
            destination = entry[3].get("to")
            if destination is not None:
                try:
                    y = float(destination[1])
                except (TypeError, ValueError, IndexError):
                    y = None
        nodes.append(
            EvidenceNode(
                title=title,
                page=page - 1,
                y=y,
                depth=depth,
                path=tuple(stack),
                source="bookmark",
                order=order,
            )
        )
        order += 1

    toc_pages, page_texts, links_by_page = detect_pdf_toc_pages(doc)
    for page_index in sorted(toc_pages):
        page = doc.load_page(page_index)
        for link in links_by_page[page_index]:
            if link.get("kind") != pymupdf.LINK_GOTO:
                continue
            target_page = int(link.get("page") or -1)
            if target_page <= page_index:
                continue
            try:
                rect = pymupdf.Rect(link.get("from"))
                title = clean_bookmark_title(page.get_textbox(rect))
            except Exception:
                continue
            title = clean_bookmark_title(_TOC_PAGE_NUMBER.sub("", title))
            if not _looks_like_directory_title(title):
                continue
            y = None
            destination = link.get("to")
            if destination is not None:
                try:
                    y = float(destination[1])
                except (TypeError, ValueError, IndexError):
                    y = None
            depth = 0 if _TOP_HEADING.match(title) or title.startswith("致股东") else 1
            nodes.append(
                EvidenceNode(
                    title=title,
                    page=target_page,
                    y=y,
                    depth=depth,
                    path=(title,),
                    source="toc_link",
                    order=order,
                )
            )
            order += 1

    seen_toc_text: set[str] = set()
    for page_index in sorted(toc_pages):
        for raw in page_texts[page_index].splitlines():
            title = clean_bookmark_title(_TOC_PAGE_NUMBER.sub("", raw))
            if not title or not _looks_like_directory_title(title, allow_subheading=False):
                continue
            if not (_TOP_HEADING.match(title) or title.startswith("致股东")):
                continue
            key = heading_key(title)
            if key in seen_toc_text:
                continue
            seen_toc_text.add(key)
            nodes.append(
                EvidenceNode(
                    title=title,
                    page=page_index,
                    y=None,
                    depth=0,
                    path=(title,),
                    source="toc_text",
                    order=order,
                )
            )
            order += 1
    financial_start_page = _financial_region_start_page(doc)
    financial_headings = _extract_pdf_financial_headings(
        doc,
        start_order=order,
        start_page=financial_start_page,
    )
    nodes.extend(financial_headings)
    order += len(financial_headings)
    nodes.extend(
        _extract_pdf_financial_signatures(
            doc,
            start_order=order,
            heading_nodes=financial_headings,
            start_page=financial_start_page,
        )
    )
    return rebuild_paths(nodes)


def _financial_region_start_page(doc) -> int:
    """Find the body start of the financial report, skipping its TOC entry."""
    fallback = min(doc.page_count - 1, max(0, int(doc.page_count * 0.35)))
    for page_index in range(fallback, doc.page_count):
        text = doc.load_page(page_index).get_text("text") or ""
        normalized = heading_key(text)
        if (
            ("审计报告" in normalized or "审阅报告" in normalized)
            and (
                "审计意见" in normalized
                or "关键审计事项" in normalized
                or "注册会计师" in normalized
                or "审阅报告" in normalized
            )
        ):
            return page_index
    return fallback


def _extract_pdf_financial_headings(
    doc,
    *,
    start_order: int,
    start_page: int,
) -> list[EvidenceNode]:
    """Recover financial headings lost during Markdown conversion."""
    alias_map: list[tuple[str, str]] = []
    for spec in FINANCIAL_REPORT_SPECS:
        for alias in spec["aliases"]:
            alias_map.append((spec["chapter_id"], alias))

    nodes: list[EvidenceNode] = []
    order = start_order
    seen_chapters: set[str] = set()
    for page_index in range(start_page, doc.page_count):
        text = doc.load_page(page_index).get_text("text") or ""
        for raw in text.splitlines():
            title = clean_bookmark_title(raw)
            continuation = re.search(
                r"(?:[-—–]\s*|[(（]\s*)续\s*[)）]?\s*$",
                title,
            )
            if (
                not 2 <= len(title) <= 80
                or continuation
                or "|" in title
                or "“" in title
                or "”" in title
            ):
                continue
            core = semantic_heading_key(title)
            if not core:
                continue
            matched = False
            matched_chapter_id = ""
            for chapter_id, alias in alias_map:
                alias_key = semantic_heading_key(alias)
                if alias_key and (
                    core == alias_key
                    or (
                        core.endswith(alias_key)
                        and len(core) <= len(alias_key) + 12
                    )
                    or (
                        alias_key in core
                        and len(core) <= len(alias_key) + 12
                    )
                ):
                    matched = True
                    matched_chapter_id = chapter_id
                    break
            if not matched or matched_chapter_id in seen_chapters:
                continue
            seen_chapters.add(matched_chapter_id)
            nodes.append(
                EvidenceNode(
                    title=title,
                    page=page_index,
                    y=None,
                    depth=2,
                    path=(title,),
                    source="pdf_body",
                    order=order,
                )
            )
            order += 1
    return nodes


def _extract_pdf_financial_signatures(
    doc,
    *,
    start_order: int,
    heading_nodes: list[EvidenceNode],
    start_page: int,
) -> list[EvidenceNode]:
    """Recover financial section pages from table/content signatures.

    This is a last-resort evidence source for PDFs where the financial headings
    are absent from both bookmarks and extracted text. It only records page
    locations; Markdown line resolution still happens through the normal
    page-window mapping.
    """
    heading_text = [node.title for node in heading_nodes]
    nodes: list[EvidenceNode] = []
    order = start_order
    page_keys = [
        heading_key(doc.load_page(page_index).get_text("text") or "")
        for page_index in range(start_page, doc.page_count)
    ]

    for spec in FINANCIAL_REPORT_SPECS:
        aliases = list(spec.get("aliases") or [])
        if any(
            max((title_similarity(title, alias) for alias in aliases), default=0.0)
            >= 0.90
            for title in heading_text
        ):
            continue
        signatures = spec.get("content_signatures") or []
        if not signatures:
            continue

        best_page = -1
        best_score = 0.0
        for offset, normalized_text in enumerate(page_keys):
            page_index = start_page + offset
            if not normalized_text:
                continue
            score = 0.0
            for signature in signatures:
                keys = [heading_key(token) for token in signature if token]
                if not keys or not all(key in normalized_text for key in keys):
                    continue
                score = max(score, 60.0 + len(keys) * 10.0)
            if score > best_score:
                best_score = score
                best_page = page_index

        if best_page < 0:
            continue
        title = aliases[0] if aliases else spec["chapter_id"]
        nodes.append(
            EvidenceNode(
                title=title,
                page=best_page,
                y=None,
                depth=2,
                path=(title,),
                source="pdf_signature",
                order=order,
            )
        )
        order += 1
    return nodes


def rebuild_paths(nodes: Iterable[EvidenceNode]) -> list[EvidenceNode]:
    stack: list[str] = []
    rebuilt: list[EvidenceNode] = []
    for node in nodes:
        depth = max(0, min(2, node.depth))
        if depth > len(stack):
            depth = len(stack)
        stack = stack[:depth]
        stack.append(node.title)
        rebuilt.append(replace(node, depth=depth, path=tuple(stack)))
    return rebuilt


def discover_body_top_nodes(
    lines: list[str],
    page_by_line: list[int | None],
    *,
    toc_start: int,
    toc_end: int,
) -> list[EvidenceNode]:
    nodes: list[EvidenceNode] = []
    for line_no, raw in enumerate(lines, start=1):
        if toc_start and toc_start <= line_no <= toc_end + 2:
            continue
        title = clean_bookmark_title(raw)
        if title.startswith("致股东") or _TOP_HEADING.match(title):
            nodes.append(
                EvidenceNode(
                    title=title,
                    page=page_by_line[line_no - 1] if page_by_line[line_no - 1] is not None else -1,
                    y=None,
                    depth=0,
                    path=(title,),
                    source="body",
                    order=line_no,
                )
            )
    return nodes


def _span_text(lines: list[str], start: int, span: int) -> str:
    pieces: list[str] = []
    for offset in range(span):
        index = start + offset
        if index >= len(lines):
            break
        piece = lines[index].strip()
        if not piece:
            if pieces:
                break
            continue
        if PAGE_HEADER_PATTERN.match(piece) or "|" in piece:
            break
        pieces.append(piece)
    return "".join(pieces)


def _page_anchor_line(
    lines: list[str],
    page_by_line: list[int | None],
    page: int,
) -> int | None:
    candidates = [
        index + 1
        for index, line_page in enumerate(page_by_line)
        if line_page == page
    ]
    if not candidates:
        return None
    meaningful: list[int] = []
    for line_no in candidates:
        text = lines[line_no - 1].strip()
        if not text or PAGE_HEADER_PATTERN.match(text):
            continue
        if "年度报告" in text and ("全文" in text or "股份有限公司" in text):
            continue
        if re.fullmatch(r"\d+", text):
            continue
        meaningful.append(line_no)
    if not meaningful:
        return candidates[0]
    table_line = next(
        (line_no for line_no in meaningful if lines[line_no - 1].lstrip().startswith("|")),
        None,
    )
    return table_line or meaningful[0]


def _candidate_penalties(line: str, joined: str, span: int) -> tuple[float, list[str]]:
    penalty = 0.0
    warnings: list[str] = []
    text = joined.strip()
    if _SENTENCE_END.search(text):
        penalty -= 50
        warnings.append("sentence_like")
    if any(word in text for word in _REFERENCE_WORDS):
        penalty -= 40
        warnings.append("reference_like")
    if re.search(r"(?:[-—–]\s*|[(（]\s*)续\s*[)）]?\s*$", text):
        penalty -= 45
        warnings.append("continuation")
    if len(text) > 80:
        penalty -= 18
        warnings.append("too_long")
    if span > 1:
        penalty += 3
    return penalty, warnings


def collect_candidates(
    lines: list[str],
    *,
    aliases: list[str],
    evidence: list[EvidenceNode],
    page_by_line: list[int | None],
    toc_start: int,
    toc_end: int,
    search_start: int = 1,
    search_end: int | None = None,
) -> list[AnchorCandidate]:
    """Collect and score Markdown line candidates for one expected chapter."""
    alias_keys = [(alias, heading_key(alias)) for alias in aliases]
    end = min(len(lines), search_end or len(lines))
    by_line: dict[int, AnchorCandidate] = {}

    for start in range(max(0, search_start - 1), end):
        raw = lines[start].strip()
        if not raw or PAGE_HEADER_PATTERN.match(raw) or "|" in raw:
            continue
        line_no = start + 1
        if toc_start and toc_start <= line_no <= toc_end + 2:
            continue

        best_for_line: tuple[float, str, str, int, list[str]] | None = None
        normalized_raw = semantic_heading_key(raw)
        can_wrap = len(raw) <= 60 or any(
            semantic_heading_key(alias).startswith(normalized_raw)
            for alias in aliases
            if normalized_raw
        )
        spans = (1, 2, 3) if can_wrap else (1,)
        for span in spans:
            joined = _span_text(lines, start, span)
            if not joined:
                continue
            joined_core_key = semantic_heading_key(joined)
            joined_full_key = heading_key(joined)
            best_similarity = 0.0
            matched_alias = aliases[0]
            for alias, alias_key in alias_keys:
                has_section_prefix = bool(split_section_title(alias)[0])
                target_key = heading_key(alias) if has_section_prefix else semantic_heading_key(alias)
                candidate_key = joined_full_key if has_section_prefix else joined_core_key
                if not target_key:
                    continue
                if candidate_key == target_key:
                    similarity = 1.0
                elif candidate_key.startswith(target_key):
                    similarity = 0.96
                elif target_key in candidate_key:
                    similarity = max(0.86, min(0.95, len(target_key) / max(len(candidate_key), 1)))
                else:
                    length_gap = abs(len(target_key) - len(candidate_key))
                    if length_gap > max(6, int(len(target_key) * 0.35)):
                        continue
                    similarity = SequenceMatcher(
                        None,
                        target_key,
                        candidate_key,
                    ).ratio()
                if similarity > best_similarity:
                    best_similarity = similarity
                    matched_alias = alias
            if best_similarity < 0.86:
                continue
            penalties, warnings = _candidate_penalties(raw, joined, span)
            if (
                not line_looks_like_heading(raw)
                and ("sentence_like" in warnings or "reference_like" in warnings)
            ):
                continue
            base_score = best_similarity * 50.0
            has_section_prefix = bool(split_section_title(matched_alias)[0])
            matched_key = (
                heading_key(matched_alias)
                if has_section_prefix
                else semantic_heading_key(matched_alias)
            )
            compared_key = joined_full_key if has_section_prefix else semantic_heading_key(joined)
            if compared_key == matched_key:
                base_score += 25
            elif compared_key.startswith(matched_key):
                base_score += 15
            if line_looks_like_heading(raw):
                base_score += 15
            else:
                base_score -= 6
            score = base_score + penalties
            if best_for_line is None or score > best_for_line[0]:
                best_for_line = (score, joined, matched_alias, span, warnings)

        if best_for_line is None:
            continue
        score, title, matched_alias, span, warnings = best_for_line
        page = page_by_line[start] if start < len(page_by_line) else None
        sources: list[str] = []
        evidence_pages: list[int] = []
        for node in evidence:
            similarity = title_similarity(node.title, title)
            if similarity < 0.86:
                continue
            source_bonus = {
                "bookmark": 10.0,
                "toc_link": 8.0,
                "toc_text": 4.0,
                "pdf_body": 12.0,
                "pdf_signature": 10.0,
                "body": 0.0,
                "manual": 20.0,
            }.get(node.source, 0.0)
            score += source_bonus
            sources.append(node.source)
            if node.page >= 0:
                evidence_pages.append(node.page)
                if page is not None:
                    distance = abs(page - node.page)
                    if distance == 0:
                        score += 14.0
                    elif distance == 1:
                        score += 8.0
                    elif distance == 2:
                        score += 3.0
                    else:
                        score -= min(18.0, distance * 2.0)

        if not sources:
            sources.append("body")
        candidate = AnchorCandidate(
            line=line_no,
            title=title,
            matched_alias=matched_alias,
            similarity=0.0,
            score=score,
            page=page,
            sources=sources,
            evidence_pages=evidence_pages,
            warnings=warnings,
        )
        # Recompute the exact winning similarity for audit/debug output.
        candidate.similarity = max(
            (title_similarity(alias, title) for alias in aliases),
            default=0.0,
        )
        current = by_line.get(line_no)
        if current is None or candidate.score > current.score:
            by_line[line_no] = candidate

    for node in evidence:
        allow_page_fallback = node.source in {"pdf_body", "pdf_signature"} or (
            node.source == "bookmark" and node.depth == 0
        )
        if not allow_page_fallback or node.page < 0:
            continue
        if any(
            candidate.page == node.page
            and (
                title_similarity(candidate.title, node.title) >= 0.86
                or candidate.score >= MIN_CANDIDATE_SCORE
            )
            for candidate in by_line.values()
        ):
            continue
        anchor_line = _page_anchor_line(lines, page_by_line, node.page)
        if anchor_line is None:
            continue
        candidate = AnchorCandidate(
            line=anchor_line,
            title=clean_heading_for_output(node.title),
            matched_alias=next(
                (alias for alias in aliases if title_similarity(alias, node.title) >= 0.86),
                aliases[0],
            ),
            similarity=1.0,
            score=105.0,
            page=node.page,
            sources=[node.source],
            evidence_pages=[node.page],
            warnings=["markdown_heading_missing"],
        )
        current = by_line.get(anchor_line)
        if current is None or candidate.score > current.score:
            by_line[anchor_line] = candidate

    return sorted(
        by_line.values(),
        key=lambda item: (
            -item.score,
            min((_SOURCE_PRIORITY.get(source, 99) for source in item.sources), default=99),
            item.line,
        ),
    )


def resolve_anchor(
    lines: list[str],
    *,
    chapter_id: str,
    expected_title: str,
    aliases: list[str],
    evidence: list[EvidenceNode],
    page_by_line: list[int | None],
    toc_start: int,
    toc_end: int,
    search_start: int = 1,
    search_end: int | None = None,
) -> AnchorResolution:
    prefixed_aliases = [
        alias for alias in aliases if split_section_title(alias)[0]
    ]
    primary_aliases = prefixed_aliases or aliases
    candidates = collect_candidates(
        lines,
        aliases=primary_aliases,
        evidence=evidence,
        page_by_line=page_by_line,
        toc_start=toc_start,
        toc_end=toc_end,
        search_start=search_start,
        search_end=search_end,
    )
    if prefixed_aliases and (
        not candidates or candidates[0].score < MIN_CANDIDATE_SCORE
    ):
        candidates = collect_candidates(
            lines,
            aliases=aliases,
            evidence=evidence,
            page_by_line=page_by_line,
            toc_start=toc_start,
            toc_end=toc_end,
            search_start=search_start,
            search_end=search_end,
        )
    resolution = AnchorResolution(
        chapter_id=chapter_id,
        expected_title=expected_title,
        aliases=aliases,
        candidates=candidates,
    )
    if not candidates or candidates[0].score < MIN_CANDIDATE_SCORE:
        return resolution
    top = candidates[0]
    if len(candidates) == 1 or top.score - candidates[1].score >= AMBIGUITY_GAP:
        resolution.selected = top
        return resolution
    if candidates[1].score < MIN_CANDIDATE_SCORE:
        resolution.selected = top
        return resolution
    # Identical exact headings inside the same bounded search are ordered pages,
    # not competing anchors. The first occurrence is the chapter entry.
    if (
        top.similarity >= 0.999
        and candidates[1].similarity >= 0.999
        and semantic_heading_key(top.title) == semantic_heading_key(candidates[1].title)
    ):
        resolution.selected = min(candidates[:2], key=lambda item: item.line)
        return resolution
    resolution.ambiguous = True
    return resolution


def review_candidates(resolution: AnchorResolution) -> list[AnchorCandidate]:
    eligible = [item for item in resolution.candidates if item.score >= MIN_CANDIDATE_SCORE]
    if not eligible:
        return []
    best = eligible[0].score
    eligible = [item for item in eligible if item.score >= best - 20.0]
    return eligible[:MAX_REVIEW_CANDIDATES]


def _context_payload(lines: list[str], line_no: int) -> list[dict]:
    start = max(1, line_no - CONTEXT_LINES)
    end = min(len(lines), line_no + CONTEXT_LINES)
    payload: list[dict] = []
    for current in range(start, end + 1):
        text = lines[current - 1].strip()
        cap = 500 if current == line_no else 240
        truncated = len(text) > cap
        if truncated:
            text = text[: cap - 1].rstrip() + "…"
        item = {"line": current, "text": text}
        if truncated:
            item["truncated"] = True
        payload.append(item)
    return payload


def build_review_packet(
    pending: list[AnchorResolution],
    lines: list[str],
    *,
    fingerprint: str,
    warnings: list[str],
) -> dict:
    groups: list[dict] = []
    for resolution in pending:
        candidates = []
        for candidate in review_candidates(resolution):
            payload = candidate.audit_payload()
            payload["context"] = _context_payload(lines, candidate.line)
            candidates.append(payload)
        groups.append(
            {
                "chapter_id": resolution.chapter_id,
                "expected_title": resolution.expected_title,
                "candidates": candidates,
            }
        )

    packet = {
        "status": "needs_model_decision",
        "input_fingerprint": fingerprint,
        "instructions": (
            "Choose exactly one candidate_id for each chapter. Only choose a real body section "
            "heading; reject TOC lines, table rows, cross-references, and continuation pages. "
            "Do not invent a line or candidate."
        ),
        "pending": groups,
        "warnings": warnings,
    }
    if len(json.dumps(packet, ensure_ascii=False)) <= MAX_REVIEW_CHARS:
        return packet

    # Keep the highest-scoring candidates and emit a bounded packet.
    packet["truncated"] = True
    for group in groups:
        group["candidates"] = group["candidates"][:2]
    if len(json.dumps(packet, ensure_ascii=False)) <= MAX_REVIEW_CHARS:
        return packet
    for group in groups:
        group["candidates"] = group["candidates"][:1]
    return packet


def audit_pending(resolutions: list[AnchorResolution]) -> list[dict]:
    return [
        {
            "chapter_id": resolution.chapter_id,
            "expected_title": resolution.expected_title,
            "candidates": [item.audit_payload() for item in review_candidates(resolution)],
        }
        for resolution in resolutions
    ]

