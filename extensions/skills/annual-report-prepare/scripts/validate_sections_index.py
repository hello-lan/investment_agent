#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from anchor_evidence import audit_path_for_output, title_similarity
from index_common import FINANCIAL_REPORT_SPECS, strip_heading_prefix


REQUIRED_FIELDS = ("chapter_id", "title", "line_start", "line_end")
ANNUAL_REQUIRED_FINANCIAL_REPORT_CHAPTERS = {
    "financial_report_audit_report",
    "financial_report_consolidated_balance_sheet",
    "financial_report_consolidated_cash_flow_statement",
    "financial_report_consolidated_income_statement",
    "financial_report_accounting_policy",
    "financial_report_notes",
}
SEMIANNUAL_REQUIRED_FINANCIAL_REPORT_CHAPTERS = {
    "financial_report_consolidated_balance_sheet",
    "financial_report_consolidated_cash_flow_statement",
    "financial_report_consolidated_income_statement",
    "financial_report_accounting_policy",
    "financial_report_notes",
}
ALLOWED_CHILD_ROLES = {"profile", "mda"}
ALLOWED_CHILD_PARENTS = {"chapter_02", "chapter_03", "financial_report_notes"}
ALLOWED_CHAPTER_ROLES = {
    "profile",
    "mda",
    "governance",
    "important_matters",
    "share_capital",
    "bonds",
    "other",
}
FINANCIAL_SPECS_BY_ID = {
    spec["chapter_id"]: list(spec["aliases"]) for spec in FINANCIAL_REPORT_SPECS
}


def validate_node(node: dict, *, parent_id: str | None = None) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    node_id = node.get("chapter_id", "<unknown>")

    for field in REQUIRED_FIELDS:
        if field not in node:
            errors.append(f"{node_id}: missing field {field}")

    line_start = node.get("line_start")
    line_end = node.get("line_end")
    if not isinstance(line_start, int) or not isinstance(line_end, int):
        errors.append(f"{node_id}: line_start/line_end must be integers")
    elif line_start > line_end:
        errors.append(f"{node_id}: line_start > line_end")

    children = node.get("children")
    if children is not None and not isinstance(children, list):
        errors.append(f"{node_id}: children must be a list")
    if parent_id and children:
        errors.append(f"{node_id}: introduces a third level under {parent_id}")

    return errors, warnings


