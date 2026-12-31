# Index generation rules

当某份年报还没有章节索引时，先按本规则生成 **chapter index JSON**，再进入后续阅读流程。

## Goal
索引的目标不再是输出少量平面 `sections`，而是生成一份**最多两级的章节树**，帮助后续：
- 先按目录理解整份年报结构
- 直接按行号回查关键章节
- 在不同公司、不同年份标题略有差异时，仍然尽量使用报告里的真实标题

## 多源锚点融合、模型仲裁补缺
生成顺序约定：

1. **统一主路径**：融合 PDF 书签、目录 GOTO 链接、目录文本、PDF 正文标题和 Markdown 目录/正文证据，在 Markdown 中定位真实 `line_start` / `line_end`
2. **自动消歧**：标题精确度、标题行特征、目录排除、页码距离和来源可信度足以区分时直接选定
3. **模型仲裁**：仍有多个相近候选时，脚本退出码 `2`，stdout 给出候选及前后各 5 行；当前 Agent 只选择一个 `candidate_id`，通过 `--choice` 重跑并携带 `--expect-fingerprint` 防止输入已变化
4. **兼容补缺**：模型仲裁成功但目视仍缺 children 时，才使用 `build_minimal_index.py` + `fill_sections_index.py`；仍失败则标记 failed

约束不变：

- 行号**始终以 Markdown 为准**（不因书签页码改写正文）
- Output shape、财务报告提升、最多两级、children 仅限指定父节点 —— 与下文规则相同
- 转写引擎仍是 pdfplumber；PDF 证据读取与转写分离
- 正式索引必须等 audit 为 `ready`；`needs_model_decision` 不写正式 `.sections.json`
- 模型不得手写行号；只能从审查包候选 ID 中选择，或在模型失败后使用受控 `--manual-line`

## Output shape
`templates/section-index-template.json` 是**半年报结构样例**（示意正整数行号）。年报将 `financial_report_review_report` 换为 `financial_report_audit_report`（标题 `财务报告-审计报告`），且会计政策通常为独立顶层节点（无 `contained_in`）。

输出采用统一的 chapter 树结构：

```json
{
  "report_file": "data/reports/md/600519/600519_2025年半年度报告_2025.md",
  "company": "<company>",
  "ticker": "<ticker>",
  "year": 2025,
  "report_type": "semiannual",
  "period_start": "2025-01-01",
  "period_end": "2025-06-30",
  "period_label": "2025年半年度",
  "index_version": 3,
  "chapters": []
}
```

每个节点至少包含：
- `chapter_id`
- `title`
- `line_start`
- `line_end`
- 可选 `children`
- 普通顶层章节可选 `chapter_role`
- 财务节点可选 `contained_in`

### v3 报告期字段

新生成索引使用 `index_version: 3`，并增加：

- `report_type`：主路径为 `annual` / `semiannual`；`quarterly` 仅尽力下载/索引，不保证必需财务节点与 period 日期完整
- `period_start`、`period_end`：报告期起止日期（年报常用 `YYYY-01-01`～`YYYY-12-31`，半年报常用 `YYYY-01-01`～`YYYY-06-30`）
- `period_label`：如 `2025年半年度`、`2025年年度`

普通顶层章节可带 `chapter_role`：`profile`、`mda`、`governance`、`important_matters`、`share_capital`、`bonds`、`other`。children 是否允许由角色决定，不再只依赖固定的 `chapter_02` / `chapter_03`。

半年报的审阅报告使用 `financial_report_review_report`，不得复用 `financial_report_audit_report`。若会计政策只在合并附注内部出现，可让 `financial_report_accounting_policy` 的行号区间包含于附注，并写 `contained_in: financial_report_notes`。

## Core rule
索引以**行号为主、标题为辅**：
- `line_start` / `line_end` 用于后续直接读取
- `title` 使用报告里实际命中的标题，不轻易改写
- `chapter_id` 提供稳定标识

## Top-level chapter rule
顶层标题同时支持 `第X节` 和 `第X章`。若标准目录缺失，可使用可靠的一级 PDF 书签；封面、目录、封底和无意义前置页不得成为章节。

### 普通顶层章节
第一步读取目录后：
- 除最后一个 `财务报告` / `财务会计报告` 外，其余顶层章节都进入顶层 `chapters`
- 名称优先以目录中识别到的**实际标题**为准
- 再按原流程去正文定位真实 `line_start`

### 财务报告特殊处理
最后一个 `财务报告` 不保留为父节点，而是只索引其下一层关键条目，并把它们提升到顶层：
- `财务报告-审计报告`（年报）或 `财务报告-审阅报告`（半年报存在时）
- `财务报告-合并资产负债表`
- `财务报告-合并现金流量表`
- `财务报告-合并利润表`
- `财务报告-重要会计政策及会计估计`
- `财务报告-合并报表附注`

其中：
- 输出名称统一带 `财务报告-` 前缀
- 前缀后的标题使用 canonical alias（如 `审阅报告`、`合并资产负债表`），证据原文仅用于定位行号；半年报审阅节点不得因书签写作「审计报告」而输出错误标题
- 只有 `财务报告-合并报表附注` 允许再展开一层 `children`

