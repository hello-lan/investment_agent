---
name: annual-report-reading
description: 按章节索引读取 A 股年报正文的最小片段。把「要找什么」翻译成「读哪几行」：一级章节 → 二级小节 → 附注科目 → 行号，只读索引指向的那一段，并回报定位路径、行号与校验结果。正文逐字返回，不换算单位、不算同比/占比/毛利率等派生指标、不下结论。触发词包括「读年报」「查年报某一节」「定位年报章节」「应收账款在第几行」「read annual report section」等。Not for：下载 / PDF 转 Markdown / 建索引（用 annual-report-prepare）、排雷与风险扫描（annual-report-redflag-scanner）、经营解读与业务分析（annual-report-business-analyst）。
---

# 年报读取（索引驱动的章节定位）

本技能只做定位与读取，不做分析结论、不写文件、不改索引。交付物是「逐字原文片段 + 读哪几行 + 这段可不可信」（见「输出契约」）。

## 硬约束速记（任何情况下都成立）

- 只读：不写文件、不改索引、不建索引；索引缺失交给 `annual-report-prepare`。
- 只读命中区间：不读整份年报、不通读整章、不用全文搜索代替 `find`。
- 原文逐字：保留空列、空行、页眉页码、跨行断字、千分位与负号；去掉 `read_file` 的 `行号<TAB>` 前缀（工具标记，不是原文），其余一字不改。
- 不换算单位、不派生指标（同比/占比/毛利率/加减核对）、不判断金额好坏、不跨章节补数。
- 读取成功必须给「读后回执」；`verify: fail` 必须如实写，不得静默成功。

## 依赖产物（本技能的输入，不是输出）

```text
base_dir = data/reports
```

系统提示词另给 `base_dir = ...` 时以系统提示词为准。路径相对项目根，用 `/`。

| 依赖产物 | 路径 |
|----------|------|
| 索引 | `{base_dir}/md/{code}/{stem}.sections.json` |
| 正文 | `{base_dir}/md/{code}/{stem}.md`（与索引同 stem） |

## 前置

- 优先用用户显式给的 `report_path` / `index_path`。只给股票代码或年份时，先跑 `resolve` 拿候选；多个候选全部列出让用户选，**禁止**自己猜路径。
- 索引缺失 → 停，提示改用 `annual-report-prepare` 建索引。**禁止**在没有索引时退化成通读年报或全文搜索定位。
- 索引只有合并口径。母公司报表不在索引里，不要按标题去正文里找。

## 定位（严格按层级，不要跳）（严格按层级，不要跳）

四步逐层收窄，每一步只跑一条命令。不要把整个 `.sections.json` 读进上下文（单份 30–60KB），也不要用 `search_text` 扫索引代替 `find`。完整调用模板见 `extensions/skills/annual-report-reading/references/script-usage.md`。

### 1. 一级：有哪些章节

```text
run_python_script(
  script_path="extensions/skills/annual-report-reading/scripts/locate_section.py",
  argv=["outline", "--index", "{base_dir}/md/000858/000858_2023年年度报告_2023.sections.json"],
  timeout_seconds=30
)
```

每行一个顶层章节：`[chapter_id] 标题 | L起-止 | 行数`，末尾的 `WARN` 会点名缺失的财务报告章节。按 `extensions/skills/annual-report-reading/references/chapter-map.md` 判断要找的项目落在哪一节。章节编号逐年在变（2025 版把「环境和社会责任」并入「公司治理、环境和社会」），**只认标题和 chapter_id**。

### 2. 二级：该节有哪些小节

只有「公司简介和主要财务指标」「管理层讨论与分析」「合并财务报表项目注释」有 children；目标章节没有二级节点时，脚本会直接说明，不必再试。

```text
run_python_script(script_path="extensions/skills/annual-report-reading/scripts/locate_section.py",
  argv=["children", "--index", "<index>", "--chapter", "管理层讨论与分析"], timeout_seconds=30)
```

### 3. 命中：目标落在哪个节点

```text
run_python_script(script_path="extensions/skills/annual-report-reading/scripts/locate_section.py",
  argv=["find", "--index", "<index>", "--query", "应收账款", "--under", "合并财务报表项目注释"], timeout_seconds=30)
```

- `find` 一条命令只回答一个问题。返回按相关度排序的候选，`MATCH 1 (recommended)` 是首选；`--all` 才展开全部候选。
- 命中项给出 `path`（完整章节路径）、`chapter_id`、`line_start/line_end`、`行数`、`chunks`（分段读取计划）和 `cont`（同名的「续」节）。
- 标题含「母公司」的节点默认被排除，被排除时输出里会写明；确需母公司口径再加 `--include-parent`。

### 4. 辅助命令

