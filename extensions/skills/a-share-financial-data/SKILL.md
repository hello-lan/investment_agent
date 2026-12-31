---
name: a-share-financial-data
description: A股上市公司行情与财务数据查询工具。提供股票基本信息、历史/实时行情、市场指数、指数成分股、利润表、资产负债表、现金流量表、估值指标、财务指标、历史分红、股票回购、公司动态、同业可比公司与关键指标对比等查询。触发词：股票行情、股价、K线、大盘指数、指数成分股、沪深300成分、中证500成分、股票信息、实时行情、财报、利润表、资产负债表、现金流、估值、PE、PB、ROE、财务指标、分红、回购、公司动态、行业对比、同业比较、对标、peer comparison 等。
---

# A股行情与财务数据查询

提供A股上市公司行情与财务数据的查询能力，基于 AKShare 数据源，覆盖沪深两市全部上市公司的行情、财务报表、估值指标、公司事件与同业对比。

## 工具列表

### 行情与基本信息

| action | 说明 | 典型输出 |
|--------|------|----------|
| `get_stock_info` | 股票基本信息 | 股票名称、行业、市值、流通股本、上市日期等 |
| `get_stock_price` | 历史行情 | 日/周/月 K 线 OHLCV；`--format json` 返回结构化 rows，便于渲染 K 线图 |
| `get_stock_realtime` | 实时行情 | 当前价格、涨跌幅、成交量、成交额、换手率 |
| `get_market_index` | 市场指数 | 指数历史行情 OHLCV；支持 `--format json` |
| `get_index_constituents` | 指数成分股 | 最新成分名单（代码/名称/权重/纳入日期）；支持 `--format json` |

### 财务报表与估值

| action | 说明 | 典型输出 |
|--------|------|----------|
| `get_income_statement` | 利润表 | 营业收入、营业成本、净利润、毛利率、净利率等 |
| `get_balance_sheet` | 资产负债表 | 总资产、总负债、股东权益、流动资产、流动负债等 |
| `get_cash_flow` | 现金流量表 | 经营活动现金流、投资活动现金流、筹资活动现金流 |
| `get_valuation` | 估值指标 | 市盈率(PE)、市净率(PB)、市销率(PS)、股息率、总市值 |
| `get_financial_indicators` | 财务指标 | ROE、ROA、毛利率、净利率、资产负债率、流动比率等 |
| `get_financial_statements` | 年报三大报表原子字段 | JSON：按年返回报表原始值（元），字段见 `list_financial_fields`，不含派生指标 |
| `list_financial_fields` | 原子字段目录 | JSON：报表 → 字段键 → 中文名，用于拼取数参数 |
| `get_dividend_history` | 历史分红 | 送转比例、现金分红、股息率、股权登记日、除权除息日、方案进度 |
| `get_share_repurchase` | 股票回购 | 计划回购价格/数量/金额、实施进度、已回购数量与金额、公告日期 |
| `get_company_dynamics` | 公司动态 | 近一年个股公告标题、类型、日期与链接 |

### 同业对比（衍生）

| action | 说明 | 典型输出 |
|--------|------|----------|
| `list_peers` | 列出行业可比公司 | JSON：目标名称、行业均值、peers（代码/名称/PE/PB/增速） |
| `compare_peers` | 与同业对比关键指标并标偏离 | JSON：target、peers（含 ROE/毛利率等）、deviations、summary |

## 输入参数

- **action** (必需)：操作类型，可选值见上表
- **symbol** 与 **symbols_file** 二选一：
  - **symbol**：单个股票/指数代码，如 `600519`；指数行情：`000001`（上证）、`399001`（深成指）；成分股常用：`000300`（沪深300）、`000905`（中证500）等
  - **symbols_file**：批处理名单文件（或 `-` 表示 stdin）。支持每行一码、CSV（`code`/`symbol`/`代码` 列）、JSON 数组 / `{symbols:[...]}` / `{rows:[{code:...}]}`（含 `get_index_constituents --format json` 的卸载文件）
- **output** (可选)：批处理结果 JSON 落盘路径（须在 `data/` 下）；提供后 stdout 只输出 `artifact: <path>` + 计数摘要，避免大结果灌进对话
- **period** (可选)：行情周期，默认 `daily`，可选值：`daily` / `weekly` / `monthly`（仅 `get_stock_price`）
- **count** (可选)：返回数据条数，默认 30，上限 120（仅行情/指数类 action）
- **peer_count** (可选)：同业对比公司数量，默认 5，上限 10（仅 `list_peers` / `compare_peers`）
- **years** (可选)：年报年数，默认 5，上限 10（仅 `get_financial_statements`）
- **statement** (可选)：报表范围，`all` / `balance` / `income` / `cashflow`，可逗号组合（仅 `get_financial_statements` / `list_financial_fields`）
- **fields** (可选)：字段过滤，逗号分隔字段键（仅 `get_financial_statements`）；不传返回该报表现有全部字段
- **format** (可选)：`table` / `json`，默认 `table`（`get_stock_price` / `get_market_index` / `get_index_constituents` / `get_dividend_history`）；批处理时自动切到 `json`

