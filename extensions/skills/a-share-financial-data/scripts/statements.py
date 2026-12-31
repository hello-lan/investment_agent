"""A股年报三大报表原子取数。

本模块只负责「把东财报表的原始行按年报取出来」，不做任何派生指标：
毛利率、ROE、生产资产占比等口径一律由调用方（如 multi-year-trend）自己组合。
新增指标时不需要改这里，除非需要暴露一个此前未收录的原始字段。

对外接口：
- FIELDS                                字段目录：{报表: {字段键: {"col","label"}}}
- fetch_annual(symbol, years, statements) 取年报原始值（元），同步阻塞
- fetch_dividends(symbol)                取分红历史原始行，同步阻塞
"""

from __future__ import annotations

import contextlib
import io
import math

# ── 字段目录 ──────────────────────────────────────────────────
# 键为对外稳定字段名，值为东财列名与中文名。
# 调用方只依赖这里的字段键，东财列名变化时只改这一处。
FIELDS: dict[str, dict[str, dict[str, str]]] = {
    "balance": {
        "total_assets": {"col": "TOTAL_ASSETS", "label": "资产总计"},
        "total_liabilities": {"col": "TOTAL_LIABILITIES", "label": "负债合计"},
        "total_current_assets": {"col": "TOTAL_CURRENT_ASSETS", "label": "流动资产合计"},
        "total_noncurrent_assets": {"col": "TOTAL_NONCURRENT_ASSETS", "label": "非流动资产合计"},
        "total_parent_equity": {"col": "TOTAL_PARENT_EQUITY", "label": "归属于母公司股东权益合计"},
        "monetaryfunds": {"col": "MONETARYFUNDS", "label": "货币资金"},
        "accounts_rece": {"col": "ACCOUNTS_RECE", "label": "应收账款"},
        "note_accounts_rece": {"col": "NOTE_ACCOUNTS_RECE", "label": "应收票据"},
        "prepayment": {"col": "PREPAYMENT", "label": "预付款项"},
        "inventory": {"col": "INVENTORY", "label": "存货"},
        "fixed_asset": {"col": "FIXED_ASSET", "label": "固定资产"},
        "cip": {"col": "CIP", "label": "在建工程"},
        "project_material": {"col": "PROJECT_MATERIAL", "label": "工程物资"},
        "fixed_asset_disposal": {"col": "FIXED_ASSET_DISPOSAL", "label": "固定资产清理"},
        "intangible_asset": {"col": "INTANGIBLE_ASSET", "label": "无形资产"},
        "develop_expense": {"col": "DEVELOP_EXPENSE", "label": "开发支出"},
        "useright_asset": {"col": "USERIGHT_ASSET", "label": "使用权资产"},
        "long_prepaid_expense": {"col": "LONG_PREPAID_EXPENSE", "label": "长期待摊费用"},
        "productive_biology_asset": {"col": "PRODUCTIVE_BIOLOGY_ASSET", "label": "生产性生物资产"},
        "oil_gas_asset": {"col": "OIL_GAS_ASSET", "label": "油气资产"},
        "goodwill": {"col": "GOODWILL", "label": "商誉"},
        "short_loan": {"col": "SHORT_LOAN", "label": "短期借款"},
        "short_bond_payable": {"col": "SHORT_BOND_PAYABLE", "label": "应付短期债券"},
        "short_fin_payable": {"col": "SHORT_FIN_PAYABLE", "label": "应付短期融资"},
        "trade_finliab": {"col": "TRADE_FINLIAB", "label": "交易性金融负债"},
        "derive_finliab": {"col": "DERIVE_FINLIAB", "label": "衍生金融负债"},
        "long_loan": {"col": "LONG_LOAN", "label": "长期借款"},
        "bond_payable": {"col": "BOND_PAYABLE", "label": "应付债券"},
        "noncurrent_liab_1year": {"col": "NONCURRENT_LIAB_1YEAR", "label": "一年内到期的非流动负债"},
        "lease_liab": {"col": "LEASE_LIAB", "label": "租赁负债"},
    },
    "income": {
        "total_operate_income": {"col": "TOTAL_OPERATE_INCOME", "label": "营业总收入"},
        "operate_income": {"col": "OPERATE_INCOME", "label": "营业收入"},
        "total_operate_cost": {"col": "TOTAL_OPERATE_COST", "label": "营业总成本"},
        "operate_cost": {"col": "OPERATE_COST", "label": "营业成本"},
        "research_expense": {"col": "RESEARCH_EXPENSE", "label": "研发费用"},
        "finance_expense": {"col": "FINANCE_EXPENSE", "label": "财务费用"},
        "fe_interest_expense": {"col": "FE_INTEREST_EXPENSE", "label": "财务费用-利息支出"},
        "fe_interest_income": {"col": "FE_INTEREST_INCOME", "label": "财务费用-利息收入"},
        "operate_profit": {"col": "OPERATE_PROFIT", "label": "营业利润"},
        "total_profit": {"col": "TOTAL_PROFIT", "label": "利润总额"},
        "income_tax": {"col": "INCOME_TAX", "label": "所得税费用"},
        "netprofit": {"col": "NETPROFIT", "label": "净利润"},
        "parent_netprofit": {"col": "PARENT_NETPROFIT", "label": "归属于母公司股东的净利润"},
        "deduct_parent_netprofit": {"col": "DEDUCT_PARENT_NETPROFIT", "label": "扣非归母净利润"},
    },
    "cashflow": {
        "sales_services": {"col": "SALES_SERVICES", "label": "销售商品、提供劳务收到的现金"},
        "total_operate_inflow": {"col": "TOTAL_OPERATE_INFLOW", "label": "经营活动现金流入小计"},
        "total_operate_outflow": {"col": "TOTAL_OPERATE_OUTFLOW", "label": "经营活动现金流出小计"},
        "netcash_operate": {"col": "NETCASH_OPERATE", "label": "经营活动产生的现金流量净额"},
        "invest_pay_cash": {"col": "INVEST_PAY_CASH", "label": "投资支付的现金"},
        "construct_long_asset": {"col": "CONSTRUCT_LONG_ASSET", "label": "购建固定资产、无形资产和其他长期资产支付的现金"},
        "total_invest_inflow": {"col": "TOTAL_INVEST_INFLOW", "label": "投资活动现金流入小计"},
        "total_invest_outflow": {"col": "TOTAL_INVEST_OUTFLOW", "label": "投资活动现金流出小计"},
        "netcash_invest": {"col": "NETCASH_INVEST", "label": "投资活动产生的现金流量净额"},
        "receive_loan_cash": {"col": "RECEIVE_LOAN_CASH", "label": "取得借款收到的现金"},
        "pay_debt_cash": {"col": "PAY_DEBT_CASH", "label": "偿还债务支付的现金"},
        "assign_dividend_porfit": {"col": "ASSIGN_DIVIDEND_PORFIT", "label": "分配股利、利润或偿付利息支付的现金"},
        "subsidiary_pay_dividend": {"col": "SUBSIDIARY_PAY_DIVIDEND", "label": "子公司支付给少数股东的股利"},
        "netcash_finance": {"col": "NETCASH_FINANCE", "label": "筹资活动产生的现金流量净额"},
        "cce_add": {"col": "CCE_ADD", "label": "现金及现金等价物净增加额"},
        "begin_cce": {"col": "BEGIN_CCE", "label": "期初现金及现金等价物余额"},
        "end_cce": {"col": "END_CCE", "label": "期末现金及现金等价物余额"},
        "fa_ir_depr": {"col": "FA_IR_DEPR", "label": "固定资产折旧"},
        "ia_amortize": {"col": "IA_AMORTIZE", "label": "无形资产摊销"},
    },
}

