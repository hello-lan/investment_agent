# `locate_section.py` 用法

脚本：`extensions/skills/annual-report-reading/scripts/locate_section.py`

只读脚本：只打开 `.sections.json` 与同 stem 的 `.md`，不写文件、不改索引。所有子命令都支持 `--index`；`outline` / `children` / `find` 额外支持 `--json`。详细章节口径见 `chapter-map.md`。

## 调用方式

优先用 `run_python_script`（cwd = 项目根，禁止 `cd`）：

```text
run_python_script(
  script_path="extensions/skills/annual-report-reading/scripts/locate_section.py",
  argv=["find", "--index", "data/reports/md/000858/000858_2023年年度报告_2023.sections.json",
        "--query", "应收账款", "--under", "合并财务报表项目注释"],
  timeout_seconds=30
)
```

也可以用 `kwargs`（下划线转 `--`，布尔值 true 表示带开关）：

```text
run_python_script(
  script_path="extensions/skills/annual-report-reading/scripts/locate_section.py",
  kwargs={"command": "find", "index": "data/reports/md/000858/000858_2023年年度报告_2023.sections.json",
          "query": "应收账款", "under": "合并财务报表项目注释"}
)
```

子命令是位置参数，`kwargs` 只能表达 `--flag value` 形式，所以**推荐 argv**。

## 退出码

| 码 | 含义 |
|----|------|
| 0 | 正常结束：包括未命中、缺章、`verify: fail`（这些是业务结论，不是脚本错误） |
| 2 | 参数错误、索引文件不存在、索引不是合法 JSON、`scan` 缺 Markdown |

`run_python_script` 在非 0 时会把输出包成「Python 脚本执行失败: …」；看到这种包装说明是 2 类错误，先修输入。

## `outline`

列出顶层章节。

| 参数 | 必填 | 说明 |
|------|------|------|
| `--index` | 是 | `*.sections.json` 路径 |
| `--json` | 否 | 输出 JSON |

```text
outline --index data/reports/md/000858/000858_2023年年度报告_2023.sections.json
```

```text
INDEX: data/reports/md/000858/000858_2023年年度报告_2023.sections.json
MD:    data/reports/md/000858/000858_2023年年度报告_2023.md（9281 行）
REPORT: company=宜宾五粮液股份有限公司 | ticker=000858 | year=2023 | index_version=2
CHAPTERS 15

- [chapter_01] 第一节 重要提示、目录和释义 | L16-139 | 124 行
- [chapter_02] 第二节 公司简介和主要财务指标 | L140-336 | 197 行 children=5
...
- [financial_report_notes] 财务报告-合并财务报表项目注释 | L6072-7920 | 1849 行 children=51
```

末尾的 `WARN` 会点名缺失的财务报告章节，例如 `WARN 索引缺少财务报告章节: financial_report_accounting_policy`。出现 WARN 时不要在该章节上继续找，直接报缺。

## `children`

列出指定章节的二级节点。

| 参数 | 必填 | 说明 |
|------|------|------|
| `--index` | 是 | 索引路径 |
| `--chapter` | 是 | `chapter_id` 或标题片段，如 `管理层讨论与分析` / `financial_report_notes` / `chapter_02` |
| `--json` | 否 | 输出 JSON |

```text
children --index <index> --chapter 管理层讨论与分析
```

```text
CHAPTER [chapter_03] 第三节 管理层讨论与分析 | L337-1400 | 1064 行
  verify: ok（L337 标题 "第三节 管理层讨论与分析"）
CHILDREN 13
- [chapter_03_item_04] 四、主营业务分析 | L595-975 | 381 行
...
```

行首标记：`-` 普通子项；`+` 已挂到主项的 `- 续` 续节（读主项时一并读）；`?` 没有主项的续节（按需确认）。没有子节点时输出 `CHILDREN 0`，直接用该章节行号读取。章节不存在时输出 `NOT_FOUND` 加全部顶层章节。

## `find`

按项目名命中章节，是主命令。

| 参数 | 必填 | 说明 |
|------|------|------|
| `--index` | 是 | 索引路径 |
| `--query` | 是 | 项目名，如 `应收账款`、`合并利润表`、`非经常性损益` |
| `--under` | 否 | 限定在某章节内（`chapter_id` 或标题片段） |
| `--exclude` | 否 | 排除标题含这些词的节点（可多个） |
| `--include-parent` | 否 | 纳入标题含「母公司」的节点 |
| `--limit` | 否 | 最多返回条数，默认 5 |
| `--all` | 否 | 展开全部候选 |
| `--json` | 否 | 输出 JSON |

命中示例：

```text
FIND "应收账款" under "合并财务报表项目注释"
MATCHES 1

MATCH 1 (recommended) match=exact score=95
  path: 财务报告-合并财务报表项目注释 > 3、应收账款
  id: financial_report_notes_item_3
  lines: L6148-6241（94 行）
  chunks: 1 段 [6148-6241]
  cont: 无
  verify: ok（L6148 标题 "3、应收账款"）

next: read_file(path="<同 stem 的 .md>", start_line=6148, max_lines=94)
```

字段含义：

| 字段 | 含义 |
|------|------|
| `match` | `chapter_id_alias`（按稳定 id 命中）/ `exact` / `prefix` / `substring` |
| `path` | 完整章节路径，父 > 子 |
| `lines` | 闭区间行号 + 总行数 |
| `chunks` | 分段读取计划，每段 ≤ 400 行 |
| `cont` | 同科目的 `- 续` 续节，需一并读 |
| `verify` | 行号校验结果 |

