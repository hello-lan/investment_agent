#!/usr/bin/env python3
"""A股上市公司行情与财务数据查询脚本。"""

import argparse
import asyncio
import inspect
import json
import math
import os
import time
from datetime import datetime, timedelta
from pathlib import Path

_PEER_COUNT_MAX = 10
_KLINE_COUNT_MAX = 120

# AKShare 行情/指数表常见中文列 → 统一英文字段
_OHLCV_COL_MAP = {
    "日期": "date",
    "开盘": "open",
    "收盘": "close",
    "最高": "high",
    "最低": "low",
    "成交量": "volume",
    "成交额": "amount",
}


def _run_sync(func, *args, **kwargs):
    """在线程池中执行同步函数，避免阻塞事件循环（AKShare 不支持 async）。"""
    loop = asyncio.get_event_loop()
    return loop.run_in_executor(None, lambda: func(*args, **kwargs))


def _em_symbol(code: str) -> str:
    if code.startswith("6"):
        return f"SH{code}"
    if code.startswith(("0", "3")):
        return f"SZ{code}"
    return code


def _sina_symbol(code: str) -> str:
    """个股纯数字代码 → 新浪/腾讯前缀（sh600519 / sz000001）。"""
    s = str(code).strip().lower()
    if s.startswith(("sh", "sz")):
        return s
    if s.startswith(("6", "5", "9")):  # 沪市 A/B/基金常见
        return f"sh{s}"
    if s.startswith(("0", "1", "2", "3")):  # 深市个股
        return f"sz{s}"
    return f"sh{s}"


def _sina_index_symbol(code: str) -> str:
    """指数代码 → 新浪前缀。注意：000001 是上证指数(sh)，不是平安银行(sz)。"""
    s = str(code).strip().lower()
    if s.startswith(("sh", "sz")):
        return s
    # 深证系列指数多为 399xxx；其余常见宽基/上证系列走 sh
    if s.startswith("399"):
        return f"sz{s}"
    return f"sh{s}"


def _bypass_broken_proxy() -> None:
    """绕过本机失效系统代理（常见于 127.0.0.1 本地代理未启动）。"""
    os.environ.setdefault("NO_PROXY", "*")
    os.environ.setdefault("no_proxy", "*")
    for key in (
        "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
        "http_proxy", "https_proxy", "all_proxy",
    ):
        os.environ.pop(key, None)


def _safe_float(v):
    try:
        f = float(v)
        if math.isnan(f) or math.isinf(f):
            return None
        return f
    except (TypeError, ValueError):
        return None


def _clamp_peer_count(peer_count: int) -> int:
    return max(1, min(int(peer_count), _PEER_COUNT_MAX))


def _clamp_kline_count(count: int, default: int = 30) -> int:
    try:
        n = int(count)
    except (TypeError, ValueError):
        n = default
    return max(1, min(n, _KLINE_COUNT_MAX))


def _normalize_ohlcv_df(df):
    """统一列名为 date/open/high/low/close/volume/amount，并规范日期字符串。"""
    import pandas as pd

    out = df.copy()
    out.columns = [str(c).strip() for c in out.columns]
    rename = {c: _OHLCV_COL_MAP[c] for c in out.columns if c in _OHLCV_COL_MAP}
    out = out.rename(columns=rename)
    # 腾讯接口常用 amount 表示成交量（手），无 volume 时回填
    if "volume" not in out.columns and "amount" in out.columns:
        out["volume"] = out["amount"]
    keep = [c for c in ("date", "open", "high", "low", "close", "volume", "amount") if c in out.columns]
    out = out[keep]
    out["date"] = out["date"].map(lambda x: str(x).strip()[:10])
    for col in ("open", "high", "low", "close", "volume", "amount"):
        if col in out.columns:
            out[col] = pd.to_numeric(out[col], errors="coerce")
    out = out.dropna(subset=["date", "open", "high", "low", "close"])
    return out.reset_index(drop=True)


def _resample_ohlcv(df, period: str):
    """由日线重采样为周/月线（东财不可用时的回退路径）。"""
    import pandas as pd

    if period == "daily":
        return df
    work = _normalize_ohlcv_df(df)
    work["date"] = pd.to_datetime(work["date"], errors="coerce")
    work = work.dropna(subset=["date"]).set_index("date").sort_index()
    rule = "W-FRI" if period == "weekly" else "ME"
    agg = {"open": "first", "high": "max", "low": "min", "close": "last"}
    if "volume" in work.columns:
        agg["volume"] = "sum"
    if "amount" in work.columns:
        agg["amount"] = "sum"
    out = work.resample(rule).agg(agg).dropna(subset=["open", "high", "low", "close"])
    out = out.reset_index()
    out["date"] = out["date"].dt.strftime("%Y-%m-%d")
    return out