STATEMENT_LABELS = {
    "balance": "资产负债表",
    "income": "利润表",
    "cashflow": "现金流量表",
}


def em_symbol(code: str) -> str:
    """600519 → SH600519；000001 → SZ000001。"""
    code = str(code).strip()
    if code.upper().startswith(("SH", "SZ", "BJ")):
        return code.upper()
    if code.startswith("6"):
        return f"SH{code}"
    if code.startswith(("0", "3")):
        return f"SZ{code}"
    if code.startswith(("4", "8")):
        return f"BJ{code}"
    return code


def _safe_float(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def _report_date(value) -> str:
    return str(value or "")[:10]


def _annual_rows(df) -> dict:
    """保留年报行（REPORT_TYPE 为年报或日期以 -12-31 结尾），按日期升序去重。"""
    if df is None or len(df) == 0:
        return {}
    collected: dict = {}
    for _, row in df.iterrows():
        date = _report_date(row.get("REPORT_DATE"))
        if not date:
            continue
        if str(row.get("REPORT_TYPE") or "") != "年报" and not date.endswith("-12-31"):
            continue
        collected[date] = row
    return dict(sorted(collected.items()))


def _stock_name(*frames) -> str:
    for df in frames:
        if df is None or len(df) == 0 or "SECURITY_NAME_ABBR" not in df.columns:
            continue
        for value in df["SECURITY_NAME_ABBR"]:
            text = str(value).strip()
            if text and text.lower() != "nan":
                return text
    return ""


def _em_fetchers():
    import akshare as ak

    return {
        "balance": ak.stock_balance_sheet_by_report_em,
        "income": ak.stock_profit_sheet_by_report_em,
        "cashflow": ak.stock_cash_flow_sheet_by_report_em,
    }


def fetch_annual(
    symbol: str,
    years: int,
    statements: list[str] | None = None,
) -> dict:
    """取最近 `years` 期年报原始值（单位：元）。

    返回 {"symbol","name","rows":[{"year","report_date",<报表>:{字段:值}}],"warnings":[],"errors":{}}
    rows 按年份升序；缺失字段为 None，不补 0。
    """
    statement_keys = [
        key for key in (statements or list(FIELDS)) if key in FIELDS
    ] or list(FIELDS)
    years = max(1, int(years))

    fetchers = _em_fetchers()
    frames: dict = {}
    errors: dict = {}
    # 屏蔽 akshare 的 tqdm 进度条，否则会写进 stdout/stderr 污染 JSON
    with contextlib.redirect_stderr(io.StringIO()):
        for key in statement_keys:
            try:
                frames[key] = fetchers[key](em_symbol(symbol))
            except Exception as exc:  # 单表失败不整体失败
                errors[key] = str(exc)

    annual = {key: _annual_rows(df) for key, df in frames.items()}
    warnings: list[str] = [
        f"{STATEMENT_LABELS.get(key, key)}获取失败: {message}"
        for key, message in errors.items()
    ]

    dates = sorted({date for rows in annual.values() for date in rows})
    if not dates:
        return {
            "symbol": str(symbol),
            "name": "",
            "years_requested": years,
            "annual_periods": 0,
            "period_range": "",
            "rows": [],
            "warnings": warnings or ["未获取到任何年报数据"],
            "errors": errors,
        }

    display_dates = dates[-years:]
    rows = []
    for date in display_dates:
        record: dict = {"year": date[:4], "report_date": date}
        for key in statement_keys:
            source = annual.get(key, {}).get(date)
            if source is None:
                record[key] = None
                continue
            record[key] = {
                field: _safe_float(source.get(meta["col"]))
                for field, meta in FIELDS[key].items()
            }
        rows.append(record)

    return {
        "symbol": str(symbol),
        "name": _stock_name(frames.get("balance"), frames.get("income"), frames.get("cashflow")),
        "years_requested": years,
        "annual_periods": len(rows),
        "period_range": f"{rows[0]['year']}-{rows[-1]['year']}" if rows else "",
        "rows": rows,
        "warnings": warnings,
        "errors": errors,
    }


def fetch_dividends(symbol: str) -> dict:
    """取分红历史原始行（不聚合）。"""
    import akshare as ak

    try:
        with contextlib.redirect_stderr(io.StringIO()):
            df = ak.stock_fhps_detail_em(symbol=str(symbol).strip())
    except Exception as exc:
        return {"rows": [], "error": str(exc)}

    if df is None or len(df) == 0:
        return {"rows": [], "error": "no dividend history"}

    rows = []
    for _, row in df.iterrows():
        record = {}
        for column in df.columns:
            value = row.get(column)
            if isinstance(value, (int, float)):
                record[str(column)] = _safe_float(value)
            else:
                record[str(column)] = None if str(value) == "NaT" else str(value)
        rows.append(record)
    return {"rows": rows, "error": ""}