以下子命令同样经 `run_python_script` 调用，参数与输出示例见 `extensions/skills/annual-report-reading/references/script-usage.md`。

| argv | 什么时候用 |
|------|------------|
| `at-line --line N` | 读到一段正文但不确定属于哪一节时，反查行号归属 |
| `scan --range A-B --query Q` | ① `verify: fail` 时在候选区间找真实标题行；② 命中区间太长（如会计政策、现金流量表）时在区间内定位子话题 |
| `resolve --code --year` | 只有代码/年份、没有路径时找候选索引与正文 |

## 读取

按 `chunks` 用 `read_file` 读正文，单次不超过 400 行：

```text
read_file(
  path="{base_dir}/md/000858/000858_2023年年度报告_2023.md",
  start_line=<line_start>,
  max_lines=<不超过 400>,
)
```

- 返回头 `has_more=true` 时用 `next_start_line` 续读；`partial_last_line=true` 表示最后一行被截断，该行不可用，从这一行重新读。
- 命中项有 `cont`（如 `3、应收票据 - 续`）时，读完主项再读对应的续节；续节也是必读内容，不是可选补充。
- 命中区间很长时按 `chunks` 逐段读；只需要其中某个子话题（会计政策里的坏账计提、现金流量表里的经营活动段）时，先用 `scan --range <命中区间> --query <子话题>` 定位，再只读命中行附近。

## 输出契约（硬约束，越界即视为本技能执行失败）

交付物 = **原文块（逐字）+ 回执**；`整理视图` 只在原文结构不可读时作为附加块，且必须标注。三者顺序固定。

### 1. 原文块（必需，逐字）

用 ` ```text ` 包裹，块首标注行号锚点 `[L6148-6241]`，块内是 `read_file` 返回的正文（去掉每行的 `行号<TAB>` 前缀）逐字符原样：

- 保留所有空列、空行、页眉页码（`## Page 65`、公司名、「单位：元」、页码）；
- 保留跨行断字：`| 处置固定资产、无形资产和其他长期资 |` / `| 产收回的现金净额 |` 分两行照抄；
- 保留原千分位与小数位，负号照抄；
- 禁止加粗、删除空列、合并断行、重排顺序、补 `—`、改标点；
- 命中区间超过 400 行时按 `chunks` 分段给原文块，每段单独标行号锚点，不要压缩或摘要。

### 2. 整理视图（可选，必须标注）

只有原文是畸形表格（空列占多、科目被拆断、页眉插在表内）时才给，且：

- 只允许两种操作：删全空列、拼接**同一科目**被换行或分页拆开的名称；
- 数字必须逐字符从原文复制，禁止重新输入、补位、四舍五入；
- 块前必须写一行：`【整理视图·非原文】行结构已重排，数值未改动，原文见 L####-L####`；
- 原文中值为空的科目要保留在表里，不得省略；
- 原文块仍须给出，不能用整理视图替代。

### 3. 回执（格式见下节）

## 读后回执（每次读取成功都要给）

```text
定位: 财务报告-合并财务报表项目注释 > 3、应收账款 [financial_report_notes_item_3]
行号: 6148-6241（94 行，1 段）
校验: ok（行首 "3、应收账款"）
已读: 6148-6241
续节: 无
提示: 无
```

字段固定，不要省略：

- 定位：完整章节路径 + `chapter_id`
- 行号：`line_start-line_end`、总行数、段数
- 校验：`ok` 或 `fail 原因`；失准时写「索引失准，已按正文修正」；标题确认缺失、按正文行标签定位时写「索引失准（{chapter_id} 标题缺失）」
- 已读：实际读了的行段（多段时全部列出）
- 续节：`无` / `未读` / `已读 <行号>`
- 提示：口径（合并/母公司）、跨块、缺章、索引缺陷、是否还有未读子节点；没有就写「无」

## 禁止的加工（任何一条都算越界）

| 类型 | 例子 | 处理 |
|------|------|------|
| 单位换算 | 元→亿元/万元、加千分位、省略小数 | 照抄原值，换算留给调用方 |
| 派生计算 | 同比/环比、占比、毛利率、费用率、税率、每股收益、现金含量、「结构核对」加减法 | 不做 |
| 定性判断 | 增减压因、极厚、承压、双向挤压、质量较高、风险提示、评级 | 不做 |
| 结论与建议 | 主因是…、建议关注…、可继续深挖… | 不做 |
| 跨章节补数 | 为解释本节去读资产负债表或董事会报告做交叉验证 | 不读；在回执「提示」里指出可能相关的 `chapter_id` 即可 |

用户**显式要求**计算时才有出口：另起 `#### 附：派生计算（非本技能口径）`，逐项给出 ①算式 ②每个操作数的取数行号 ③结果，并声明「以上为计算值，原文未列示」。

