# 分表交接单契约

> 用途：分块执行单元把完整明细写入 Markdown 后，另写一份精炼 JSON 交接单。
> 综合执行单元和最终报告 Agent 只消费 JSON 交接单，不回读年报正文或全量分块明细。
> JSON 必须保留所有命中、倾向风险、待验证和规则外重大发现，避免精简时丢数据。

## 文件位置

每个块写入 `{blocks_dir}/handoffs/{block}.handoff.json`：

- `balance_sheet_assets_current.handoff.json`
- `balance_sheet_assets_noncurrent.handoff.json`
- `balance_sheet_liabilities.handoff.json`
- `income_statement.handoff.json`
- `cashflow.handoff.json`
- `cross_statement.handoff.json`

完整明细仍写入本文档约定对应的 `.md` 文件；JSON 中 `artifact` 指向该明细。

## 通用结构

```json
{
  "schema_version": 1,
  "block": "balance_sheet_assets_current",
  "status": "ok",
  "artifact": "data/reports/result/000000/report.blocks/balance_sheet_assets_current.md",
  "coverage": {
    "checked": 12,
    "triggered": 2,
    "untriggered": 9,
    "pending": 1,
    "dimensions": ["货币资金", "应收", "存货"]
  },
  "risks": [
    {
      "id": "R1",
      "category": "货币资金",
      "status": "hit",
      "rule": "存贷双高",
      "severity": "high",
      "fact": "关键数字 + 方向或比例",
      "evidence": [
        {
          "path": "data/reports/md/000000/report.md",
          "section": "财务报告-合并资产负债表",
          "line": "6997-7071"
        }
      ],
      "meaning": "为什么构成风险",
      "priority": "P0",
      "cross_block": true
    }
  ],
  "exceptions": [],
  "external": [],
  "handoff": [
    {
      "topic": "现金与短债",
      "facts": "交给综合判断的事实，不在这里做跨表定性",
      "needed": "综合块需要核对什么"
    }
  ],
  "missing": []
}
```

## 字段规则

- `status`：只能是 `ok` / `partial` / `failed`
- `coverage.checked`：实际检查的规则或科目数
- `coverage.triggered`：`risks` 中状态为 `hit` 或 `tendency` 的数量
- `coverage.pending`：`risks` 中状态为 `pending` 的数量
- `coverage.untriggered`：已取数且未触发阈值的数量
- `risks`：**不得只保留 Top N**。所有命中、倾向风险和待验证都要列出
- `exceptions`：规则外重大发现；结构与 `risks` 相同，`rule` 写 `规则外`
- `external`：年报内没有、需外部或跨期确认的事项
- `handoff`：跨表判断所需事实
- `missing`：缺失块、缺失章节、读取失败或无法取得的字段
- `severity`：`high` / `medium` / `low` / `null`
- `priority`：`P0` / `P1` / `P2` / `null`

## 证据要求

- `fact` 必须带关键数字、方向、比例或明确的事实判断
- `evidence` 至少一项，保留年报相对路径、章节/科目和行号或行号区间
- 没有证据时状态只能写 `pending`，并在 `meaning` 中写缺什么
- 不复制大段原文，只保留可复核的定位和一句必要摘句

## 综合交接单补充字段

`cross_statement.handoff.json` 在通用结构上增加：

```json
{
  "loops": [
    {
      "name": "收入—应收—现金",
      "status": "closed",
      "reason": "一句依据"
    }
  ],
  "premises": {
    "profit_truth": "结论 + 依据或待验证",
    "profit_sustainability": "结论 + 依据或待验证",
    "capital_intensity": "结论 + 依据或待验证"
  },
  "dupont": "一句话；数据不足写「数据不足，未计算」",
  "rating": {
    "level": "高风险",
    "reason": "评级依据",
    "thesis": "一句话主线"
  }
}
```

`loops[].status` 只能是 `closed` / `partial` / `open` / `pending`。

## 完整性闸门

综合执行单元开始前，必须确认五份分表交接单存在且 `status != failed`。
最终报告 Agent 开始前，必须确认本次实际运行的各块与综合交接单都存在，并逐项检查：

1. 五份分表交接单无缺失；
2. 综合交接单含四条 `loops`、三项 `premises` 和 `rating`；
3. 每份 `coverage.triggered + coverage.pending + coverage.untriggered`
   覆盖了该块已检查项；
4. `risks` 不截断、不只保留 Top N；
5. 任一交接单缺失时，最终报告必须把对应维度标「部分待验证」，
   并在数据完整度中写明缺失文件。

`validate_handoffs.py --handoff-dir ... --blocks ...` 的 `--blocks`
只传本次实际运行的块。整份分析默认校验六块；局部分析传实际块与
`cross_statement`，不得把用户未要求运行且报告中标「未运行」的块判为缺失。
