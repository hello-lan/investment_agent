#!/usr/bin/env python3
"""Build a Markdown-line chapter index from fused annual-report outline evidence."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from anchor_evidence import (
    AnchorCandidate,
    AnchorResolution,
    EvidenceNode,
    aliases_for_title,
    atomic_write_json,
    audit_path_for_output,
    audit_pending,
    build_page_index,
    build_review_packet,
    discover_body_top_nodes,
    extract_pdf_evidence,
    file_sha256,
    resolve_anchor,
    title_similarity,
)
from index_common import (
    ChapterNode,
    LocatedNode,
    assign_top_level_line_ends,
    chapter_order_from_prefix,
    chapter_role_for_title,
    default_output_path,
    detect_toc,
    extract_chapter_children,
    financial_report_specs,
    infer_company,
    infer_report_type,
    infer_ticker_and_year,
    is_financial_root_title,
    is_expandable_profile_or_mda,
    locate_note_children,
    normalize,
    period_metadata,
    report_file_value,
    split_section_title,
    strip_heading_prefix,
)


MIN_LOCATED_TOP_LEVEL = 3


@dataclass
class ChapterSpec:
    chapter_id: str
    title: str
    aliases: list[str]
    order: int
    role: str = "other"
    evidence: list[EvidenceNode] = field(default_factory=list)


def _ensure_package(package_name: str, import_name: str | None = None) -> None:
    module_name = import_name or package_name
    try:
        __import__(module_name)
        return
    except ImportError:
        pass

    print(f"[build-outline-index] 缺少依赖: {package_name}，正在自动安装...", file=sys.stderr)
    uv = shutil.which("uv")
    if uv:
        try:
            subprocess.check_call(
                [uv, "pip", "install", package_name],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            __import__(module_name)
            return
        except (subprocess.CalledProcessError, ImportError):
            pass

    try:
        subprocess.check_call(
            [sys.executable, "-m", "pip", "install", package_name],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        __import__(module_name)
    except (subprocess.CalledProcessError, ImportError) as exc:
        print(f"[build-outline-index] 无法安装 {package_name}: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


def _is_financial_root_title(title: str) -> bool:
    return is_financial_root_title(title)


def _is_incomplete_section_title(title: str) -> bool:
    prefix, name = split_section_title(title)
    return bool(prefix and not name)


def _chapter_id_for_top_level(title: str, fallback_order: int) -> str:
    prefix, _name = split_section_title(title)
    if prefix:
        order = chapter_order_from_prefix(prefix)
        if order:
            return f"chapter_{order:02d}"
    if title.startswith("致股东"):
        return "chapter_00"
    return f"chapter_{fallback_order:02d}"


def _evidence_matches_title(node: EvidenceNode, title: str, aliases: list[str]) -> bool:
    if title_similarity(node.title, title) >= 0.86:
        return True
    return any(title_similarity(node.title, alias) >= 0.90 for alias in aliases)


def _merge_top_spec(
    specs: list[ChapterSpec],
    *,
    chapter_id: str,
    title: str,
    order: int,
    evidence: list[EvidenceNode],
    role: str | None = None,
) -> None:
    aliases = aliases_for_title(title)
    for spec in specs:
        if spec.chapter_id == chapter_id:
            if not spec.evidence:
                spec.evidence.extend(evidence)
            return
        if title_similarity(spec.title, title) >= 0.94:
            spec.evidence.extend(evidence)
            return
    specs.append(
        ChapterSpec(
            chapter_id=chapter_id,
            title=title,
            aliases=aliases,
            order=order,
            role=role or chapter_role_for_title(title),
            evidence=list(evidence),
        )
    )


def build_expected_top_specs(
    *,
    lines: list[str],
    evidence: list[EvidenceNode],
    page_by_line: list[int | None],
    toc_entries: list[dict],
    toc_start: int,
    toc_end: int,
) -> tuple[list[ChapterSpec], list[EvidenceNode], list[str]]:
    warnings: list[str] = []
    specs: list[ChapterSpec] = []
    fallback_order = 1

    for entry in toc_entries:
        title = str(entry.get("title") or "").strip()
        if not title or _is_financial_root_title(title) or _is_incomplete_section_title(title):
            continue
        order = int(entry.get("order") or fallback_order)
        chapter_id = _chapter_id_for_top_level(title, order)
        _merge_top_spec(
            specs,
            chapter_id=chapter_id,
            title=title,
            order=order,
            evidence=[
                node
                for node in evidence
                if _evidence_matches_title(node, title, aliases_for_title(title))
            ],
            role=chapter_role_for_title(title),
        )
        fallback_order += 1

    for node in evidence:
        if (
            node.depth != 0
            or _is_financial_root_title(node.title)
            or _is_incomplete_section_title(node.title)
        ):
            continue
        if not (
            node.title.startswith("致股东")
            or split_section_title(node.title)[0]
        ):
            continue
        prefix, _name = split_section_title(node.title)
        order = chapter_order_from_prefix(prefix) or node.order + 100
        chapter_id = _chapter_id_for_top_level(node.title, fallback_order)
        _merge_top_spec(
            specs,
            chapter_id=chapter_id,
            title=node.title,
            order=order,
            evidence=[
                candidate
                for candidate in evidence
                if _evidence_matches_title(candidate, node.title, aliases_for_title(node.title))
            ],
            role=chapter_role_for_title(node.title),
        )
        fallback_order += 1

    # Branded interim reports may have no numbered TOC, but often expose a
    # trustworthy first-level bookmark tree.
    if len(specs) < 3:
        ignored = {"封面", "目录", "封底", "封底内页", "备查文件目录"}
        for node in evidence:
            if (
                node.source != "bookmark"
                or node.depth != 0
                or _is_financial_root_title(node.title)
                or _is_incomplete_section_title(node.title)
                or node.title in ignored
            ):
                continue
            child_count = sum(
                1
                for child in evidence
                if child.source == "bookmark"
                and child.depth == 1
                and child.path[:1] == node.path
            )
            role = chapter_role_for_title(node.title)
            if role == "other" and child_count == 0:
                continue
            if any(title_similarity(spec.title, node.title) >= 0.90 for spec in specs):
                continue
            order = fallback_order
            chapter_id = _chapter_id_for_top_level(node.title, fallback_order)
            _merge_top_spec(
                specs,
                chapter_id=chapter_id,
                title=node.title,
                order=order,
                evidence=[
                    candidate
                    for candidate in evidence
                    if _evidence_matches_title(candidate, node.title, aliases_for_title(node.title))
                ],
                role=role,
            )
            fallback_order += 1

    discovered = discover_body_top_nodes(
        lines,
        page_by_line,
        toc_start=toc_start,
        toc_end=toc_end,
    )
    for node in discovered:
        if _is_financial_root_title(node.title) or _is_incomplete_section_title(node.title):
            continue
        if any(title_similarity(spec.title, node.title) >= 0.94 for spec in specs):
            continue
        prefix, _name = split_section_title(node.title)
        order = chapter_order_from_prefix(prefix) or node.order
        chapter_id = _chapter_id_for_top_level(node.title, fallback_order)
        _merge_top_spec(
            specs,
            chapter_id=chapter_id,
            title=node.title,
            order=order,
            evidence=[node],
            role=chapter_role_for_title(node.title),
        )
        fallback_order += 1

    specs.sort(key=lambda item: (item.order, item.title))
    finance_nodes = [
        node
        for node in evidence
        if node.depth == 0 and _is_financial_root_title(node.title)
    ]
    if not finance_nodes:
        warnings.append("未找到财务报告根章节证据")
    return specs, finance_nodes, warnings


def _parse_assignments(values: list[str], *, flag: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for raw in values:
        if "=" not in raw:
            raise ValueError(f"{flag} 需要 chapter_id=value：{raw}")
        chapter_id, value = raw.split("=", 1)
        chapter_id = chapter_id.strip()
        value = value.strip()
        if not chapter_id or not value:
            raise ValueError(f"{flag} 需要 chapter_id=value：{raw}")
        if chapter_id in result:
            raise ValueError(f"{flag} 重复指定 chapter_id：{chapter_id}")
        result[chapter_id] = value
    return result


def _manual_candidate(
    lines: list[str],
    page_by_line: list[int | None],
    *,
    chapter_id: str,
    expected_title: str,
    aliases: list[str],
    line_no: int,
) -> AnchorCandidate:
    if not 1 <= line_no <= len(lines):
        raise ValueError(f"{chapter_id}: manual line 越界: {line_no}")
    title = lines[line_no - 1].strip()
    if not title:
        raise ValueError(f"{chapter_id}: manual line 是空行: {line_no}")
    similarity = max((title_similarity(alias, title) for alias in aliases), default=0.0)
    if similarity < 0.86:
        raise ValueError(
            f"{chapter_id}: manual line {line_no} 与期望标题 {expected_title!r} 不匹配"
        )
    return AnchorCandidate(
        line=line_no,
        title=title,
        matched_alias=expected_title,
        similarity=similarity,
        score=100.0,
        page=page_by_line[line_no - 1],
        sources=["manual"],
    )


def _select_resolution(
    resolution: AnchorResolution,
    *,
    lines: list[str],
    page_by_line: list[int | None],
    choice: str | None,
    manual_line: str | None,
) -> tuple[AnchorCandidate | None, str, list[str], bool]:
    warnings: list[str] = []
    if choice is not None:
        matched = next(
            (item for item in resolution.candidates if item.candidate_id == choice),
            None,
        )
        if matched is None:
            valid = ", ".join(item.candidate_id for item in resolution.candidates) or "(none)"
            raise ValueError(
                f"{resolution.chapter_id}: 无效 candidate_id {choice!r}; 可用: {valid}"
            )
        return matched, "model_choice", warnings, False

    if manual_line is not None:
        try:
            line_no = int(manual_line)
        except ValueError as exc:
            raise ValueError(
                f"{resolution.chapter_id}: manual line 必须是整数: {manual_line!r}"
            ) from exc
        return (
            _manual_candidate(
                lines,
                page_by_line,
                chapter_id=resolution.chapter_id,
                expected_title=resolution.expected_title,
                aliases=resolution.aliases,
                line_no=line_no,
            ),
            "manual_line",
            ["使用人工 Markdown 行号覆盖"],
            False,
        )

    if resolution.selected is not None and not resolution.ambiguous:
        return resolution.selected, "auto", warnings, False
    if resolution.candidates:
        warnings.append(
            f"{resolution.chapter_id}: 候选冲突，最高分 "
            f"{resolution.candidates[0].score:.1f}"
        )
    return None, "pending", warnings, True


def _located_from_candidate(candidate: AnchorCandidate, chapter_id: str, mode: str) -> LocatedNode:
    return LocatedNode(
        chapter_id=chapter_id,
        line_start=candidate.line,
        title=candidate.title,
        matched_alias=candidate.matched_alias,
        located_in_pass=f"{mode}:{','.join(candidate.sources)}",
    )


def _collect_bookmark_children(
    nodes: list[EvidenceNode],
    parent_path: tuple[str, ...],
) -> list[EvidenceNode]:
    parent_depth = len(parent_path)
    return [
        node
        for node in nodes
        if node.source == "bookmark"
        and node.depth == parent_depth
        and node.path[:parent_depth] == parent_path
    ]


def _children_from_bookmarks(
    parent: LocatedNode,
    child_bookmarks: list[EvidenceNode],
    lines: list[str],
    page_by_line: list[int | None],
    toc_start: int,
    toc_end: int,
) -> list[ChapterNode]:
    children: list[ChapterNode] = []
    child_index = 1
    for bookmark in child_bookmarks:
        resolution = resolve_anchor(
            lines,
            chapter_id=f"{parent.chapter_id}_item_{child_index:02d}",
            expected_title=bookmark.title,
            aliases=aliases_for_title(bookmark.title),
            evidence=[bookmark],
            page_by_line=page_by_line,
            toc_start=toc_start,
            toc_end=toc_end,
            search_start=parent.line_start,
            search_end=parent.line_end,
        )
        selected = resolution.selected or (
            resolution.candidates[0] if resolution.candidates else None
        )
        if selected is None or not parent.line_start <= selected.line <= parent.line_end:
            continue
        children.append(
            ChapterNode(
                chapter_id=f"{parent.chapter_id}_item_{child_index:02d}",
                title=selected.title,
                line_start=selected.line,
                line_end=0,
            )
        )
        child_index += 1

    for index, child in enumerate(children):
        next_start = (
            children[index + 1].line_start
            if index < len(children) - 1
            else parent.line_end + 1
        )
        child.line_end = max(child.line_start, next_start - 1)
    return children


def _normalize_title_match(left: str, right: str) -> bool:
    a = normalize(strip_heading_prefix(left))
    b = normalize(strip_heading_prefix(right))
    if not a or not b:
        return False
    return a == b or a in b or b in a


def _financial_evidence(evidence: list[EvidenceNode], spec: dict) -> list[EvidenceNode]:
    aliases = list(spec["aliases"])
    return [
        node
        for node in evidence
        if not _is_financial_root_title(node.title)
        and (
            any(title_similarity(node.title, alias) >= 0.90 for alias in aliases)
            or (
                spec["chapter_id"] == "financial_report_review_report"
                and node.source == "bookmark"
                and title_similarity(node.title, "审计报告") >= 0.90
            )
        )
    ]


def _next_notes_heading_line(lines: list[str], start: int, end: int) -> int:
    """Return the line before the next note/chapter heading after start."""
    for line_no in range(start + 1, min(len(lines), end) + 1):
        value = lines[line_no - 1].strip()
        if not value or value.startswith("## Page") or "|" in value:
            continue
        if (
            re.match(r"^(?:第[一二三四五六七八九十]+[章节]|[一二三四五六七八九十百]+、|\d+[.、])", value)
            and len(value) <= 80
        ):
            return max(start, line_no - 1)
    return end


def _decision_payload(
    resolution: AnchorResolution,
    candidate: AnchorCandidate,
    mode: str,
) -> dict:
    alternatives = [
        node
        for node in resolution.candidates
        if node.line != candidate.line and node.score >= candidate.score - 25
    ]
    source_priority = {
        "manual": 0,
        "bookmark": 1,
        "toc_link": 2,
        "toc_text": 3,
        "pdf_body": 4,
        "pdf_signature": 5,
        "body": 6,
    }
    primary_source = min(
        candidate.sources or ["body"],
        key=lambda item: source_priority.get(item, 99),
    )
    return {
        "chapter_id": resolution.chapter_id,
        "selected_line": candidate.line,
        "candidate_id": candidate.candidate_id,
        "title": candidate.title,
        "source": primary_source,
        "resolved_by": mode,
        "score": round(candidate.score, 2),
        "similarity": round(candidate.similarity, 4),
        "alternatives": [item.audit_payload() for item in alternatives[:8]],
    }


def _audit_base(
    *,
    pdf_path: Path,
    md_path: Path,
    fingerprint: str,
    evidence: list[EvidenceNode],
    warnings: list[str],
) -> dict:
    counts: dict[str, int] = {}
    for node in evidence:
        counts[node.source] = counts.get(node.source, 0) + 1
    return {
        "schema_version": 1,
        "input_fingerprint": fingerprint,
        "inputs": {
            "pdf": str(pdf_path),
            "md": str(md_path),
            "pdf_sha256": file_sha256(pdf_path),
            "md_sha256": file_sha256(md_path),
        },
        "evidence_counts": counts,
        "warnings": list(warnings),
        "decisions": [],
        "pending": [],
    }


def build_index(
    pdf_path: Path,
    md_path: Path,
    *,
    choices: dict[str, str] | None = None,
    manual_lines: dict[str, str] | None = None,
    expect_fingerprint: str | None = None,
    report_type: str | None = None,
) -> dict:
    import pymupdf

    choices = dict(choices or {})
    manual_lines = dict(manual_lines or {})
    lines = md_path.read_text(encoding="utf-8").splitlines()
    company = infer_company(lines)
    ticker, year = infer_ticker_and_year(md_path, lines)
    inferred_report_type = infer_report_type(md_path, lines)
    report_type = (
        report_type
        if report_type in {"annual", "semiannual", "quarterly"}
        else inferred_report_type
    )
    period = period_metadata(report_type, year)
    financial_specs = financial_report_specs(report_type)
    toc_start, toc_end, toc_entries = detect_toc(lines)
    page_ranges, page_by_line = build_page_index(lines)
    fingerprint = hashlib.sha256(
        f"{file_sha256(pdf_path)}:{file_sha256(md_path)}".encode("ascii")
    ).hexdigest()
    if expect_fingerprint and expect_fingerprint != fingerprint:
        raise ValueError(
            "输入文件在模型审查后发生了变化，请重新生成审查包: "
            f"expected={expect_fingerprint} actual={fingerprint}"
        )

    doc = pymupdf.open(str(pdf_path))
    try:
        evidence = extract_pdf_evidence(doc)
    finally:
        doc.close()

    specs, finance_roots, warnings = build_expected_top_specs(
        lines=lines,
        evidence=evidence,
        page_by_line=page_by_line,
        toc_entries=toc_entries,
        toc_start=toc_start,
        toc_end=toc_end,
    )
    audit = _audit_base(
        pdf_path=pdf_path,
        md_path=md_path,
        fingerprint=fingerprint,
        evidence=evidence,
        warnings=warnings,
    )

    known_ids = {spec.chapter_id for spec in specs}
    known_ids.update(spec["chapter_id"] for spec in financial_specs)
    unknown_choices = sorted(set(choices) - known_ids)
    unknown_manual = sorted(set(manual_lines) - known_ids)
    if unknown_choices:
        raise ValueError("未知 --choice chapter_id: " + ", ".join(unknown_choices))
    if unknown_manual:
        raise ValueError("未知 --manual-line chapter_id: " + ", ".join(unknown_manual))

    resolutions: list[AnchorResolution] = []
    decisions: list[dict] = []
    top_nodes: list[LocatedNode] = []
    missing_top: list[str] = []
    selected_by_id: dict[str, AnchorCandidate] = {}

    for spec in specs:
        resolution = resolve_anchor(
            lines,
            chapter_id=spec.chapter_id,
            expected_title=spec.title,
            aliases=spec.aliases,
            evidence=spec.evidence,
            page_by_line=page_by_line,
            toc_start=toc_start,
            toc_end=toc_end,
        )
        resolutions.append(resolution)
        candidate, mode, decision_warnings, needs_review = _select_resolution(
            resolution,
            lines=lines,
            page_by_line=page_by_line,
            choice=choices.get(spec.chapter_id),
            manual_line=manual_lines.get(spec.chapter_id),
        )
        warnings.extend(decision_warnings)
        if candidate is None:
            if not needs_review:
                missing_top.append(spec.title)
            continue
        selected_by_id[spec.chapter_id] = candidate
        node = _located_from_candidate(candidate, spec.chapter_id, mode)
        node.chapter_role = spec.role
        top_nodes.append(node)
        decisions.append(_decision_payload(resolution, candidate, mode))

    finance_root_title = finance_roots[0].title if finance_roots else "财务报告"
    finance_root_resolution = resolve_anchor(
        lines,
        chapter_id="financial_report_root",
        expected_title=finance_root_title,
        aliases=aliases_for_title(finance_root_title)
        + ["财务报告", "财务会计报告", "财务报表"],
        evidence=finance_roots,
        page_by_line=page_by_line,
        toc_start=toc_start,
        toc_end=toc_end,
    )
    finance_root_candidate = finance_root_resolution.selected
    if finance_root_candidate is None and finance_root_resolution.candidates:
        finance_root_candidate = finance_root_resolution.candidates[0]
    finance_root = (
        _located_from_candidate(
            finance_root_candidate,
            "financial_report_root",
            "auto",
        )
        if finance_root_candidate is not None
        else None
    )
    if finance_root is None:
        warnings.append("无法定位财务报告根章节，财务条目改为全文有界搜索")

    finance_start = finance_root.line_start if finance_root is not None else 1
    financial_nodes: list[LocatedNode] = []
    missing_financial: list[str] = []
    for spec in financial_specs:
        chapter_id = spec["chapter_id"]
        aliases = list(spec["aliases"])
        if chapter_id == "financial_report_notes":
            preferred = [
                alias
                for alias in aliases
                if "项目附注" in alias or "项目注释" in alias
            ]
            if preferred:
                aliases = preferred
        financial_evidence = _financial_evidence(evidence, spec)
        preferred_evidence = financial_evidence
        if chapter_id == "financial_report_notes":
            preferred_evidence = [
                node for node in financial_evidence if node.source != "pdf_signature"
            ]
        resolution = resolve_anchor(
            lines,
            chapter_id=chapter_id,
            expected_title=spec["aliases"][0],
            aliases=aliases,
            evidence=preferred_evidence,
            page_by_line=page_by_line,
            toc_start=toc_start,
            toc_end=toc_end,
            search_start=finance_start + 1,
        )
        if (
            chapter_id == "financial_report_notes"
            and not resolution.candidates
            and aliases != list(spec["aliases"])
        ):
            resolution = resolve_anchor(
                lines,
                chapter_id=chapter_id,
                expected_title=spec["aliases"][0],
                aliases=list(spec["aliases"]),
                evidence=financial_evidence,
                page_by_line=page_by_line,
                toc_start=toc_start,
                toc_end=toc_end,
                search_start=finance_start + 1,
            )
        if (
            chapter_id == "financial_report_notes"
            and not resolution.candidates
            and preferred_evidence != financial_evidence
        ):
            resolution = resolve_anchor(
                lines,
                chapter_id=chapter_id,
                expected_title=spec["aliases"][0],
                aliases=aliases,
                evidence=financial_evidence,
                page_by_line=page_by_line,
                toc_start=toc_start,
                toc_end=toc_end,
                search_start=finance_start + 1,
            )
        resolutions.append(resolution)
        candidate, mode, decision_warnings, _needs_review = _select_resolution(
            resolution,
            lines=lines,
            page_by_line=page_by_line,
            choice=choices.get(chapter_id),
            manual_line=manual_lines.get(chapter_id),
        )
        warnings.extend(decision_warnings)
        if candidate is None:
            missing_financial.append(chapter_id)
            continue
        selected_by_id[chapter_id] = candidate
        node = _located_from_candidate(candidate, chapter_id, mode)
        # Evidence titles locate the node; output uses the canonical alias so
        # review nodes built from an "审计报告" bookmark still validate.
        node.title = f"财务报告-{spec['aliases'][0]}"
        financial_nodes.append(node)
        decisions.append(_decision_payload(resolution, candidate, mode))

    pending = [
        resolution
        for resolution in resolutions
        if resolution.ambiguous
        and resolution.chapter_id not in selected_by_id
        and choices.get(resolution.chapter_id) is None
        and manual_lines.get(resolution.chapter_id) is None
    ]
    if pending:
        audit.update(
            {
                "status": "needs_model_decision",
                "decisions": decisions,
                "pending": audit_pending(pending),
            }
        )
        return {
            "status": "needs_model_decision",
            "fingerprint": fingerprint,
            "review_packet": build_review_packet(
                pending,
                lines,
                fingerprint=fingerprint,
                warnings=warnings,
            ),
            "audit": audit,
        }

    financial_nodes.sort(key=lambda item: item.line_start)
    all_top_level = sorted(top_nodes + financial_nodes, key=lambda item: item.line_start)
    if len(all_top_level) < MIN_LOCATED_TOP_LEVEL:
        raise RuntimeError(
            f"融合定位后顶层章节过少（{len(all_top_level)} < {MIN_LOCATED_TOP_LEVEL}）"
        )
    seen_lines: dict[int, str] = {}
    last_line = 0
    for node in all_top_level:
        if node.line_start <= last_line:
            raise RuntimeError(
                f"章节行号未严格递增: {node.chapter_id} line={node.line_start}"
            )
        seen_lines[node.line_start] = node.chapter_id
        last_line = node.line_start

    notes_node = next(
        (node for node in financial_nodes if node.chapter_id == "financial_report_notes"),
        None,
    )
    policy_node = next(
        (
            node
            for node in financial_nodes
            if node.chapter_id == "financial_report_accounting_policy"
        ),
        None,
    )
    if notes_node and policy_node and policy_node.line_start > notes_node.line_start:
        policy_node.contained_in = notes_node.chapter_id

    boundary_nodes = [node for node in all_top_level if not node.contained_in]
    assign_top_level_line_ends(boundary_nodes, len(lines))
    if policy_node and policy_node.contained_in and notes_node:
        policy_node.line_end = _next_notes_heading_line(
            lines,
            policy_node.line_start,
            notes_node.line_end,
        )

    for node in all_top_level:
        if is_expandable_profile_or_mda(node.title, node.chapter_role):
            parent_bookmark = next(
                (
                    candidate
                    for candidate in evidence
                    if candidate.source == "bookmark"
                    and candidate.depth == 0
                    and _normalize_title_match(candidate.title, node.title)
                ),
                None,
            )
            child_nodes: list[ChapterNode] = []
            if parent_bookmark is not None:
                bookmarks = _collect_bookmark_children(evidence, parent_bookmark.path)
                child_nodes = _children_from_bookmarks(
                    node,
                    bookmarks,
                    lines,
                    page_by_line,
                    toc_start,
                    toc_end,
                )
            if len(child_nodes) < 2:
                child_nodes = extract_chapter_children(node, lines)
            node.children = child_nodes
        elif node.chapter_id == "financial_report_notes":
            node.children, node.line_end = locate_note_children(
                lines, node.line_start, node.line_end
            )
    if policy_node and policy_node.contained_in and notes_node:
        policy_node.line_end = min(policy_node.line_end, notes_node.line_end)

    chapters_json = [item.to_chapter().to_json() for item in all_top_level]
    output = {
        "report_file": report_file_value(md_path),
        "company": company,
        "ticker": ticker,
        "year": year,
        "report_type": report_type,
        **period,
        "index_version": 3,
        "chapters": chapters_json,
    }
    summary = {
        "source": "fused_outline",
        "pdf_path": str(pdf_path),
        "md_path": str(md_path),
        "markdown_page_count": len(page_ranges),
        "report_type": report_type,
        "period": {key: period[key] for key in ("period_start", "period_end", "period_label")},
        "found_top_level_chapters": [chapter["title"] for chapter in chapters_json],
        "missing_top_level_chapters": missing_top,
        "missing_financial_report_nodes": missing_financial,
    }
    audit.update(
        {
            "status": "ready",
            "summary": summary,
            "decisions": decisions,
        }
    )
    return {
        "status": "ready",
        "output": output,
        "summary": summary,
        "audit": audit,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Build a report-period-aware section index from fused PDF/Markdown anchors mapped "
            "to Markdown lines."
        )
    )
    parser.add_argument("--pdf", type=Path, required=True, help="Source PDF")
    parser.add_argument("--md", type=Path, required=True, help="Converted Markdown report")
    parser.add_argument("--output", type=Path, help="Output .sections.json path")
    parser.add_argument(
        "--choice",
        action="append",
        default=[],
        metavar="CHAPTER_ID=CANDIDATE_ID",
        help="Apply an upper-model candidate choice; repeat for multiple chapters.",
    )
    parser.add_argument(
        "--manual-line",
        action="append",
        default=[],
        metavar="CHAPTER_ID=LINE",
        help="Use a 1-based Markdown line after model arbitration has failed.",
    )
    parser.add_argument(
        "--expect-fingerprint",
        help="Require the review packet input fingerprint to still match.",
    )
    parser.add_argument(
        "--report-type",
        choices=["auto", "annual", "semiannual", "quarterly"],
        default="auto",
        help="Override automatic report-period classification.",
    )
    parser.add_argument("--pretty", action="store_true")
    args = parser.parse_args()

    if not args.pdf.is_file():
        print(json.dumps({"error": f"PDF not found: {args.pdf}"}, ensure_ascii=False))
        return 1
    if not args.md.is_file():
        print(json.dumps({"error": f"Markdown not found: {args.md}"}, ensure_ascii=False))
        return 1

    _ensure_package("pymupdf")
    output_path = args.output or default_output_path(args.md)
    audit_path = audit_path_for_output(output_path)

    try:
        choices = _parse_assignments(args.choice, flag="--choice")
        manual_lines = _parse_assignments(args.manual_line, flag="--manual-line")
        result = build_index(
            args.pdf,
            args.md,
            choices=choices,
            manual_lines=manual_lines,
            expect_fingerprint=args.expect_fingerprint,
            report_type=None if args.report_type == "auto" else args.report_type,
        )
    except Exception as exc:  # noqa: BLE001
        failure = {
            "status": "failed",
            "error": str(exc),
            "pdf": str(args.pdf),
            "md": str(args.md),
        }
        try:
            atomic_write_json(
                audit_path,
                {"schema_version": 1, "status": "failed", "error": str(exc)},
                pretty=args.pretty,
            )
        except Exception:
            pass
        print(json.dumps(failure, ensure_ascii=False, indent=2 if args.pretty else None))
        return 1

    if result["status"] == "needs_model_decision":
        atomic_write_json(audit_path, result["audit"], pretty=args.pretty)
        print(
            json.dumps(
                result["review_packet"],
                ensure_ascii=False,
                indent=2 if args.pretty else None,
            )
        )
        return 2

    atomic_write_json(output_path, result["output"], pretty=args.pretty)
    atomic_write_json(audit_path, result["audit"], pretty=args.pretty)
    print(
        json.dumps(
            {
                "output_path": str(output_path),
                "audit_path": str(audit_path),
                "summary": result["summary"],
            },
            ensure_ascii=False,
            indent=2 if args.pretty else None,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