### 反例（真实发生过的越界，照抄即算失败）

- 把 9 列表格重排成 3 列、给小计加粗 → 只能在标注过的 `【整理视图·非原文】` 里做，且原文块必须同时给出；
- 「经营活动现金流 339.40 亿，同比减少 78.03 亿（-18.7%）」→ 单位换算 + 同比，禁止；
- 「现金存量极厚，占期末总资产比重很高」→ 没读资产负债表就下结论，禁止；
- 「结构核对：1,049.10 − 709.70 = 339.40 亿 ✔」→ 派生计算，禁止。

### 提交前自查

1. 原文块能否与 `read_file` 输出（去掉行号前缀）逐字符对上？对不上就重贴。
2. 答复里有没有出现原文没有的数字？有 → 删。
3. 有没有对金额作形容词判断？有 → 删。
4. 回执字段齐了吗？`校验` 是否如实写了 `ok` / `fail 原因`？

## 校验失败怎么办

`find` / `children` / `at-line` 给出的 `verify: fail(原因)` 表示索引行号不可信（典型是建索引时没捕捉到该章节标题，正文被并进了相邻章节）。脚本**不会**自动改行号，会把 `preview` / `siblings` / `suspect` / `hint` 一起返回。

1. 看 `preview`：行首是正文句子而不是标题 → 索引失准；再看 `siblings` + `suspect`，把前一个同级节点的区间当候选。
2. `scan --range <候选区间> --query <标题关键词>` 找真实标题行；命中后按该行号读取，回执写「索引失准，已按正文修正」。
3. 标题关键词无命中、但正文内容确实存在（`scan` 会提示）→ 改用该表首行科目名（「营业总收入」「资产总计」「经营活动产生的现金流量净额」）在同一区间再 `scan` 一次，命中行号即正文起点；读到后在回执写「索引失准（{chapter_id} 标题缺失）」，并在 `提示` 写「索引缺陷：标题未捕获，已按正文行标签定位，建议重跑 annual-report-prepare」。
4. 上一步仍无命中、且仅确认标题缺失时，允许用**一次** `search_text` 在 `.md` 里搜**科目行标签**（带 `start_line` / `end_line` 夹在候选区间内，`max_results ≤ 10`，不搜章节标题）；命中行必然落在区间内，仍用 `at-line --line <命中行>` 反查归属确认再读。不得把全文搜索变成常规手段。
5. 仍找不到 → 停，报「索引缺陷：{chapter_id} 标题未捕获」并给出已确认的可用行号（若有），建议重跑 `annual-report-prepare` 的补缺与校验。**禁止**为找一节而通读整章或整份年报。

输出块含义、完整处理顺序与 `search_text` 例外的约束见 `extensions/skills/annual-report-reading/references/verify-failure.md`。

## 场景速查

- 审计意见 → `financial_report_audit_report`；三表 → 合并资产负债表 / 合并利润表 / 合并现金流量表；附注科目 → `financial_report_notes` 下的同名节点。
- 会计政策、坏账计提口径 → `financial_report_accounting_policy`（整章 1000–2000 行，先 `scan` 子话题再读）。
- 管理层叙事 → `管理层讨论与分析`（`children` 选小节）；治理 / 股东 / 重要事项 → 对应 `chapter_0x`。

完整映射与分析项口径见 `extensions/skills/annual-report-reading/references/chapter-map.md`；命令参数与输出示例见 `extensions/skills/annual-report-reading/references/script-usage.md`。

## Guardrails

- 只读。禁止写文件、禁止修改 `.sections.json`、禁止删除任何文件；结果由调用方自己写出。
- 禁止用 `read_file` 读整个索引或整份年报；正文单次不超过 400 行，索引定位只走 `locate_section.py`。
- 禁止按「第X节」编号定位；禁止一次 `find` 的多个命中当作可读区间一起读。
- 禁止跳过层级直接全文搜索：定位必须走 一级 → 二级 → `find`（唯一例外见「校验失败怎么办」第 4 步）。
- `verify: fail` 时禁止硬读。先 `preview` → `siblings` → `suspect` → `scan`；仍不确定就报索引缺陷。
- 默认合并口径；母公司附注不在索引范围内，不得按标题猜行号。
- 不做金额判断、不给风险评级、不写分析结论——那些属于分析类技能。输出必须满足「输出契约」：原文逐字、不换算、不派生计算、不跨章节补数；违反任一条即视为本技能执行失败。
- 索引不存在时不要顺手建索引；交给 `annual-report-prepare`。
- 本技能的脚本必须属于「已启用技能」目录才能被 `run_python_script` 执行；执行报「脚本不在已启用技能目录内」时，提示用户启用 `annual-report-reading`，不要改用 `run_command` 绕过。