def validate(index_data: dict) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    chapters = index_data.get("chapters") or []

    if not isinstance(chapters, list):
        return ["chapters must be a list"], warnings

    index_version = index_data.get("index_version", 2)
    if index_version not in {2, 3}:
        warnings.append(f"unknown index_version: {index_version!r}")

    report_type = str(index_data.get("report_type") or "annual")
    if index_version == 3:
        if report_type not in {"annual", "semiannual", "quarterly"}:
            errors.append(f"invalid report_type: {report_type!r}")
        for field in ("report_type", "period_start", "period_end", "period_label"):
            if field not in index_data:
                errors.append(f"v3 index missing field {field}")
        if report_type in {"annual", "semiannual"}:
            for field in ("period_start", "period_end"):
                value = index_data.get(field)
                if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                    errors.append(f"invalid {field}: {value!r}")

    if report_type == "semiannual":
        required_financial = SEMIANNUAL_REQUIRED_FINANCIAL_REPORT_CHAPTERS
    elif report_type == "quarterly":
        # Quarterly indexing is best-effort: do not enforce annual/semiannual
        # required financial chapters (builder specs and real Q1/Q3 layouts differ).
        required_financial = set()
        if index_version == 3:
            warnings.append(
                "quarterly indexing is best-effort; required financial chapters are not enforced"
            )
    else:
        required_financial = ANNUAL_REQUIRED_FINANCIAL_REPORT_CHAPTERS

    chapter_by_id = {
        str(chapter.get("chapter_id")): chapter
        for chapter in chapters
        if isinstance(chapter, dict) and chapter.get("chapter_id")
    }
    seen_ids: set[str] = set()
    last_start = 0
    last_end = 0
    found_financial_report_chapters: set[str] = set()
    found_roles: set[str] = set()

    for chapter in chapters:
        if not isinstance(chapter, dict):
            errors.append(f"chapter is not an object: {chapter!r}")
            continue

        chapter_errors, chapter_warnings = validate_node(chapter)
        errors.extend(chapter_errors)
        warnings.extend(chapter_warnings)

        chapter_id = str(chapter.get("chapter_id", "<unknown>"))
        if chapter_id in seen_ids:
            errors.append(f"duplicate chapter_id: {chapter_id}")
        seen_ids.add(chapter_id)

        role = chapter.get("chapter_role")
        if role is not None:
            if role not in ALLOWED_CHAPTER_ROLES:
                errors.append(f"{chapter_id}: invalid chapter_role {role!r}")
            else:
                found_roles.add(role)

        title = str(chapter.get("title", ""))
        if "财务报告" in title and not title.startswith("财务报告-"):
            errors.append(f"{chapter_id}: should not keep raw 财务报告 parent node")
        aliases = FINANCIAL_SPECS_BY_ID.get(chapter_id)
        if aliases:
            candidate_title = title
            if candidate_title.startswith("财务报告-"):
                candidate_title = candidate_title[len("财务报告-") :]
            candidate_title = strip_heading_prefix(candidate_title)
            if not any(title_similarity(candidate_title, alias) >= 0.86 for alias in aliases):
                errors.append(
                    f"{chapter_id}: title does not match expected financial section: {title}"
                )

        if chapter_id in required_financial:
            found_financial_report_chapters.add(chapter_id)

        line_start = chapter.get("line_start")
        line_end = chapter.get("line_end")
        contained_in = chapter.get("contained_in")
        if contained_in:
            parent = chapter_by_id.get(str(contained_in))
            if contained_in != "financial_report_notes" or parent is None:
                errors.append(f"{chapter_id}: invalid contained_in {contained_in!r}")
            elif (
                isinstance(line_start, int)
                and isinstance(line_end, int)
                and isinstance(parent.get("line_start"), int)
                and isinstance(parent.get("line_end"), int)
                and not (
                    parent["line_start"] <= line_start <= line_end <= parent["line_end"]
                )
            ):
                errors.append(f"{chapter_id}: contained range is outside {contained_in}")
        if isinstance(line_start, int) and isinstance(line_end, int):
            if line_start < last_start:
                errors.append(f"{chapter_id}: line_start is not monotonic")
            if not contained_in and line_start <= last_end:
                errors.append(f"{chapter_id}: overlaps previous top-level chapter")
            last_start = max(last_start, line_start)
            if not contained_in:
                last_end = max(last_end, line_end)

        children = chapter.get("children") or []
        allows_children = (
            chapter_id in ALLOWED_CHILD_PARENTS
            or role in ALLOWED_CHILD_ROLES
            or chapter_id == "financial_report_notes"
        )
        if children and not allows_children:
            errors.append(f"{chapter_id}: unexpected children on non-expandable chapter")

        child_seen_ids: set[str] = set()
        child_last_start = 0
        child_last_end = 0
        for child in children:
            if not isinstance(child, dict):
                errors.append(f"{chapter_id}: child is not an object: {child!r}")
                continue

            child_errors, child_warnings = validate_node(child, parent_id=chapter_id)
            errors.extend(child_errors)
            warnings.extend(child_warnings)

            child_id = child.get("chapter_id", "<unknown>")
            if child_id in child_seen_ids:
                errors.append(f"{chapter_id}: duplicate child chapter_id: {child_id}")
            child_seen_ids.add(child_id)

            child_start = child.get("line_start")
            child_end = child.get("line_end")
            if isinstance(child_start, int) and isinstance(child_end, int):
                if isinstance(line_start, int) and child_start < line_start:
                    errors.append(f"{chapter_id}: child starts before parent at {child_id}")
                if isinstance(line_end, int) and child_end > line_end:
                    errors.append(f"{chapter_id}: child ends after parent at {child_id}")
                if child_start < child_last_start:
                    errors.append(f"{chapter_id}: child line_start is not monotonic at {child_id}")
                if child_start <= child_last_end:
                    errors.append(f"{chapter_id}: child overlaps previous child at {child_id}")
                child_last_start = max(child_last_start, child_start)
                child_last_end = max(child_last_end, child_end)

    missing_financial_report_chapters = sorted(
        required_financial - found_financial_report_chapters
    )
    if missing_financial_report_chapters:
        message = "missing required financial report chapters: " + ", ".join(
            missing_financial_report_chapters
        )
        (errors if index_version == 3 else warnings).append(message)

    if report_type == "semiannual" and "financial_report_audit_report" in seen_ids:
        warnings.append("semiannual report should use financial_report_review_report")

    if "chapter_02" not in seen_ids and "profile" not in found_roles:
        warnings.append("missing profile chapter: expected 公司简介和主要财务指标")
    if "chapter_03" not in seen_ids and "mda" not in found_roles:
        warnings.append("missing mda chapter: expected 管理层讨论与分析")

    return errors, warnings


def validate_audit(index_path: Path) -> list[str]:
    """Validate the sibling audit sidecar when present, without breaking old indexes."""
    audit_path = audit_path_for_output(index_path)
    if not audit_path.is_file():
        return []
    try:
        audit = json.loads(audit_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"audit file is unreadable: {audit_path}: {exc}"]
    status = audit.get("status")
    if status != "ready":
        return [f"audit status is {status!r}, expected 'ready': {audit_path}"]
    return []


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Validate a hierarchical report chapter index JSON file."
    )
    parser.add_argument("index_path", type=Path)
    args = parser.parse_args()

    index_data = json.loads(args.index_path.read_text(encoding="utf-8"))
    errors, warnings = validate(index_data)
    errors.extend(validate_audit(args.index_path))
    print(json.dumps({"errors": errors, "warnings": warnings}, ensure_ascii=False, indent=2))
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