def _ohlcv_rows_from_df(df) -> list:
    """将行情 DataFrame 转为统一 OHLCV 行列表，无效行跳过。"""
    df = _normalize_ohlcv_df(df)
    rows = []
    for _, row in df.iterrows():
        date_str = str(row.get("date") or "").strip()[:10]
        if not date_str:
            continue
        open_v = _safe_float(row.get("open"))
        high_v = _safe_float(row.get("high"))
        low_v = _safe_float(row.get("low"))
        close_v = _safe_float(row.get("close"))
        if None in (open_v, high_v, low_v, close_v):
            continue
        rows.append({
            "date": date_str,
            "open": open_v,
            "high": high_v,
            "low": low_v,
            "close": close_v,
            "volume": _safe_float(row.get("volume")),
            "amount": _safe_float(row.get("amount")),
        })
    return rows


def _format_ohlcv_payload(
    *,
    symbol: str,
    period: str,
    adjust: str | None,
    rows: list,
    fmt: str,
    df_table,
    source: str | None = None,
) -> str:
    if str(fmt).lower() == "json":
        payload = {
            "symbol": symbol,
            "period": period,
            "count": len(rows),
            "rows": rows,
        }
        if adjust is not None:
            payload["adjust"] = adjust
        if source:
            payload["source"] = source
        return json.dumps(payload, ensure_ascii=False, indent=2)
    return df_table.to_string(index=False)


def _fetch_stock_ohlcv_df(symbol: str, period: str, count: int):
    """个股 K 线：东财 → 新浪日线(+重采样) → 腾讯日线(+重采样)。"""
    import akshare as ak

    _bypass_broken_proxy()
    errors: list[str] = []

    try:
        df = ak.stock_zh_a_hist(symbol=symbol, period=period, adjust="qfq")
        df = _normalize_ohlcv_df(df).tail(count)
        if df.empty:
            raise RuntimeError("empty dataframe")
        return df, "eastmoney", "qfq"
    except Exception as e:
        errors.append(f"eastmoney:{type(e).__name__}")

    # 回退源仅有日线，周/月由日线重采样
    need_daily = count if period == "daily" else count * (5 if period == "weekly" else 22) + 30
    prefixed = _sina_symbol(symbol)

    try:
        df = ak.stock_zh_a_daily(symbol=prefixed, adjust="qfq")
        df = _normalize_ohlcv_df(df).tail(need_daily)
        df = _resample_ohlcv(df, period).tail(count)
        if df.empty:
            raise RuntimeError("empty dataframe")
        return df, "sina", "qfq"
    except Exception as e:
        errors.append(f"sina:{type(e).__name__}")

    try:
        df = ak.stock_zh_a_hist_tx(
            symbol=prefixed,
            start_date="19900101",
            end_date=datetime.now().strftime("%Y%m%d"),
            adjust="qfq",
        )
        df = _normalize_ohlcv_df(df).tail(need_daily)
        df = _resample_ohlcv(df, period).tail(count)
        if df.empty:
            raise RuntimeError("empty dataframe")
        return df, "tencent", "qfq"
    except Exception as e:
        errors.append(f"tencent:{type(e).__name__}")

    raise RuntimeError("全部行情源失败: " + " / ".join(errors))


def _fetch_index_ohlcv_df(symbol: str, count: int):
    """指数日线：东财 → 新浪 → 腾讯。"""
    import akshare as ak

    _bypass_broken_proxy()
    errors: list[str] = []
    prefixed = _sina_index_symbol(symbol)

    try:
        df = ak.index_zh_a_hist(symbol=symbol, period="daily")
        df = _normalize_ohlcv_df(df).tail(count)
        if df.empty:
            raise RuntimeError("empty dataframe")
        return df, "eastmoney"
    except Exception as e:
        errors.append(f"eastmoney:{type(e).__name__}")

    try:
        df = ak.stock_zh_index_daily(symbol=prefixed)
        df = _normalize_ohlcv_df(df).tail(count)
        if df.empty:
            raise RuntimeError("empty dataframe")
        return df, "sina"
    except Exception as e:
        errors.append(f"sina:{type(e).__name__}")

    try:
        df = ak.stock_zh_index_daily_tx(symbol=prefixed)
        df = _normalize_ohlcv_df(df).tail(count)
        if df.empty:
            raise RuntimeError("empty dataframe")
        return df, "tencent"
    except Exception as e:
        errors.append(f"tencent:{type(e).__name__}")

    raise RuntimeError("全部指数源失败: " + " / ".join(errors))


# 成分股各源可能的列名 → 统一字段
_CONS_CODE_COLS = ("成分券代码", "品种代码", "股票代码", "代码", "code")
_CONS_NAME_COLS = ("成分券名称", "品种名称", "股票名称", "名称", "name")
_CONS_WEIGHT_COLS = ("权重", "权重(%)", "weight")
_CONS_DATE_COLS = ("纳入日期", "日期", "入选日期", "include_date")


def _first_col(df, candidates: tuple[str, ...]):
    for c in candidates:
        if c in df.columns:
            return c
    return None


