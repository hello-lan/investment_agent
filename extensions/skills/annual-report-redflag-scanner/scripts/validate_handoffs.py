#!/usr/bin/env python
"""校验分表与综合 JSON 交接单，防止最终报告静默漏块。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path


EXPECTED_BLOCKS = (
    "balance_sheet_assets_current",
    "balance_sheet_assets_noncurrent",
    "balance_sheet_liabilities",
    "income_statement",
    "cashflow",
    "cross_statement",
)
STAGES = {"hit", "tendency", "pending"}
SEVERITIES = {"high", "medium", "low", None}
PRIORITIES = {"P0", "P1", "P2", None}
LOOP_STATUSES = {"closed", "partial", "open", "pending"}


def _is_non_negative_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _validate_risk(
    item: dict,
    *,
    where: str,
    errors: list[str],
) -> None:
    if not isinstance(item, dict):
        errors.append(f"{where}: 条目必须是对象")
        return
    for key in ("id", "category", "status", "rule", "fact", "meaning"):
        if not str(item.get(key) or "").strip():
            errors.append(f"{where}: 缺少 {key}")
    status = item.get("status")
    if status not in STAGES:
        errors.append(f"{where}: status 非法: {status}")
    if item.get("severity") not in SEVERITIES:
        errors.append(f"{where}: severity 非法: {item.get('severity')}")
    if item.get("priority") not in PRIORITIES:
        errors.append(f"{where}: priority 非法: {item.get('priority')}")
    evidence = item.get("evidence")
    if not isinstance(evidence, list):
        errors.append(f"{where}: evidence 必须是数组")
        evidence = []
    if status in {"hit", "tendency"} and not evidence:
        errors.append(f"{where}: 命中/倾向风险必须提供 evidence")
    for idx, ev in enumerate(evidence):
        if not isinstance(ev, dict):
            errors.append(f"{where}.evidence[{idx}]: 必须是对象")
            continue
        for key in ("path", "section", "line"):
            if not str(ev.get(key) or "").strip():
                errors.append(f"{where}.evidence[{idx}]: 缺少 {key}")


def validate_handoffs(
    directory: Path,
    required_blocks: list[str] | tuple[str, ...] | None = None,
) -> dict:
    errors: list[str] = []
    warnings: list[str] = []
    blocks: dict[str, dict] = {}
    expected = list(required_blocks or EXPECTED_BLOCKS)
    if not expected:
        return {
            "status": "incomplete",
            "handoff_dir": directory.as_posix(),
            "expected_blocks": [],
            "loaded_blocks": [],
            "errors": ["required_blocks 不能为空"],
            "warnings": [],
        }
    unknown = [block for block in expected if block not in EXPECTED_BLOCKS]
    if unknown:
        return {
            "status": "incomplete",
            "handoff_dir": directory.as_posix(),
            "expected_blocks": expected,
            "loaded_blocks": [],
            "errors": [f"未知 block: {', '.join(unknown)}"],
            "warnings": [],
        }

    for block in expected:
        path = directory / f"{block}.handoff.json"
        if not path.is_file():
            errors.append(f"缺少交接单: {path.as_posix()}")
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"{path.as_posix()}: JSON 读取失败: {exc}")
            continue
        if not isinstance(data, dict):
            errors.append(f"{path.as_posix()}: 顶层必须是对象")
            continue
        blocks[block] = data

        if data.get("schema_version") != 1:
            errors.append(f"{block}: schema_version 必须为 1")
        if data.get("block") != block:
            errors.append(
                f"{block}: block 字段应为 {block}，实际为 {data.get('block')}"
            )
        if data.get("status") not in {"ok", "partial", "failed"}:
            errors.append(f"{block}: status 非法: {data.get('status')}")
        if not str(data.get("artifact") or "").strip():
            errors.append(f"{block}: 缺少 artifact")

        coverage = data.get("coverage")
        if not isinstance(coverage, dict):
            errors.append(f"{block}: coverage 必须是对象")
            coverage = {}
        counts = {}
        for key in ("checked", "triggered", "untriggered", "pending"):
            value = coverage.get(key)
            if not _is_non_negative_int(value):
                errors.append(f"{block}.coverage.{key} 必须是非负整数")
                value = 0
            counts[key] = value
        if (
            counts["triggered"]
            + counts["untriggered"]
            + counts["pending"]
            != counts["checked"]
        ):
            errors.append(
                f"{block}: coverage 分类计数之和必须等于 checked "
                f"({counts['triggered']}+{counts['untriggered']}+"
                f"{counts['pending']} != {counts['checked']})"
            )

        risks = data.get("risks")
        if not isinstance(risks, list):
            errors.append(f"{block}: risks 必须是数组")
            risks = []
        risk_triggered = 0
        risk_pending = 0
        for idx, item in enumerate(risks):
            _validate_risk(
                item,
                where=f"{block}.risks[{idx}]",
                errors=errors,
            )
            if isinstance(item, dict):
                if item.get("status") in {"hit", "tendency"}:
                    risk_triggered += 1
                elif item.get("status") == "pending":
                    risk_pending += 1
        if risk_triggered != counts["triggered"]:
            errors.append(
                f"{block}: risks 中命中/倾向数量 {risk_triggered} "
                f"与 coverage.triggered {counts['triggered']} 不一致"
            )
        if risk_pending != counts["pending"]:
            errors.append(
                f"{block}: risks 中待验证数量 {risk_pending} "
                f"与 coverage.pending {counts['pending']} 不一致"
            )

        for key in ("exceptions", "external", "handoff", "missing"):
            if not isinstance(data.get(key), list):
                errors.append(f"{block}: {key} 必须是数组")
        exceptions = data.get("exceptions")
        for idx, item in enumerate(exceptions if isinstance(exceptions, list) else []):
            _validate_risk(
                item,
                where=f"{block}.exceptions[{idx}]",
                errors=errors,
            )

    cross = blocks.get("cross_statement")
    if cross:
        loops = cross.get("loops")
        if not isinstance(loops, list) or len(loops) != 4:
            errors.append("cross_statement: loops 必须恰好包含 4 条闭环")
        else:
            for idx, item in enumerate(loops):
                if not isinstance(item, dict):
                    errors.append(f"cross_statement.loops[{idx}]: 必须是对象")
                    continue
                if not str(item.get("name") or "").strip():
                    errors.append(f"cross_statement.loops[{idx}]: 缺少 name")
                if item.get("status") not in LOOP_STATUSES:
                    errors.append(
                        f"cross_statement.loops[{idx}]: status 非法"
                    )
                if not str(item.get("reason") or "").strip():
                    errors.append(f"cross_statement.loops[{idx}]: 缺少 reason")
        premises = cross.get("premises")
        if not isinstance(premises, dict):
            errors.append("cross_statement: premises 必须是对象")
        else:
            for key in (
                "profit_truth",
                "profit_sustainability",
                "capital_intensity",
            ):
                if not str(premises.get(key) or "").strip():
                    errors.append(f"cross_statement.premises: 缺少 {key}")
        if not str(cross.get("dupont") or "").strip():
            errors.append("cross_statement: 缺少 dupont")
        rating = cross.get("rating")
        if not isinstance(rating, dict):
            errors.append("cross_statement: rating 必须是对象")
        else:
            for key in ("level", "reason", "thesis"):
                if not str(rating.get(key) or "").strip():
                    errors.append(f"cross_statement.rating: 缺少 {key}")

    partial = [
        block for block, data in blocks.items()
        if data.get("status") != "ok"
    ]
    if partial:
        warnings.append(
            "以下交接单状态不是 ok，最终报告必须标部分待验证: "
            + ", ".join(sorted(partial))
        )

    return {
        "status": "ok" if not errors else "incomplete",
        "handoff_dir": directory.as_posix(),
        "expected_blocks": expected,
        "loaded_blocks": sorted(blocks),
        "errors": errors,
        "warnings": warnings,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--handoff-dir",
        required=True,
        help="包含待校验 *.handoff.json 的目录",
    )
    parser.add_argument(
        "--blocks",
        default="",
        help=(
            "本次必须校验的 block，逗号分隔；局部分析传实际块 + "
            "cross_statement，留空则要求全部六块"
        ),
    )
    args = parser.parse_args()
    blocks = [
        item.strip()
        for item in args.blocks.split(",")
        if item.strip()
    ] or None
    result = validate_handoffs(Path(args.handoff_dir), blocks)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    # 校验不通过也是可解析的领域结果，不应被工具层包装成脚本执行异常。
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