## CLI 调用模板

所有命令的 working directory 为 `SKILL.md` 所在目录。

```bash
python3 scripts/run.py --action get_stock_info --symbol 600519
```

```bash
python3 scripts/run.py --action get_stock_price --symbol 600519 --period daily --count 30
```

```bash
python3 scripts/run.py --action get_stock_price --symbol 600519 --period daily --count 60 --format json
```

```bash
python3 scripts/run.py --action get_income_statement --symbol 600519
```

```bash
python3 scripts/run.py --action get_valuation --symbol 000001
```

```bash
python3 scripts/run.py --action get_financial_statements --symbol 600519 --years 5
```

```bash
python3 scripts/run.py --action get_financial_statements --symbol 600519 --statement cashflow --fields sales_services,netcash_operate,end_cce
```

```bash
python3 scripts/run.py --action list_financial_fields --symbol 600519 --statement balance
```

```bash
python3 scripts/run.py --action get_dividend_history --symbol 600519
```

```bash
python3 scripts/run.py --action get_share_repurchase --symbol 600519
```

```bash
python3 scripts/run.py --action get_company_dynamics --symbol 600519
```

```bash
python3 scripts/run.py --action list_peers --symbol 600519 --peer-count 5
```

```bash
python3 scripts/run.py --action compare_peers --symbol 600519 --peer-count 5
```

```bash
python3 scripts/run.py --action get_index_constituents --symbol 000300
```

```bash
python3 scripts/run.py --action get_index_constituents --symbol 000300 --format json
```

```bash
# 批处理：名单文件 × 同一 action（结果落盘，stdout 仅摘要）
python3 scripts/run.py --action get_dividend_history --symbols-file data/tmp/hs300_codes.txt --format json --output data/tmp/hs300_dividends.json
```

```bash
# 批处理：直接消费成分股 JSON（含 rows[].code）
python3 scripts/run.py --action get_financial_statements --symbols-file data/.offload/.../tr_001.md --years 3 --statement income --fields parent_netprofit --output data/tmp/hs300_income.json
```

## 执行流程

1. 从用户输入识别 action 和 symbol
2. 根据 action 选择对应的数据工具
3. 构造 CLI 命令并执行
4. 脚本通过 AKShare API 获取数据并返回结果
5. 将数据结果呈现给用户
6. **用户要看 K 线 / 股价走势时**：
   - 调用 `get_stock_price`（或指数用 `get_market_index`），加 `--format json`，按需设 `--count`（建议 30–60，上限 120）与 `--period`
   - 用返回的 `rows` 组装平台 `chart` 代码块：`type` 为 `candlestick`，`categories` = 日期，`ohlc` = `[open, close, low, high]`，`volumes` = 成交量
   - 图表前一句话结论；不要再把整段 OHLCV 抄成 Markdown 大表

`get_stock_price --format json` 返回结构示例：

```json
{
  "symbol": "600519",
  "period": "daily",
  "adjust": "qfq",
  "count": 30,
  "rows": [
    {"date": "2024-01-02", "open": 1680.0, "high": 1700.0, "low": 1675.0, "close": 1695.0, "volume": 123456, "amount": 2.1e9}
  ]
}
```

## 使用示例