def _normalize_constituents_df(df):
    """统一为 code / name / weight / include_date。"""
    code_col = _first_col(df, _CONS_CODE_COLS)
    name_col = _first_col(df, _CONS_NAME_COLS)
    if not code_col:
        raise RuntimeError("成分股表缺少代码列")

    rows = []
    weight_col = _first_col(df, _CONS_WEIGHT_COLS)
    date_col = _first_col(df, _CONS_DATE_COLS)
    for _, r in df.iterrows():
        code = str(r[code_col]).strip()
        if not code or code.lower() == "nan":
            continue
        # 去掉可能的交易所前缀 / 小数点
        if "." in code:
            code = code.split(".")[0]
        code = code.zfill(6) if code.isdigit() else code
        name = str(r[name_col]).strip() if name_col else None
        if name and name.lower() == "nan":
            name = None
        weight = _safe_float(r[weight_col]) if weight_col else None
        include_date = None
        if date_col:
            raw = r[date_col]
            if raw is not None and str(raw).strip() and str(raw).lower() != "nan":
                include_date = str(raw).strip()[:10]
        rows.append(
            {
                "code": code,
                "name": name,
                "weight": weight,
                "include_date": include_date,
            }
        )
    return rows


def _fetch_index_constituents(symbol: str):
    """指数成分股：中证权重 → 中证名单 → 新浪。返回 (rows, source)。"""
    import akshare as ak

    _bypass_broken_proxy()
    symbol = str(symbol).strip()
    errors: list[str] = []

    try:
        df = ak.index_stock_cons_weight_csindex(symbol=symbol)
        if df is None or df.empty:
            raise RuntimeError("empty dataframe")
        rows = _normalize_constituents_df(df)
        if not rows:
            raise RuntimeError("empty rows")
        return rows, "csindex_weight"
    except Exception as e:
        errors.append(f"csindex_weight:{type(e).__name__}:{e}")

    try:
        df = ak.index_stock_cons_csindex(symbol=symbol)
        if df is None or df.empty:
            raise RuntimeError("empty dataframe")
        rows = _normalize_constituents_df(df)
        if not rows:
            raise RuntimeError("empty rows")
        return rows, "csindex"
    except Exception as e:
        errors.append(f"csindex:{type(e).__name__}:{e}")

    try:
        df = ak.index_stock_cons_sina(symbol=symbol)
        if df is None or df.empty:
            raise RuntimeError("empty dataframe")
        rows = _normalize_constituents_df(df)
        if not rows:
            raise RuntimeError("empty rows")
        return rows, "sina"
    except Exception as e:
        errors.append(f"sina:{type(e).__name__}:{e}")

    raise RuntimeError("全部成分股源失败: " + " / ".join(errors))


# ── 行情 / 基本信息 ──────────────────────────────────────────

async def _get_stock_info(symbol: str) -> str:
    import akshare as ak
    try:
        df = await _run_sync(ak.stock_individual_info_em, symbol=symbol)
        result = {row["item"]: row["value"] for _, row in df.iterrows()}
        return json.dumps(result, ensure_ascii=False, indent=2)
    except Exception as e:
        return f"获取股票信息失败: {e}"


async def _get_stock_price(
    symbol: str, period: str = "daily", count: int = 30, format: str = "table"
) -> str:
    try:
        count = _clamp_kline_count(count, 30)
        period = period if period in ("daily", "weekly", "monthly") else "daily"
        df, source, adjust = await _run_sync(_fetch_stock_ohlcv_df, symbol, period, count)
        rows = _ohlcv_rows_from_df(df)
        return _format_ohlcv_payload(
            symbol=symbol,
            period=period,
            adjust=adjust,
            rows=rows,
            fmt=format,
            df_table=df,
            source=source,
        )
    except Exception as e:
        return f"获取行情数据失败: {e}"


async def _get_stock_realtime(symbol: str) -> str:
    import akshare as ak
    try:
        df = await _run_sync(ak.stock_zh_a_spot_em)
        row = df[df["代码"] == symbol]
        if row.empty:
            return f"未找到股票 {symbol} 的实时数据"
        return row.iloc[0].to_json(force_ascii=False)
    except Exception as e:
        return f"获取实时行情失败: {e}"


async def _get_market_index(symbol: str, count: int = 20, format: str = "table") -> str:
    try:
        count = _clamp_kline_count(count, 20)
        df, source = await _run_sync(_fetch_index_ohlcv_df, symbol, count)
        rows = _ohlcv_rows_from_df(df)
        return _format_ohlcv_payload(
            symbol=symbol,
            period="daily",
            adjust=None,
            rows=rows,
            fmt=format,
            df_table=df,
            source=source,
        )
    except Exception as e:
        return f"获取指数数据失败: {e}"


