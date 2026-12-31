#!/usr/bin/env python3
"""连续多年财务趋势 —— 口径组合层。

数据来自 a-share-financial-data 的原子取数（statements.py，只给报表原始字段），
本脚本负责「口径」：把原始字段组合成要展示的指标分组。

新增一个指标时只需要在本文件加一个 @group(...) 函数，不需要改数据技能。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

# ── 定位数据技能 ──────────────────────────────────────────────


def _project_root() -> Path:
    raw = os.environ.get("IA_PROJECT_ROOT", "").strip()
    if raw:
        return Path(raw).resolve()
    # scripts/compute_trend.py → scripts → multi-year-trend → skills → extensions → 项目根
    return Path(__file__).resolve().parents[4]


_PROJECT_ROOT = _project_root()
_DATA_SCRIPTS = _PROJECT_ROOT / "extensions" / "skills" / "a-share-financial-data" / "scripts"
if str(_DATA_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_DATA_SCRIPTS))

import statements  # noqa: E402  原子取数模块（同项目内的数据技能）

YI = 1e8

# ── 通用工具 ──────────────────────────────────────────────────


def _dp(part: dict | None, field: str):
    if not part:
        return None
    return part.get(field)


def _sum(part: dict | None, fields) -> float | None:
    if not part:
        return None
    values = [part.get(field) for field in fields]
    values = [v for v in values if v is not None]
    return sum(values) if values else None


def _yi(value, digits: int = 2):
    return None if value is None else round(value / YI, digits)


def _div(numerator, denominator, digits: int = 2):
    if numerator is None or denominator is None or denominator == 0:
        return None
    return round(numerator / denominator, digits)


def _pct(numerator, denominator, digits: int = 2):
    value = _div(numerator, denominator, digits + 2)
    return None if value is None else round(value * 100, digits)


# ── 指标分组注册表 ────────────────────────────────────────────
# 每个分组 = 一个 compute 函数 + 列定义；compute 返回 {列key: 值}。
# 加指标：复制一个 @group(...) 函数即可，SKILL.md 里补一段说明。

GROUPS: list[dict] = []


def group(group_id: str, title: str, columns: list[dict]):
    def decorator(func):
        GROUPS.append(
            {"id": group_id, "title": title, "columns": columns, "compute": func}
        )
        return func

    return decorator


def col(key: str, label: str, kind: str = "num", digits: int = 2) -> dict:
    """kind: yi=亿元 / pct=百分数 / ratio=小数 / num=普通数值。"""
    return {"key": key, "label": label, "kind": kind, "digits": digits}


class Ctx:
    """单个年份的计算上下文。"""

    def __init__(self, row: dict, prev: dict | None, dividends: dict, notes: list):
        self.row = row
        self.prev = prev
        self.dividends = dividends
        self.notes = notes

    def note(self, message: str) -> None:
        if message not in self.notes:
            self.notes.append(message)

    @property
    def balance(self):
        return self.row.get("balance")

    @property
    def prev_balance(self):
        return self.prev.get("balance") if self.prev else None

    @property
    def income(self):
        return self.row.get("income")

    @property
    def cashflow(self):
        return self.row.get("cashflow")

    @property
    def year(self) -> str:
        return self.row.get("year", "")


# 生产资产近似口径：不扣商誉、不扣土地使用权
PRODUCTION_ASSET_FIELDS = (
    "fixed_asset",
    "cip",
    "project_material",
    "fixed_asset_disposal",
    "intangible_asset",
    "develop_expense",
    "useright_asset",
    "long_prepaid_expense",
    "productive_biology_asset",
    "oil_gas_asset",
)

# 有息负债口径
INTEREST_DEBT_FIELDS = (
    "short_loan",
    "short_bond_payable",
    "short_fin_payable",
    "trade_finliab",
    "derive_finliab",
    "long_loan",
    "bond_payable",
    "noncurrent_liab_1year",
    "lease_liab",
)


@group(
    "production_asset_ratio",
    "生产资产 / 总资产",
    [
        col("production_asset", "生产资产(亿)", "yi"),
        col("total_assets", "总资产(亿)", "yi"),
        col("production_asset_ratio", "占比(%)", "pct"),
    ],
)
def _group_production_asset_ratio(ctx: Ctx) -> dict:
    production_asset = _sum(ctx.balance, PRODUCTION_ASSET_FIELDS)
    total_assets = _dp(ctx.balance, "total_assets")
    return {
        "production_asset": _yi(production_asset),
        "total_assets": _yi(total_assets),
        "production_asset_ratio": _pct(production_asset, total_assets),
    }


@group(
    "gross_margin",
    "毛利率",
    [
        col("revenue", "营业收入(亿)", "yi"),
        col("operating_cost", "营业成本(亿)", "yi"),
        col("gross_profit", "毛利润(亿)", "yi"),
        col("gross_margin", "毛利率(%)", "pct"),
    ],
)
def _group_gross_margin(ctx: Ctx) -> dict:
    revenue = _dp(ctx.income, "operate_income")
    if revenue is None:
        revenue = _dp(ctx.income, "total_operate_income")
    operating_cost = _dp(ctx.income, "operate_cost")
    gross_profit = None
    if revenue is not None and operating_cost is not None:
        gross_profit = revenue - operating_cost
    return {
        "revenue": _yi(revenue),
        "operating_cost": _yi(operating_cost),
        "gross_profit": _yi(gross_profit),
        "gross_margin": _pct(gross_profit, revenue),
    }


@group(
    "roe",
    "ROE（归母净利润 / 平均归母净资产）",
    [
        col("parent_net_profit", "归母净利润(亿)", "yi"),
        col("avg_parent_equity", "平均归母净资产(亿)", "yi"),
        col("roe", "ROE(%)", "pct"),
    ],
)
def _group_roe(ctx: Ctx) -> dict:
    parent_net_profit = _dp(ctx.income, "parent_netprofit")
    equity_end = _dp(ctx.balance, "total_parent_equity")
    equity_begin = _dp(ctx.prev_balance, "total_parent_equity")
    if equity_end is not None and equity_begin is not None:
        average_equity = (equity_end + equity_begin) / 2
    else:
        average_equity = equity_end
        if equity_end is not None:
            ctx.note(f"{ctx.year} 缺少上年归母净资产，ROE 改按期末净资产计算")
    return {
        "parent_net_profit": _yi(parent_net_profit),
        "avg_parent_equity": _yi(average_equity),
        "roe": _pct(parent_net_profit, average_equity),
    }


@group(
    "net_profit_vs_cfo",
    "净利润 vs 经营活动现金流",
    [
        col("net_profit", "净利润(亿)", "yi"),
        col("operating_cf", "经营现金流净额(亿)", "yi"),
        col("cfnp", "经营现金流/净利润", "ratio"),
    ],
)
def _group_net_profit_vs_cfo(ctx: Ctx) -> dict:
    net_profit = _dp(ctx.income, "netprofit")
    operating_cf = _dp(ctx.cashflow, "netcash_operate")
    return {
        "net_profit": _yi(net_profit),
        "operating_cf": _yi(operating_cf),
        "cfnp": _div(operating_cf, net_profit),
    }


@group(
    "sales_cash_vs_revenue",
    "销售商品提供劳务收到的现金 vs 营业收入",
    [
        col("sales_cash", "销售收现(亿)", "yi"),
        col("revenue", "营业收入(亿)", "yi"),
        col("sales_cash_ratio", "收现比", "ratio"),
    ],
)
def _group_sales_cash_vs_revenue(ctx: Ctx) -> dict:
    sales_cash = _dp(ctx.cashflow, "sales_services")
    revenue = _dp(ctx.income, "operate_income")
    if revenue is None:
        revenue = _dp(ctx.income, "total_operate_income")
    return {
        "sales_cash": _yi(sales_cash),
        "revenue": _yi(revenue),
        "sales_cash_ratio": _div(sales_cash, revenue),
    }


@group(
    "cash_capex_dividend_debt",
    "现金余额 / 投资支出 / 现金分红 / 有息负债",
    [
        col("cash_balance", "现金余额(亿)", "yi"),
        col("capex", "投资支出(亿)", "yi"),
        col("cash_dividend", "现金分红(亿)", "yi"),
        col("interest_debt", "有息负债(亿)", "yi"),
        col("dividend_payout", "分红/净利润(%)", "pct"),
        col("cash_to_debt", "现金/有息负债", "ratio"),
        col("debt_to_assets", "有息负债/总资产(%)", "pct"),
    ],
)
def _group_cash_capex_dividend_debt(ctx: Ctx) -> dict:
    cash_balance = _dp(ctx.cashflow, "end_cce")
    if cash_balance is None:
        cash_balance = _dp(ctx.balance, "monetaryfunds")
        if cash_balance is not None:
            ctx.note(f"{ctx.year} 缺期末现金及现金等价物余额，现金余额回退为货币资金")

    capex = _dp(ctx.cashflow, "construct_long_asset")
    cash_dividend = ctx.dividends.get(ctx.year)
    if cash_dividend is None:
        cash_dividend = _dp(ctx.cashflow, "assign_dividend_porfit")
        if cash_dividend is not None:
            ctx.note(
                f"{ctx.year} 缺分红历史金额，现金分红回退为现金流量表"
                "「分配股利、利润或偿付利息支付的现金」（含利息）"
            )

    interest_debt = _sum(ctx.balance, INTEREST_DEBT_FIELDS)
    net_profit = _dp(ctx.income, "netprofit")
    total_assets = _dp(ctx.balance, "total_assets")

    return {
        "cash_balance": _yi(cash_balance),
        "capex": _yi(capex),
        "cash_dividend": _yi(cash_dividend),
        "interest_debt": _yi(interest_debt),
        "dividend_payout": _pct(cash_dividend, net_profit),
        "cash_to_debt": _div(cash_balance, interest_debt),
        "debt_to_assets": _pct(interest_debt, total_assets),
    }


# ── 分红金额（口径在本 Skill，不在数据技能）────────────────────


def _dividend_by_year(dividend_rows: list[dict]) -> dict:
    """同一自然年的中期 + 年度分红累加：金额 = (每10股派现 / 10) * 总股本。"""
    totals: dict = {}
    for row in dividend_rows or []:
        period = str(row.get("报告期") or "")[:10]
        if not period:
            continue
        ratio = row.get("现金分红-现金分红比例")
        shares = row.get("总股本")
        if not isinstance(ratio, (int, float)) or not isinstance(shares, (int, float)):
            continue
        if ratio <= 0 or shares <= 0:
            continue
        year = period[:4]
        totals[year] = totals.get(year, 0.0) + ratio / 10.0 * shares
    return totals


# ── 主流程 ────────────────────────────────────────────────────


async def build_trend(symbol: str, years: int) -> dict:
    years = max(1, min(int(years), 10))
    notes: list[str] = []

    # 多取一期，用于 ROE 的期初净资产
    payload, dividend_payload = await asyncio.gather(
        asyncio.to_thread(statements.fetch_annual, symbol, years + 1),
        asyncio.to_thread(statements.fetch_dividends, symbol),
    )

    notes.extend(payload.get("warnings", []))
    if dividend_payload.get("error"):
        notes.append(f"分红历史获取失败: {dividend_payload['error']}")

    dividends = _dividend_by_year(dividend_payload.get("rows", []))

    rows = [
        row
        for row in payload.get("rows", [])
        if row.get("balance") or row.get("income") or row.get("cashflow")
    ]
    display_rows = rows[-years:]

    groups_out = []
    offset = len(rows) - len(display_rows)
    for spec in GROUPS:
        series = []
        for index, row in enumerate(display_rows):
            absolute_index = offset + index
            prev = rows[absolute_index - 1] if absolute_index > 0 else None
            ctx = Ctx(row, prev, dividends, notes)
            values = spec["compute"](ctx)
            series.append({"year": ctx.year, **values})
        groups_out.append(
            {
                "id": spec["id"],
                "title": spec["title"],
                "columns": spec["columns"],
                "rows": series,
            }
        )

    return {
        "symbol": payload.get("symbol", symbol),
        "name": payload.get("name", ""),
        "years_requested": years,
        "period_range": (
            f"{display_rows[0]['year']}-{display_rows[-1]['year']}"
            if display_rows
            else ""
        ),
        "annual_periods": len(display_rows),
        "units": {"amount": "亿元", "ratio": "小数", "pct": "百分数"},
        "groups": groups_out,
        "notes": notes,
        "error": "" if display_rows else "no annual report data",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="A股连续多年财务趋势（口径组合层）")
    parser.add_argument("--symbol", required=True, help="股票代码，如 600519")
    parser.add_argument("--years", type=int, default=5, help="年报年数，默认 5，上限 10")
    args = parser.parse_args()

    try:
        result = asyncio.run(build_trend(args.symbol, args.years))
    except Exception as exc:  # 取数失败如实返回，不伪造数据
        result = {
            "symbol": args.symbol,
            "groups": [],
            "notes": [],
            "error": str(exc),
        }
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