## Second-level rule
### 需要展开一层 children 的普通章节
只对以下两个顶层章节建立一层二级索引：
- `公司简介和主要财务指标`
- `管理层讨论与分析`

### 二级标题来源
这些二级标题通常不在目录中完整列出，因此不要依赖目录：
1. 先定位父章节边界
2. 仅在父章节范围内做有界扫描
3. 提取形如 `一、`、`二、`、`三、` 的一层小节标题
4. 标题以原文实际命中名称为准

### 附注 children 规则
对 `财务报告-合并报表附注`：
- 只索引一层主条目，例如 `1、货币资金`、`2、交易性金融资产`
- 同时支持括号编号，例如 `(1) 货币资金`、`（一）货币资金`；带 `(续)` 的后续页归入同名首条
- 不继续递归到 `(a)`、`(b)`、`1.1` 等内部明细
- 不把表格行、页码、页眉页脚当成附注科目条目
- 科目名称以报告原文识别到的实际名称为准，不预设固定清单

## How to locate titles
### 顶层章节（多源融合主路径）
1. 收集 PDF 书签、目录页 GOTO 链接、目录文本、PDF 正文标题和 Markdown 目录
2. 用页码窗口把候选映射到 Markdown 的 `line_start`
3. 按标题精确度、标题行特征、页码距离和证据来源评分
4. 目录行、表格行、页码、交叉引用和续页不得作为章节入口
5. 唯一高分候选自动采用；多个相近候选输出审查包交给当前 Agent 模型仅选择候选 ID
6. 用下一个已确认顶层节点的 `line_start - 1` 作为当前节点 `line_end`

### 二级标题
1. 先定位父章节边界
2. 在父章节内逐行扫描，识别看起来像一层小节标题的行
3. 对跨行或断裂标题，允许拼接 2-3 行窗口后再判断
4. 只在扫描法明显不稳定时，才退回“读取整个父章节后一次性提取”的兜底策略

### 财务报告条目
1. 先定位 `财务报告` 根章节，但不输出它
2. 把它仅作为有界搜索窗口的开始
3. 在该窗口内融合书签、目录、Markdown 标题和 PDF 正文标题，搜索指定的关键条目
4. 标题匹配覆盖同义标题族，例如 `合并资产负债表`、`合并及公司资产负债表`、`合并及母公司资产负债表`；年份前缀和 `(续)` 后缀不得影响匹配
5. Markdown 漏转标题时，允许用 PDF 正文标题把 `line_start` 定位到对应页的首个有效正文/表格行
6. 标题缺失时，使用报表内容签名兜底；内容签名只在审计/审阅区域之后的财务范围内生效
7. 财务条目按 Markdown 实际行号排序，不强制假设会计政策一定在合并附注之前
8. 对命中节点统一加 `财务报告-` 前缀，并以该条目的 canonical alias 作为输出标题

## How to set line ranges
1. 用真实标题所在行作为 `line_start`
2. 同层下一个已识别标题的前一行作为 `line_end`
3. 若是同层最后一个节点，则以其实际结束处为准
4. 不要让同层节点重叠
5. 不要为了“保险”把大段无关内容并入区间
6. 二级节点必须完全落在父节点区间内

### 半年报财务标题

财务标题允许带 `中期`、`未经审计`、`简要` 等修饰，例如：

- `中期合并资产负债表`
- `未经审计合并利润表`
- `中期简要合并财务报表项目附注`
- `审阅报告`

财务节点在财务报告根章节内独立定位，再按 Markdown 实际行号排序，不假设会计政策一定位于附注之前。

### 附注编号层级

附注主项支持 `1、`、`(1)`、`1.` 三种编号。先按全文候选数量选择报告实际使用的主层级；当同时存在 `1、货币资金` 和 `(1) 货币资金分类` 时，只输出前者，后者属于主项内部内容。

## Quality checks
生成后至少检查（只看索引 JSON，不读年报正文）：
- 顶层 `chapters` 是否按 `line_start` 单调递增
- 是否错误保留了原始 `财务报告` 父节点
- `公司简介和主要财务指标`、`管理层讨论与分析` 是否有一层 `children`
- `财务报告-合并报表附注` 是否有一层 `children`
- 是否出现第三层结构
- `line_start <= line_end`
- 子节点是否完全落在父节点区间内
- **标题是否与 `chapter_id` 语义一致**：例如 `financial_report_consolidated_income_statement` 的 title 应像「合并利润表」，而不是会计政策长句或书签错位碎片；一旦错位，走脚本补缺，不要通读 Markdown 手改

## Guardrails
- 不要默认读取整份年报
- 不要把目录命中直接当成正文 `line_start`
- 不要为财务报告保留原始父节点
- 不要预设附注科目固定名称清单
- 不要把表格行、页码、页眉页脚识别成标题
- 不要继续展开第三层结构
- 发现冲突时只处理审查包中的候选；禁止多轮正文搜索手修
- 自动流程已覆盖无书签、部分书签和 PDF 标题漏转；不要因“无书签”直接降级 minimal
- 只有模型仲裁后仍缺 children / 章节时，才允许 `build_minimal_index` + `fill_sections_index`
- 单份 failed 后继续其余报告，不要为修一张票耗尽 token 预算