async def _get_index_constituents(symbol: str, format: str = "table") -> str:
    """按指数代码返回最新成分股名单（优先含权重）。"""
    try:
        rows, source = await _run_sync(_fetch_index_constituents, symbol)
        payload = {
            "symbol": str(symbol).strip(),
            "count": len(rows),
            "source": source,
            "rows": rows,
        }
        if str(format).lower() == "json":
            return json.dumps(payload, ensure_ascii=False, indent=2)

        import pandas as pd

        summary = (
            f"指数 {payload['symbol']} 成分股共 {payload['count']} 只"
            f"（数据源: {source}）"
        )
        df = pd.DataFrame(rows)
        # 表格列顺序固定；无权重时仍保留列便于对齐
        cols = [c for c in ("code", "name", "weight", "include_date") if c in df.columns]
        return summary + "\n" + df[cols].to_string(index=False)
    except Exception as e:
        return f"获取指数成分股失败: {e}"


# ── 财务报表 / 估值 / 指标 ────────────────────────────────────

async def _get_income_statement(symbol: str) -> str:
    import akshare as ak
    try:
        df = await _run_sync(ak.stock_financial_report_sina, stock=symbol, symbol="利润表")
        df = df.head(8)
        return df.to_string(index=False)
    except Exception as e:
        return f"获取利润表失败: {e}"


async def _get_balance_sheet(symbol: str) -> str:
    import akshare as ak
    try:
        df = await _run_sync(ak.stock_financial_report_sina, stock=symbol, symbol="资产负债表")
        df = df.head(8)
        return df.to_string(index=False)
    except Exception as e:
        return f"获取资产负债表失败: {e}"


async def _get_cash_flow(symbol: str) -> str:
    import akshare as ak
    try:
        df = await _run_sync(ak.stock_financial_report_sina, stock=symbol, symbol="现金流量表")
        df = df.head(8)
        return df.to_string(index=False)
    except Exception as e:
        return f"获取现金流量表失败: {e}"


async def _get_valuation(symbol: str) -> str:
    import akshare as ak
    try:
        df = await _run_sync(ak.stock_zh_valuation_comparison_em, symbol=_em_symbol(symbol))
        return df.to_string(index=False)
    except Exception as e:
        return f"获取估值指标失败: {e}"


async def _get_financial_indicators(symbol: str) -> str:
    import akshare as ak
    try:
        df = await _run_sync(ak.stock_financial_analysis_indicator, symbol=symbol, start_year="2020")
        df = df.head(12)
        return df.to_string(index=False)
    except Exception as e:
        return f"获取财务指标失败: {e}"


# ── 年报原子取数（衍生 action）────────────────────────────────
# 只输出报表原始字段（单位：元），不做任何派生指标。
# 毛利率、ROE、生产资产占比等口径由调用方（如 multi-year-trend）自行组合。

_YEARS_MAX = 10


def _parse_statements(statement: str | None) -> list[str] | None:
    """把 --statement 解析为报表键列表；all 或空 → None（表示全部）。"""
    if not statement:
        return None
    parts = [p for p in str(statement).replace(" ", "").split(",") if p]
    if not parts or "all" in parts:
        return None
    invalid = [p for p in parts if p not in ("balance", "income", "cashflow")]
    if invalid:
        raise ValueError(f"未知报表: {', '.join(invalid)}（可选 balance/income/cashflow/all）")
    return parts


def _statements_module():
    """延迟导入同目录的原子取数模块。"""
    import statements

    return statements


async def _get_financial_statements(
    symbol: str,
    years: int = 5,
    statement: str = "all",
    fields: str | None = None,
) -> str:
    """年报三大报表原始字段（元）。不含任何派生指标。"""
    module = _statements_module()
    try:
        years = max(1, min(int(years), _YEARS_MAX))
    except (TypeError, ValueError):
        years = 5
    try:
        statement_keys = _parse_statements(statement)
    except ValueError as exc:
        return json.dumps({"error": str(exc)}, ensure_ascii=False, indent=2)

    try:
        payload = await _run_sync(module.fetch_annual, symbol, years, statement_keys)
    except Exception as exc:  # 依赖或网络异常，返回结构化错误而不是栈
        return json.dumps(
            {"symbol": symbol, "unit": "元", "rows": [], "error": str(exc)},
            ensure_ascii=False,
            indent=2,
        )

    field_filter = None
    if fields:
        field_filter = {item.strip() for item in str(fields).split(",") if item.strip()}

    catalog = {}
    for key in statement_keys or list(module.FIELDS):
        catalog[key] = {
            field: meta["label"]
            for field, meta in module.FIELDS[key].items()
            if field_filter is None or field in field_filter
        }

    rows = payload.get("rows", [])
    if field_filter is not None:
        for row in rows:
            for key, labels in catalog.items():
                if row.get(key) is None:
                    continue
                row[key] = {field: row[key].get(field) for field in labels}

    result = {
        "symbol": payload.get("symbol", symbol),
        "name": payload.get("name", ""),
        "years_requested": payload.get("years_requested", years),
        "annual_periods": payload.get("annual_periods", 0),
        "period_range": payload.get("period_range", ""),
        "unit": "元",
        "statement": statement_keys or ["balance", "income", "cashflow"],
        "fields": catalog,
        "rows": rows,
        "warnings": payload.get("warnings", []),
        "errors": payload.get("errors", {}),
    }
    return json.dumps(result, ensure_ascii=False, indent=2)