| 场景 | 命令参数 |
|------|----------|
| 查询茅台基本信息 | `--action get_stock_info --symbol 600519` |
| 查询茅台近30日K线（表格） | `--action get_stock_price --symbol 600519 --count 30` |
| 查询茅台近60日K线（JSON，用于画图） | `--action get_stock_price --symbol 600519 --count 60 --format json` |
| 查询平安银行周K线（JSON） | `--action get_stock_price --symbol 000001 --period weekly --format json` |
| 查询上证指数 | `--action get_market_index --symbol 000001` |
| 查询上证指数近60日（JSON） | `--action get_market_index --symbol 000001 --count 60 --format json` |
| 查询沪深300成分股 | `--action get_index_constituents --symbol 000300` |
| 查询中证500成分股（JSON） | `--action get_index_constituents --symbol 000905 --format json` |
| 查询茅台利润表 | `--action get_income_statement --symbol 600519` |
| 查询平安银行资产负债表 | `--action get_balance_sheet --symbol 000001` |
| 查询比亚迪估值 | `--action get_valuation --symbol 002594` |
| 查询茅台财务指标 | `--action get_financial_indicators --symbol 600519` |
| 查询茅台近 5 年年报原始报表字段 | `--action get_financial_statements --symbol 600519 --years 5` |
| 只取现金流量表三个字段 | `--action get_financial_statements --symbol 600519 --statement cashflow --fields sales_services,netcash_operate,end_cce` |
| 查看资产负债表可用字段 | `--action list_financial_fields --symbol 600519 --statement balance` |
| 查询格力电器现金流 | `--action get_cash_flow --symbol 000651` |
| 查询茅台历史分红 | `--action get_dividend_history --symbol 600519` |
| 查询茅台股票回购 | `--action get_share_repurchase --symbol 600519` |
| 查询茅台公司动态 | `--action get_company_dynamics --symbol 600519` |
| 列出茅台同业可比公司 | `--action list_peers --symbol 600519` |
| 茅台与同业关键指标对比 | `--action compare_peers --symbol 600519 --peer-count 5` |

## 注意事项

- 股票代码为纯数字，不含交易所前缀（SH/SZ）
- `get_stock_realtime` 和 `get_market_index` 实时数据接口可能因网络环境不可达而失败
- 历史行情默认返回最近 30 个交易日数据，如需更多请指定 `--count`（上限 120）
- `get_stock_price` / `get_market_index` 的 `--format json` 将中文列映射为 `date/open/high/low/close/volume/amount`；画 K 线时 `ohlc` 顺序必须是 `[open, close, low, high]`
- `get_index_constituents` 的 `--symbol` 是**指数代码**（如 `000300`），不是个股；与 `get_market_index` 的指数行情代码可重叠，但用途不同
- `get_index_constituents` 优先中证网带权接口（`csindex_weight`），失败回退中证名单 / 新浪；JSON 字段为 `code/name/weight/include_date`，权重单位为 %，缺失时为 `null`
- 宽基指数成分可达数百只：优先 `--format json`；若结果已被引擎卸载为 path，用 `--symbols-file <该 path>` + `--output data/tmp/...json` 批取数，不要整表贴进对话，也不要为算 TopN 而逐只股票在主循环里试探
- 集合型问题推荐编排：`get_index_constituents --format json`（或卸载 path）→ `run.py --action <指标> --symbols-file ... --output data/tmp/...` → 只读摘要/再本地排序；临时批处理脚本可写在 `data/tmp/*.py` 并用 `run_python_script` 执行（勿写 `extensions/`）
- 大批量（如 300 只）请加大 `timeout_seconds`（工具上限 600 秒），或按名单切片多次批跑后合并
- 财务数据按报告期返回，通常包含最近多个季度的数据
- 估值指标基于最新交易日数据计算，非实时更新
- `get_share_repurchase` 底层为全市场回购接口，首次拉取较慢，脚本会本地缓存约 24 小时
- `get_company_dynamics` 返回近一年个股公告（最多 30 条）
- `list_peers` / `compare_peers` 基于东财估值对比表；`compare_peers` 会对目标与每家 peer 再拉财务指标（默认约 6 次请求），较慢，`peer_count` 上限 10
- `list_peers` / `compare_peers` / `get_stock_price --format json` / `get_market_index --format json` / `get_index_constituents --format json` 返回 JSON；其余多数 action 返回表格文本
- `get_financial_statements` 只提供**原子字段**：按年报（12-31）返回报表原始值，单位是**元**，不做任何派生指标（没有毛利率、ROE、各种比率）
- 派生指标的口径属于调用方：需要毛利率/ROE/生产资产占比时，由调用方（如 `multi-year-trend`）自行组合字段，本技能不预置指标
- 字段键与中文名以 `list_financial_fields` 为准；`--fields` 只做过滤，传了不存在的键会被静默忽略
- 需要上年数据用于「平均」类口径时，把 `--years` 多传一期，调用方自己丢掉首期
- `get_financial_statements` 单张报表拉取失败不会整体失败，该表字段返回 `null`，原因写入 `warnings`
- 银行等无「营业成本」的公司，`operate_cost` 为 `null`，由调用方决定是否展示毛利率
- `get_dividend_history --format json` 返回分红历史原始行（未聚合），同一自然年的中期与年度分红需要调用方自行累加
- 历史行情多源回退：优先东财 `stock_zh_a_hist` / `index_zh_a_hist`；失败则新浪日线，再失败则腾讯；周/月 K 在回退路径上由日线重采样。JSON 中的 `source` 标明实际数据源
- 数据来源为 AKShare 免费接口，数据质量与及时性以各源为准；东财不可达时自动切换，不阻塞 K 线查询