排序规则：`chapter_id_alias` > `exact` > `prefix` > `substring`；同分时顶层优先、行号靠前优先。默认只展开前 5 条，`--all` 全展开。

校验失败示例（`000858/2024` 合并利润表）：

```text
  verify: fail（L4636 不是目标标题（长度 45 超过 40，像正文）: 当期净损益中属于少数股东权益的份额…；区间仅 10 行，少于该章节下限 20 行）
  preview:
    L4636 当期净损益中属于少数股东权益的份额…
    L4637
  siblings（顶层章节，共 15 个）:
    ...
  suspect:（标题漏捕获时，正文通常并入前一个同级节点）
    L4456-4635 [financial_report_accounting_policy] 财务报告-重要会计政策及会计估计
    L3432-4455 [financial_report_consolidated_balance_sheet] 财务报告-合并资产负债表
  hint: scan --index <index> --range 4456-4635 --query 合并利润表
  hint: scan --index <index> --range 3432-4455 --query 合并利润表
  hint: 索引失准，不要直接用该行号硬读；先 scan 再按正文行号读取

next: 不要直接读取 L4636-4645；先按 suspect 用 scan 定位真实标题行
```

未命中时会给「相近标题」（标题含 query 前两字的前 8 条）；`--under` 范围内连相近标题都没有时提示该科目本期可能无披露。

## `at-line`

反查某一行属于哪些章节。

| 参数 | 必填 | 说明 |
|------|------|------|
| `--index` | 是 | 索引路径 |
| `--line` | 是 | 行号，从 1 开始 |

```text
at-line --index <index> --line 6200
```

```text
LINE 6200 属于:
- [financial_report_notes] 财务报告-合并财务报表项目注释 | L6072-7920 | 1849 行 children=51
  - [financial_report_notes_item_3] 3、应收账款 | L6148-6241 | 94 行

  verify: ok（L6148 标题 "3、应收账款"）
```

不在任何章节内时输出 `LINE N 不属于索引里的任何章节` 并给最近的顶层章节。

## `scan`

在指定行区间内搜索标题或关键词。两种用途：`verify: fail` 时找真实标题行；长区间内定位子话题（如会计政策里的「坏账」、现金流量表里的「经营活动产生的现金流量」）。不要拿它代替 `find`。

| 参数 | 必填 | 说明 |
|------|------|------|
| `--index` | 是 | 索引路径 |
| `--range` | 否 | `A-B` 或 `LA-LB`，省略则全篇（不建议） |
| `--query` | 是 | 关键词 |
| `--max` | 否 | 最多显示条数，默认 20 |

```text
scan --index <index> --range 3432-4455 --query 合并利润表
```

```text
SCAN L3432-L4455（1024 行）query="合并利润表"
MATCHES 1（H = 像标题行）
     L3678  …合并利润表中净利润项目下…
note: 只命中正文句子，没有独立标题行 → 该标题在建 Markdown 时已丢失。改用目标表首行科目名（如「营业总收入」「资产总计」「经营活动产生的现金流量净额」）在可疑区间再 scan 一次，命中的行号即为正文起点；仍无命中再报索引缺陷
```

`H` 标记表示该行看起来是标题行（短、无句读、含关键词）。全部命中都没有 `H` 时，说明 PDF 转写丢了标题：按 note 提示改用表内首行科目名再 scan，命中即可按行号读取并在回执写明失准；仍无命中才报索引缺陷。

## `resolve`

由股票代码 / 年份找候选索引与正文。

| 参数 | 必填 | 说明 |
|------|------|------|
| `--code` | 是 | 6 位股票代码，对应目录名 |
| `--year` | 否 | 报告年份 |
| `--stem` | 否 | 精确匹配文件名去扩展名 |
| `--md-root` | 否 | 默认 `data/reports/md` |

```text
resolve --code 000858 --year 2024
```

```text
RESOLVE code=000858 year=2024 dir=data/reports/md/000858
CANDIDATES 1

CANDIDATE 000858_2024年年度报告_2024.sections.json
  index: data/reports/md/000858/000858_2024年年度报告_2024.sections.json
  md:    data/reports/md/000858/000858_2024年年度报告_2024.md（9147 行）
  report: company=宜宾五粮液股份有限公司 | ticker=000858 | year=2024 | index_version=2
```

0 候选时列出该目录已有年份与「有 Markdown 但缺索引」的文件；多个候选时提示让用户确认，不要自己挑。

## 常见问题

| 现象 | 处理 |
|------|------|
| `索引不存在` | 用 `resolve` 确认路径；没有就转 `annual-report-prepare` |
| `WARN 找不到与索引同 stem 的 Markdown` | 只有索引没有正文：`find` 仍返回行号，但 `verify` 全部 fail，`scan` 不可用 |
| `WARN 索引缺少财务报告章节` | 该章节无法定位，直接报缺，不要猜行号 |
| `脚本不在已启用技能目录内` | 当前 Agent 未启用 `annual-report-reading`；提示用户启用，不要改用 `run_command` 绕过 |
| `verify: fail` | 按 SKILL 的 `preview → siblings → suspect → scan` 顺序处理；仍不确定就报索引缺陷 |