async def _list_financial_fields(symbol: str = "", statement: str = "all") -> str:
    """列出原子字段目录：报表 → 字段键 → 中文名。symbol 仅为兼容 CLI 必填参数。"""
    module = _statements_module()
    try:
        statement_keys = _parse_statements(statement) or list(module.FIELDS)
    except ValueError as exc:
        return json.dumps({"error": str(exc)}, ensure_ascii=False, indent=2)

    catalog = {
        key: {field: meta["label"] for field, meta in module.FIELDS[key].items()}
        for key in statement_keys
    }
    return json.dumps(
        {"unit": "元", "statements": catalog}, ensure_ascii=False, indent=2
    )


# ── 同业对比（衍生 action）────────────────────────────────────

async def _fetch_peer_indicators(symbol: str) -> dict | None:
    """取最近年报（或最新一期）关键财务指标。"""
    import akshare as ak

    try:
        df = await _run_sync(ak.stock_financial_analysis_indicator, symbol=symbol, start_year="2023")
    except Exception:
        return None
    if df is None or len(df) == 0:
        return None
    annual = df[df["日期"].astype(str).str.endswith("-12-31")]
    if len(annual) == 0:
        row = df.sort_values("日期").iloc[-1]
    else:
        row = annual.sort_values("日期").iloc[-1]
    return {
        "report_date": str(row.get("日期", ""))[:10],
        "roe": _safe_float(row.get("净资产收益率(%)")),
        "gross_margin": _safe_float(row.get("销售毛利率(%)")),
        "net_margin": _safe_float(row.get("销售净利率(%)")),
        "debt_ratio": _safe_float(row.get("资产负债率(%)")),
        "cfnp": _safe_float(row.get("经营现金净流量与净利润的比率(%)")),
        "revenue_yoy": _safe_float(row.get("主营业务收入增长率(%)")),
        "net_profit_yoy": _safe_float(row.get("净利润增长率(%)")),
    }


async def _fetch_peers_from_valuation(symbol: str, peer_count: int) -> dict:
    """从东财估值对比表解析可比公司与行业均值。"""
    import akshare as ak

    try:
        df = await _run_sync(ak.stock_zh_valuation_comparison_em, symbol=_em_symbol(symbol))
    except Exception as e:
        return {"error": str(e), "peers": []}

    if df is None or len(df) == 0:
        return {"peers": []}

    target_name = str(df.iloc[0].iloc[2]) if len(df.iloc[0]) > 2 else symbol
    industry_avg = None
    peers = []

    for _, row in df.iterrows():
        col1 = str(row.iloc[1]) if len(row) > 1 else ""
        if col1 in ("行业均值", "行业平均"):
            industry_avg = {
                "pe_ttm": _safe_float(row.iloc[4]) if len(row) > 4 else None,
                "pb": _safe_float(row.iloc[14]) if len(row) > 14 else None,
                "revenue_growth": _safe_float(row.iloc[8]) if len(row) > 8 else None,
            }
            continue
        if col1 in ("行业市值", "行业均值", "行业平均"):
            continue
        rank = row.iloc[0]
        if rank is None or (isinstance(rank, float) and math.isnan(rank)):
            continue
        code = str(row.iloc[1]).strip()
        if not code.isdigit() or len(code) != 6:
            continue
        peers.append({
            "code": code,
            "name": str(row.iloc[2]) if len(row) > 2 else "",
            "pe_ttm": _safe_float(row.iloc[4]) if len(row) > 4 else None,
            "pb": _safe_float(row.iloc[14]) if len(row) > 14 else None,
            "revenue_growth": _safe_float(row.iloc[8]) if len(row) > 8 else None,
            "net_profit_growth": _safe_float(row.iloc[9]) if len(row) > 9 else None,
        })

    return {
        "target_name": target_name,
        "industry_avg": industry_avg,
        "peers": peers[:peer_count],
    }


def _detect_deviations(target: dict, industry_avg: dict | None, peers: list[dict]) -> list[dict]:
    deviations = []
    if not industry_avg:
        return deviations

    checks = [
        ("roe", "ROE", "percentage", True),
        ("gross_margin", "毛利率", "percentage", True),
        ("debt_ratio", "资产负债率", "percentage", False),
        ("cfnp", "经营现金流/净利润", "percentage", True),
    ]

    for key, label, unit, higher_better in checks:
        t_val = target.get(key)
        if t_val is None:
            continue
        peer_vals = [p.get(key) for p in peers if p.get(key) is not None]
        if not peer_vals:
            continue
        avg = sum(peer_vals) / len(peer_vals)
        diff = t_val - avg
        threshold = abs(avg) * 0.25 if avg else 5
        if abs(diff) < threshold:
            continue
        direction = "高于" if diff > 0 else "低于"
        flag = "positive" if (diff > 0) == higher_better else "negative"
        deviations.append({
            "metric": label,
            "target": round(t_val, 2),
            "peer_avg": round(avg, 2),
            "deviation": round(diff, 2),
            "direction": direction,
            "flag": flag,
            "note": f"{label}{direction}同业均值 {abs(round(diff, 1))}{'%' if unit == 'percentage' else ''}",
        })
    return deviations


