"""Shared title helpers for report download spiders."""
from __future__ import annotations

import re


_YEAR_WITH_SUFFIX = re.compile(r"(?<!\d)((?:19|20)\d{2})\s*年")
_YEAR_STANDALONE = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")


def extract_report_year_from_title(title: str) -> int | None:
    """Parse report year from an announcement title without eating ticker digits.

    Prefers ``YYYY年`` (e.g. ``2025年半年度报告``). Falls back to a digit-bounded
    four-digit year so ``002027 ... 2025年半年度报告`` yields 2025, not 2027.
    """
    if not title:
        return None
    match = _YEAR_WITH_SUFFIX.search(title)
    if match:
        return int(match.group(1))
    match = _YEAR_STANDALONE.search(title)
    if match:
        return int(match.group(1))
    return None


def is_summary_title(title: str) -> bool:
    """True when the announcement is a report summary, not the full report."""
    return "摘要" in (title or "")
