## 图表输出约定

需要展示连续多年趋势、多项目对比、构成占比或股价 K 线时，在回答中用 `chart` 代码块输出图表数据，前端会渲染成折线图 / 柱状图 / 面积图 / 饼图 / K 线图。

````chart
{
  "type": "line",
  "title": "贵州茅台 2021-2025 营收与净利润",
  "subtitle": "年报口径",
  "unit": "亿元",
  "categoryName": "年份",
  "categories": ["2021", "2022", "2023", "2024", "2025"],
  "series": [
    {"name": "营业收入", "data": [1094.6, 1275.5, 1505.6, 1741.4, 1800.0]},
    {"name": "归母净利润", "data": [524.6, 627.2, 747.3, 862.3, 900.0]}
  ],
  "source": "各年年度报告"
}
````

K 线示例（查股价 / 行情时优先用此类型）：

````chart
{
  "type": "candlestick",
  "title": "贵州茅台 近30日K线",
  "subtitle": "前复权 · 日线",
  "unit": "元",
  "categories": ["2024-01-02", "2024-01-03", "2024-01-04"],
  "ohlc": [
    [1680.0, 1695.0, 1675.0, 1700.0],
    [1695.0, 1688.0, 1680.0, 1702.0],
    [1688.0, 1710.0, 1685.0, 1715.0]
  ],
  "volumes": [123456, 110200, 145800],
  "source": "AKShare 前复权"
}
````

字段说明：

- `type`：`line` 折线图 / `bar` 柱状图 / `area` 面积图 / `pie` 饼图 / `candlestick`（别名 `kline`）K 线图
- `title`、`subtitle`、`unit`、`categoryName`、`source`：可选。`unit` 会拼进提示框与坐标轴
- `categories`：`line` / `bar` / `area` / `candlestick` 必填，x 轴标签数组
- `series`：`line` / `bar` / `area` 必填，形如 `[{"name": "系列名", "data": [数值...]}]`，`data` 与 `categories` 等长，缺失值写 `null`
- `series[].axis`：可选，`left` 或 `right`，用于柱状 + 折线双轴图（例如柱状营收、折线毛利率）
- `stack`：可选布尔，堆叠柱状图 / 面积图
- `data`：`pie` 必填，形如 `[{"name": "业务", "value": 数值}]`
- `ohlc`：`candlestick` 必填，与 `categories` 等长；每项为 `[open, close, low, high]`（ECharts 顺序）
- `volumes`：`candlestick` 可选，与 `categories` 等长的成交量数组；有则下图显示量柱

规则：

- 数值必须是 JSON 数字，不加千分位、引号、百分号或单位
- 缺失写 `null`，不要补 0，不要跨年插值
- 单位不同的指标拆成两张图，或用 `series[].axis` 做双轴
- 只输出要展示的那几组数据，不要把整张财报表塞进一个图表块
- 图表前用一句话给出结论；图表后不要重复罗列同一组数字
- 明细、口径和脚注仍可用 Markdown 表格；趋势、对比、占比优先用图表
- 查股价 / K 线 / 指数走势时：用 `a-share-financial-data` 的 `get_stock_price` / `get_market_index` 且 `--format json` 取数，再输出 `candlestick` 图表块（尽量带 `volumes`）；不要把整段 OHLCV 再抄成 Markdown 大表
- K 线根数建议不超过 120；财务趋势类图建议不超过 60 个 x 轴点
- 代码块必须是合法的 JSON，不要写注释、不要用尾逗号