async def _list_peers(symbol: str, peer_count: int = 5) -> str:
    """列出行业可比公司（仅估值对比表，不逐家补财务指标）。"""
    peer_count = _clamp_peer_count(peer_count)
    val_data = await _fetch_peers_from_valuation(symbol, peer_count + 5)
    if "error" in val_data:
        return json.dumps(val_data, ensure_ascii=False, indent=2)

    peers = [p for p in val_data.get("peers", []) if p["code"] != symbol][:peer_count]
    result = {
        "symbol": symbol,
        "target_name": val_data.get("target_name", symbol),
        "industry_avg": val_data.get("industry_avg"),
        "peers": peers,
    }
    return json.dumps(result, ensure_ascii=False, indent=2)


async def _compare_peers(symbol: str, peer_count: int = 5) -> str:
    """与同业对比关键财务指标，并标注异常偏离。"""
    peer_count = _clamp_peer_count(peer_count)
    val_data = await _fetch_peers_from_valuation(symbol, peer_count + 5)
    if "error" in val_data:
        return json.dumps(val_data, ensure_ascii=False, indent=2)

    target_ind = await _fetch_peer_indicators(symbol)
    peers = [p for p in val_data.get("peers", []) if p["code"] != symbol][:peer_count]

    enriched_peers = []
    for p in peers:
        ind = await _fetch_peer_indicators(p["code"])
        enriched_peers.append({**p, **(ind or {})})

    target = {
        "code": symbol,
        "name": val_data.get("target_name", symbol),
        **(target_ind or {}),
        **(val_data.get("industry_avg") or {}),
    }
    deviations = _detect_deviations(
        target_ind or {},
        val_data.get("industry_avg"),
        enriched_peers,
    )

    result = {
        "symbol": symbol,
        "target": target,
        "industry_avg": val_data.get("industry_avg"),
        "peers": enriched_peers,
        "deviations": deviations,
        "summary": (
            "；".join(d["note"] for d in deviations[:5])
            if deviations
            else "关键指标与同业均值无明显偏离"
        ),
    }
    return json.dumps(result, ensure_ascii=False, indent=2)

async def _get_dividend_history(symbol: str, format: str = "table") -> str:
    """历史分红配送详情（东方财富）。format=json 时返回原始行，便于调用方自行汇总。"""
    if str(format).lower() == "json":
        payload = await _run_sync(_statements_module().fetch_dividends, symbol)
        return json.dumps(
            {
                "symbol": symbol,
                "unit": "现金分红-现金分红比例=每10股派现(元)；总股本=股",
                "rows": payload.get("rows", []),
                "error": payload.get("error", ""),
            },
            ensure_ascii=False,
            indent=2,
        )

    import akshare as ak
    try:
        df = await _run_sync(ak.stock_fhps_detail_em, symbol=symbol)
        if df is None or df.empty:
            return f"未找到 {symbol} 的历史分红数据"
        return df.to_string(index=False)
    except Exception as e:
        return f"获取历史分红失败: {e}"


_REPURCHASE_CACHE_TTL = 24 * 3600  # 全市场回购接口较慢，本地缓存 24h
_REPURCHASE_CACHE = Path(__file__).resolve().parent / ".cache" / "repurchase_em.pkl"


def _load_repurchase_cache():
    import pickle

    if not _REPURCHASE_CACHE.exists():
        return None
    try:
        with _REPURCHASE_CACHE.open("rb") as f:
            payload = pickle.load(f)
        if time.time() - payload.get("ts", 0) > _REPURCHASE_CACHE_TTL:
            return None
        return payload.get("df")
    except Exception:
        return None


def _save_repurchase_cache(df) -> None:
    import pickle

    try:
        _REPURCHASE_CACHE.parent.mkdir(parents=True, exist_ok=True)
        with _REPURCHASE_CACHE.open("wb") as f:
            pickle.dump({"ts": time.time(), "df": df}, f)
    except Exception:
        pass


async def _get_share_repurchase(symbol: str) -> str:
    """股票回购（东方财富全市场接口，按代码过滤）。"""
    import akshare as ak

    try:
        df = _load_repurchase_cache()
        if df is None:
            df = await _run_sync(ak.stock_repurchase_em)
            _save_repurchase_cache(df)

        code_col = "股票代码" if "股票代码" in df.columns else "代码"
        matched = df[df[code_col].astype(str) == str(symbol)]
        if matched.empty:
            return f"未找到 {symbol} 的股票回购记录"
        return matched.to_string(index=False)
    except Exception as e:
        return f"获取股票回购失败: {e}"


async def _get_company_dynamics(symbol: str) -> str:
    """公司动态：近一年个股公告（东方财富）。"""
    import akshare as ak

    try:
        end = datetime.now().strftime("%Y%m%d")
        begin = (datetime.now() - timedelta(days=365)).strftime("%Y%m%d")
        df = await _run_sync(
            ak.stock_individual_notice_report,
            security=symbol,
            symbol="全部",
            begin_date=begin,
            end_date=end,
        )
        if df is None or df.empty:
            return f"未找到 {symbol} 近一年的公司公告/动态"
        return df.head(30).to_string(index=False)
    except Exception as e:
        return f"获取公司动态失败: {e}"


_HANDLERS = {
    # 行情 / 基本信息
    "get_stock_info": _get_stock_info,
    "get_stock_price": _get_stock_price,
    "get_stock_realtime": _get_stock_realtime,
    "get_market_index": _get_market_index,
    "get_index_constituents": _get_index_constituents,
    # 财务报表 / 估值 / 指标
    "get_income_statement": _get_income_statement,
    "get_balance_sheet": _get_balance_sheet,
    "get_cash_flow": _get_cash_flow,
    "get_valuation": _get_valuation,
    "get_financial_indicators": _get_financial_indicators,
    "get_financial_statements": _get_financial_statements,
    "list_financial_fields": _list_financial_fields,
    "get_dividend_history": _get_dividend_history,
    "get_share_repurchase": _get_share_repurchase,
    "get_company_dynamics": _get_company_dynamics,
    # 同业对比
    "list_peers": _list_peers,
    "compare_peers": _compare_peers,
}

# 支持 --symbols-file 批跑的 action（按标的循环调用同一 handler）
_BATCHABLE_ACTIONS = frozenset(_HANDLERS.keys())


def _load_symbols_file(path_str: str) -> list[str]:
    """从名单文件或 stdin 加载代码列表（领域无关批处理原语）。

    支持：
    - 纯文本：每行一个代码，``#`` 开头为注释
    - CSV：含 code / symbol / 代码 列；否则取首列
    - JSON：``["600519", ...]`` / ``{"symbols":[...]}`` / ``{"rows":[{"code":...}]}``
    - ``path_str == "-"``：从 stdin 读上述任一格式
    """
    import sys

    if path_str.strip() == "-":
        text = sys.stdin.read()
    else:
        path = Path(path_str)
        if not path.is_file():
            raise FileNotFoundError(f"symbols-file 不存在: {path_str}")
        text = path.read_text(encoding="utf-8")

    text = text.strip()
    if not text:
        return []

    # JSON
    if text[0] in "{[":
        data = json.loads(text)
        if isinstance(data, list):
            out = []
            for item in data:
                if isinstance(item, str):
                    out.append(item.strip())
                elif isinstance(item, dict):
                    code = item.get("code") or item.get("symbol") or item.get("代码")
                    if code:
                        out.append(str(code).strip())
            return [c for c in out if c]
        if isinstance(data, dict):
            if isinstance(data.get("symbols"), list):
                return [str(x).strip() for x in data["symbols"] if str(x).strip()]
            rows = data.get("rows")
            if isinstance(rows, list):
                out = []
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    code = row.get("code") or row.get("symbol") or row.get("代码")
                    if code:
                        out.append(str(code).strip())
                return out
        raise ValueError("symbols-file JSON 无法识别为代码列表")

    # CSV / 纯文本
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    if not lines:
        return []
    header = lines[0].lower()
    if "," in lines[0] and any(k in header for k in ("code", "symbol", "代码")):
        cols = [c.strip().strip('"') for c in lines[0].split(",")]
        key = None
        for candidate in ("code", "symbol", "代码"):
            for i, col in enumerate(cols):
                if col.lower() == candidate or col == candidate:
                    key = i
                    break
            if key is not None:
                break
        if key is None:
            key = 0
        out = []
        for ln in lines[1:]:
            parts = [c.strip().strip('"') for c in ln.split(",")]
            if key < len(parts) and parts[key]:
                out.append(parts[key])
        return out

    # 纯文本一行一码；若首行像 CSV 无识别表头则整列当代码
    out = []
    for ln in lines:
        if "," in ln:
            out.append(ln.split(",", 1)[0].strip().strip('"'))
        else:
            out.append(ln)
    return [c for c in out if c]


def _build_handler_kwargs(args, symbol: str) -> dict:
    handler = _HANDLERS[args.action]
    kwargs = {"symbol": symbol}
    params = inspect.signature(handler).parameters
    if "period" in params:
        kwargs["period"] = args.period
    if "count" in params:
        kwargs["count"] = args.count
    if "peer_count" in params:
        kwargs["peer_count"] = args.peer_count
    if "years" in params:
        kwargs["years"] = args.years
    if "statement" in params:
        kwargs["statement"] = args.statement
    if "fields" in params:
        kwargs["fields"] = args.fields
    if "format" in params:
        kwargs["format"] = args.format
    return kwargs


async def _run_batch(args, symbols: list[str]) -> str:
    """对 symbols 逐个调用同一 action，汇总为 JSON；可选落盘。"""
    if args.action not in _BATCHABLE_ACTIONS:
        raise ValueError(f"action 不支持批处理: {args.action}")

    handler = _HANDLERS[args.action]
    results: list[dict] = []
    errors: list[dict] = []
    for symbol in symbols:
        kwargs = _build_handler_kwargs(args, symbol)
        try:
            output = await handler(**kwargs)
            entry = {"symbol": symbol, "ok": True}
            # 尽量保留结构化 JSON；表格则原样放入 output
            if isinstance(output, str):
                text = output.strip()
                if text.startswith("{") or text.startswith("["):
                    try:
                        entry["data"] = json.loads(text)
                    except json.JSONDecodeError:
                        entry["output"] = output
                else:
                    entry["output"] = output
            else:
                entry["data"] = output
            results.append(entry)
        except Exception as exc:
            errors.append({"symbol": symbol, "ok": False, "error": str(exc)})

    payload = {
        "action": args.action,
        "symbols_requested": len(symbols),
        "ok_count": len(results),
        "error_count": len(errors),
        "results": results,
        "errors": errors,
    }

    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return (
            f"artifact: {out_path.as_posix()}\n"
            f"action={args.action} symbols={len(symbols)} "
            f"ok={len(results)} failed={len(errors)}"
        )

    return json.dumps(payload, ensure_ascii=False, indent=2)


def main():
    parser = argparse.ArgumentParser(description="A股上市公司行情与财务数据查询")
    parser.add_argument(
        "--action", required=True,
        choices=list(_HANDLERS.keys()),
        help="操作类型"
    )
    parser.add_argument(
        "--symbol", default="",
        help="股票/指数代码，如 600519；与 --symbols-file 二选一",
    )
    parser.add_argument(
        "--symbols-file", default="",
        help=(
            "批处理名单文件路径（或 '-' 读 stdin）。"
            "支持：每行一码 / CSV(code|symbol|代码列) / "
            "JSON 数组或 {symbols:[...]} / {rows:[{code:...}]}。"
            "与 --symbol 二选一；大批量建议配合 --output 落盘"
        ),
    )
    parser.add_argument(
        "--output", default="",
        help="批处理结果 JSON 输出路径（须在 data/ 下）；提供后 stdout 只打 artifact 摘要",
    )
    parser.add_argument(
        "--period", default="daily", choices=["daily", "weekly", "monthly"],
        help="行情周期（仅 get_stock_price，默认 daily）",
    )
    parser.add_argument(
        "--count", type=int, default=30,
        help=f"返回数据条数（仅行情/指数类 action，默认 30，上限 {_KLINE_COUNT_MAX}）",
    )
    parser.add_argument(
        "--peer-count", type=int, default=5,
        help=f"同业对比公司数量（仅 list_peers/compare_peers，默认 5，上限 {_PEER_COUNT_MAX}）",
    )
    parser.add_argument(
        "--years", type=int, default=5,
        help=f"年报年数（仅 get_financial_statements，默认 5，上限 {_YEARS_MAX}）",
    )
    parser.add_argument(
        "--statement", default="all",
        help="报表范围（仅 get_financial_statements/list_financial_fields）：all / balance / income / cashflow，可逗号组合",
    )
    parser.add_argument(
        "--fields", default="",
        help="字段过滤（仅 get_financial_statements）：逗号分隔的字段键，默认返回该报表现有全部字段",
    )
    parser.add_argument(
        "--format", default="table", choices=["table", "json"],
        help="输出格式（get_stock_price / get_market_index / get_index_constituents / get_dividend_history，默认 table）",
    )
    args = parser.parse_args()

    symbol = (args.symbol or "").strip()
    symbols_file = (args.symbols_file or "").strip()
    if bool(symbol) == bool(symbols_file):
        parser.error("必须且只能指定 --symbol 或 --symbols-file 之一")

    if symbols_file:
        symbols = _load_symbols_file(symbols_file)
        if not symbols:
            raise SystemExit("symbols-file 未解析到任何代码")
        # 批处理默认用 json 便于下游汇总（单票 table 在批量下难用）
        if args.format == "table" and args.action in {
            "get_stock_price", "get_market_index",
            "get_index_constituents", "get_dividend_history",
        }:
            args.format = "json"
        print(asyncio.run(_run_batch(args, symbols)))
        return

    kwargs = _build_handler_kwargs(args, symbol)
    handler = _HANDLERS[args.action]
    result = asyncio.run(handler(**kwargs))
    print(result)

if __name__ == "__main__":
    main()
