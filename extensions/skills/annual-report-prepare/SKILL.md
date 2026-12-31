---
name: annual-report-prepare
description: 为 A 股准备年报、半年报三件套（下载 PDF → 转 Markdown → 建报告期感知索引）；季报仅尽力下载、索引不保证。支持单票单期，也支持多股票、多年份批量。触发词包括"下载年报/半年报/中报"、"准备报告"、"PDF转Markdown"、"建索引"、"download financial reports"、"pdf to md"等。
---

# 财报准备（下载 → 转写 → 建索引）

为用户指定的股票与报告期准备三件套：PDF、Markdown、同级章节索引。**完整支持年报与半年报**；季报可走下载入口，但转写/索引为尽力而为、不保证校验通过。支持一只或多只股票、一个或多个报告期。按「股票 × 报告期」逐份处理：每份按产物链级联检查，缺哪环就从哪环起重跑。不要通读报告。

## 任务范围

- 解析用户意图得到一组 `(code, 报告期)`；单票单期与批量（多股票、年份区间、近 N 年、`names`）均可
- 下载阶段可一次拉多票/多年份；转写与建索引仍按每份报告独立执行级联
- **年报 / 半年报**：按完整三件套交付（PDF → MD → 索引 v3 → 校验）
- **季报**：仅尽力下载；若用户仍要求转写/索引，可尝试但不得按年报/半年报完整性标准交卷；缺章或校验失败记 `status: failed` 并说明「季报索引不保证」
- 未指定年份时：可按用户「近 N 年」展开；完全未说年份则先问清，或明确告知将使用脚本默认（当前年往前 5 年）再执行
- 原因说明：链路长时批量会占上下文——优先先批量下载，再逐份转写/建索引；交卷时用清单汇总，不要贴正文

## 只认的路径

其它目录里的文件不算已有，不读、不搬。

```text
base_dir = data/reports
```

- 上面是报告根目录默认值。执行前先看系统提示词有没有另给 `base_dir = ...`；有则以系统提示词为准。
- `{base_dir}` 指解析后的值。路径相对项目根，用 `/`。

| 产物 | 路径 |
|------|------|
| PDF | `{base_dir}/pdf/{code}/{stem}.pdf`（默认 `data/reports/pdf/{code}/`） |
| Markdown | `{base_dir}/md/{code}/{stem}.md` |
| 索引 | `{base_dir}/md/{code}/{stem}.sections.json` |
| 审计记录 | `{base_dir}/md/{code}/{stem}.sections.audit.json` |

`{stem}` 与 PDF 文件名去掉扩展名相同（下载脚本按公告标题命名）。PDF、Markdown、索引用同一个 stem。

忽略 `{base_dir}/index/`、`{base_dir}/{code}/1_pdf/`、`2_markdown/`、`3_split/` 以及其它约定外路径。

## 脚本一览

| 脚本 | 说明 |
|------|------|
| `scripts/download_report.py` | 多数据源下载编排器（支持多票、年份区间） |
| `scripts/sources/*.py` | 巨潮 / 东方财富 / 新浪爬虫 |
| `scripts/pdf2markdown_fast.py` | PDF→MD（pdfplumber） |
| `scripts/build_outline_index.py` | **统一主路径**：多源锚点融合 → MD 行号；歧义时输出模型审查包 |
| `scripts/build_minimal_index.py` | **兼容/诊断**：仅用 Markdown 目录的补缺来源 |
| `scripts/fill_sections_index.py` | 把 MD fallback 中缺的顶层/children 合并进主索引 |
| `scripts/validate_sections_index.py` | 校验索引与同级 audit 状态 |

### 四步速查（参数照抄，默认不要用 `--help` 探测）

```text
① 下载     download_report.py          kwargs={"stock": "{code}", "start": {year}, "end": {year}, "category": "{category}", "save_dir": "{base_dir}/pdf"}
② 转写     pdf2markdown_fast.py        argv=["{pdf}", "-o", "{md}"]
③ 建索引   build_outline_index.py      argv=["--pdf", "{pdf}", "--md", "{md}", "--output", "{index}", "--pretty"]
④ 校验     validate_sections_index.py  argv=["{index}"]
```

只在上面模板报「参数错误」时，才对单个脚本用一次 `--help`；参数已齐全就不要探测。

**优先 `run_python_script`**（cwd=项目根）。**禁止 `cd`**。仅当专用工具不可用时再用 `run_command`。

### 技能运行前置与错误处理

- 当前 Agent 必须先挂载/启用 `annual-report-prepare`；子 Agent 的动态 skill 还会被裁剪到父 Agent 已授权范围。
- 只允许调用上表和调用模板中列出的真实入口，禁止猜 `prepare_reports.py`、`prepare_report.py`、`fetch_report.py`、`main.py` 等别名。
- `run_python_script` 返回「当前 Agent 未启用任何技能」或文件工具返回「禁止访问敏感目录: extensions/skills/annual-report-prepare」时，说明技能未挂载，立即停止并报告 `status: failed`、`reason: annual-report-prepare skill not mounted/authorized`。不要继续探测脚本或改用其它路径。
- 脚本不存在时只核对本文给出的入口名；不要连续尝试多个猜测路径。真实下载入口固定为 `scripts/download_report.py`。

## 级联预检（确认参数后必须先做）

产物链固定顺序：**PDF → Markdown → 索引**。对每个 `(code, 报告期)` 分别找第一个缺失环节（断点），再决定删什么、从哪跑。多份任务时：可先统一下载缺 PDF 的，再逐份做转写与建索引。

### 1. 确认参数

得到待处理列表：一个或多个 `code`（或可解析名称）× 一个或多个报告期。参数不清时再问；不要因「多票/多年份」拒绝执行。

### 2. 预检匹配（按每份报告）

对每个 `code`，只列举这两个目录（目录不存在 → 该侧全部视为缺失；不要全盘 `find`）：

- `{base_dir}/pdf/{code}/`
- `{base_dir}/md/{code}/`

只认文件名里包含该报告期、且匹配类别的文件：

- 年报：「年度报告」或「年报」，且排除「半年度/半年报/中期报告/季度报告」
- 半年报：含「半年度报告」「半年报」「中期报告」或「中报」
- 季报：含「季度报告」或「季报」
- 含「摘要」的跳过；其它报告期不看

PDF 命中后记下 `stem`（文件名去扩展名）。MD / 索引须与同一 `stem` 对应；PDF 缺失时，仍按报告期+类别匹配 md 目录里待清理的旧 MD / `.sections.json`。

### 3. 找断点 → 先删下游 → 从断点重跑

对每份报告，按 **PDF → MD → 索引** 找第一个缺失环节，记为断点 `k`。

| 断点 | 先删除（即使文件还在也要删） | 再执行 |
|------|------------------------------|--------|
| PDF 缺失 | 本期已匹配到的 MD + `.sections.json` + `.sections.audit.json`（含孤立产物） | 步骤 1 → 步骤 2 → 步骤 3 |
| PDF 有、MD 缺失 | 同 stem（或本期匹配到）的 `.sections.json` + `.sections.audit.json` | 步骤 2 → 步骤 3 |
| PDF+MD 有、索引缺失 | （下游已无，无需删） | 步骤 3 |
| 三件文件名都在 | 见下方「不能直接 ready」 | 可能仍需步骤 3 |

**不能直接 `ready`（即使 PDF+MD+索引文件都在）**：

- 缺少同级 `.sections.audit.json`，或 audit `status` 不是 `ready`
- 索引 `index_version` 为 2，或缺少 v3 字段（`report_type` / `period_start` / `period_end` / `period_label`）
- 对索引跑 `validate_sections_index.py` 后 `errors` 非空

上述情况：先删该 stem 的 `.sections.json` + `.sections.audit.json`，再从步骤 3 重建。仅当三件齐全、audit=`ready`、且校验无 errors 时，才记该份 `status: ready` 并跳过。

硬性要求：

- **级联失效**：断点之后的环节一律重跑，下游文件「在」也不能跳过
- **先删后建**：重跑前先删断点之后的对应文件，避免旧 stem / 孤立文件把目录搞乱
- 删除范围仅限该 `code` + 该报告期匹配到的文件；不动其它股票或其它报告期
- 下载后 `stem` 以新 PDF 为准；PDF 断点时预检匹配到的旧 MD/索引（即使 stem 不同）也要清掉
- 「有索引无 MD」= MD 断点（先删索引 → 转写 → 建索引）；若 PDF 也无则升为 PDF 断点
- 删除用 `run_command`（如 `rm` / `del`）针对具体文件路径；禁止 `rm -rf` 整目录

---

## 步骤 1：下载 PDF

通过巨潮、东方财富、新浪等多数据源下载。某一源失败时自动切下一源；全部失败则提示用户。

| 优先级 | 数据源 | 类型 |
|--------|--------|------|
| 1 | 巨潮资讯网 (cninfo) | API |
| 2 | 东方财富 (eastmoney) | API |
| 3 | 新浪财经 (sina) | 网页 |

### 参数提取

| 用户表述 | 参数 | 示例 |
|----------|------|------|
| 单个年份（如「2024 年报」） | `--start` 与 `--end` **相同** | `--start 2024 --end 2024` |
| 年份区间（如「2020–2024」） | `--start` / `--end` 分别为起止年 | `--start 2020 --end 2024` |
| 近 N 年 | 换算为起止年后传入 | 近 3 年 → 当前年起算 |
| 多只股票 | `--names` 逗号分隔（不要重复传 `--stock`） | `--names 茅台,五粮液` |
| "年报" / "年度报告" | `--category 年报` | 默认 |
| "半年报" / "中报" | `--category 半年报` | |
| "季报" | `--category 季报` | 仅尽力下载；Q1/Q3 未区分，索引不保证 |

批量时优先一次 `download_report.py` 拉齐缺 PDF 的票/年份，再进入转写。

### 调用模板

单票单期：

```text
run_python_script(
  script_path="extensions/skills/annual-report-prepare/scripts/download_report.py",
  kwargs={"stock": "600519", "start": 2024, "end": 2024, "category": "年报", "save_dir": "{base_dir}/pdf"},
  timeout_seconds=120
)
```

半年报 / 中报同样走单票单期模板，只改 `category`，不要改脚本入口：

```text
run_python_script(
  script_path="extensions/skills/annual-report-prepare/scripts/download_report.py",
  kwargs={"stock": "002027", "start": 2026, "end": 2026, "category": "半年报", "save_dir": "{base_dir}/pdf"},
  timeout_seconds=120
)
```

任务说「2026 半年报 / 中报 / 中期报告」时，年份仍是 2026，`category` 必须是 `半年报`；下载成功后以脚本返回的新 PDF 路径作为 `stem`，不要自行拼成年度报告文件名。

多票多年份：

```text
run_python_script(
  script_path="extensions/skills/annual-report-prepare/scripts/download_report.py",
  kwargs={"names": "茅台,五粮液", "start": 2020, "end": 2024, "category": "年报", "save_dir": "{base_dir}/pdf"},
  timeout_seconds=300
)
```

其它 kwargs：`name`（单只）/ `names`（多只）/ `source`（取值 `cninfo` / `eastmoney` / `sina`，默认按该优先级自动切换）。

```bash
python extensions/skills/annual-report-prepare/scripts/download_report.py \
  --stock 600519 --start 2024 --end 2024 --category 年报 --save-dir {base_dir}/pdf

python extensions/skills/annual-report-prepare/scripts/download_report.py \
  --names 茅台,五粮液 --start 2020 --end 2024 --category 年报 --save-dir {base_dir}/pdf
```

下载成功后直接用脚本打印的路径，**不要再 `find` / 全量 `list_files` 探路**。

仅支持 A 股。完整名称映射见 `scripts/download_report.py` 的 `STOCK_NAME_MAP`。

---

## 步骤 2：PDF 转 Markdown

使用 `pdf2markdown_fast.py`（pdfplumber）。脚本会自动安装缺失依赖。

对每份缺 MD 的报告各跑一次（批量时逐份调用，不要通读 PDF）。

```text
run_python_script(
  script_path="extensions/skills/annual-report-prepare/scripts/pdf2markdown_fast.py",
  argv=[
    "{base_dir}/pdf/002415/002415_2025年年度报告_2025.pdf",
    "-o", "{base_dir}/md/002415/002415_2025年年度报告_2025.md"
  ],
  timeout_seconds=120
)
```

**必须传 `-o`**，写成 `{base_dir}/md/{code}/{stem}.md`。不要写到 PDF 同目录。脚本会自动创建输出目录。转换成功后直接进入建索引，不要再探路。

---

## 步骤 3：建章节索引

给一份报告生成最多两级的 chapter 索引 JSON。主脚本统一融合 PDF 书签、目录 GOTO 链接、目录文本、PDF 正文标题和 Markdown 目录/正文证据，最终行号始终落在已转写的 Markdown 上。不要通读报告。步骤 3 需要同 stem 的 PDF + MD 都已就绪。

### 强制执行顺序（违反即失败）

| 顺序 | 动作 |
|------|------|
| 3.1 | 跑 `build_outline_index.py` 的统一自动流程（文件名无法判断报告期时可加 `--report-type annual\|semiannual`） |
| 3.2 | 退出码含义：`0`=成功写出索引；`2`=`needs_model_decision`（读审查包仲裁）；`1`=失败（stdout 含 `status: failed` / error，记 failed 或按错误决定是否补缺，不要当仲裁） |
| 3.3 | 退出码 `2` 时，用 `--choice chapter_id=candidate_id` 与 `--expect-fingerprint` 重跑；多个待决章节可重复传 `--choice` |
| 3.4 | 只有退出码 `0` 且 audit 为 `ready` 后，才跑 `validate_sections_index.py` |
| 3.5 | **Agent 目视检查**章节树是否完整（只读 `.sections.json`） |
| 3.6 | 仍缺章/错位时，才使用 minimal + fill 兼容补缺闭环；仍失败则记 failed |

### 模型仲裁规则

退出码 `2` 不是脚本异常，而是 `needs_model_decision`。stdout 审查包已经包含每个待决章节的候选行及该行前后各 5 行，不允许再读取年报正文扩大上下文。

当前 Agent 只能执行以下动作：

1. 比较审查包中的候选上下文。
2. 为每个 pending 章节选择一个**真实正文标题**的 `candidate_id`。
3. 用原命令加 `--choice` 重跑。

选择时排除目录行、表格行、正文交叉引用、页码和“续”页；不得创造审查包之外的候选，也不得手写行号。

```text
run_python_script(
  script_path="extensions/skills/annual-report-prepare/scripts/build_outline_index.py",
  argv=[
    "--pdf", "{base_dir}/pdf/<code>/<stem>.pdf",
    "--md", "{base_dir}/md/<code>/<stem>.md",
    "--output", "{base_dir}/md/<code>/<stem>.sections.json",
    "--choice", "financial_report_consolidated_income_statement=cand_L6854",
    "--expect-fingerprint", "<审查包里的 input_fingerprint>",
    "--pretty"
  ]
)
```

如果当前模型也无法从候选中确定入口，才允许使用 Markdown 1-based 行号做受控覆盖：

```text
--manual-line financial_report_consolidated_income_statement=6854
```

人工覆盖只作为模型仲裁失败后的兜底，不允许在正常待决流程中绕过候选判断。

### 审计文件

建索引时同级生成 `{stem}.sections.audit.json`，记录输入哈希、证据来源统计、候选分数、最终选择和 warnings。`.sections.json` 契约不变。

- `status: ready`：正式索引已写出，可校验。
- `status: needs_model_decision`：没有写出正式索引，必须完成模型仲裁。
- `status: failed`：保留错误原因，不得交卷。

### 兼容补缺闭环

统一自动流程已覆盖无书签、部分书签和 PDF 正文标题被 Markdown 漏转的情况。只有自动流程成功但目视仍缺章/children 时，才运行以下兼容路径：

1. `build_minimal_index.py` → 临时 `{stem}.sections.md-fallback.json`
2. `fill_sections_index.py` 合并缺章或空 children
3. 删除临时 fallback 文件
4. 再跑 `validate_sections_index.py`
5. 再看一次 `.sections.json`

### 校验结果判定

校验 stdout 为 `{"errors":[...],"warnings":[...]}`；`errors` 非空 → 非 0，否则 → 0。

| 情况 | 动作 |
|------|------|
| `errors` 为空（无论 `warnings`） | 进入 Agent 目视检查；检查通过则记下路径，继续下一份或交卷 |
| `errors` 非空，或 audit 不是 `ready` | 不交卷；按错误决定重跑仲裁或补缺 |
| 目视发现缺章 / 标题错位 / 缺 children | 先跑兼容补缺闭环；仍失败则记 failed |

**`warnings` 不是失败，也不单独触发补全。** 禁止因 warning 继续 `search_text`/`read_file` 扫年报或手写索引。

v3 索引会按报告期校验必需财务节点：年报要求审计报告、三张合并报表、会计政策和合并附注；半年报要求三张合并报表、会计政策和合并附注，审阅报告存在时使用独立 `financial_report_review_report` 节点。`quarterly` 不强制上述必需财务节点（索引不保证）。

禁止：用 grep/read 扫全文替代脚本；因 warning 或标题错位长探索；改写 Output contract；通读 `scripts/*.py` 或预读全部 `references/`；手写整份索引。

### Agent 完整性检查清单（目视，非代码 assert）

只读 `{stem}.sections.json` 的 `chapters`（标题 / `chapter_id` / 行号 / children）。**禁止为做本检查去读年报 `.md`。** 检查：

- 顶层是否有：公司简介/主要财务指标、管理层讨论与分析（或明显同义标题）
- 年报是否具备审计、合并资产负债/现金流/利润、会计政策、合并附注；半年报是否具备合并资产负债/现金流/利润、会计政策、合并附注，审阅报告存在时应有独立审阅节点
- 简介章 / 管理层讨论章是否有合理 `children`；`financial_report_notes` 是否有附注科目 `children`
- 有无空区间、行号明显乱序/重叠（仅凭 JSON 判断）
- **标题错位（高优先级）**：`financial_report_*` 的 `title` 在去掉 `财务报告-` 前缀后，应能对应审计/审阅报告、合并资产负债表、合并利润表、合并现金流量表、会计政策或合并附注。校验器已做语义检查；若仍发现错位，不手改 JSON。

任一项明显缺失或错位 → 走兼容补缺闭环；全部看起来齐全 → 交卷该份。

### 调用模板

统一自动流程：

```text
run_python_script(
  script_path="extensions/skills/annual-report-prepare/scripts/build_outline_index.py",
  argv=[
    "--pdf", "{base_dir}/pdf/<code>/<stem>.pdf",
    "--md", "{base_dir}/md/<code>/<stem>.md",
    "--output", "{base_dir}/md/<code>/<stem>.sections.json",
    "--pretty"
  ]
)
```

兼容补缺（仅在 3.6）：

```text
run_python_script(
  script_path="extensions/skills/annual-report-prepare/scripts/build_minimal_index.py",
  argv=[
    "{base_dir}/md/<code>/<stem>.md",
    "--output", "{base_dir}/md/<code>/<stem>.sections.md-fallback.json",
    "--pretty"
  ]
)

run_python_script(
  script_path="extensions/skills/annual-report-prepare/scripts/fill_sections_index.py",
  argv=[
    "{base_dir}/md/<code>/<stem>.sections.json",
    "--from", "{base_dir}/md/<code>/<stem>.sections.md-fallback.json",
    "--output", "{base_dir}/md/<code>/<stem>.sections.json",
    "--pretty"
  ]
)
```

补缺后删除临时 `{stem}.sections.md-fallback.json`，再跑校验。

```text
run_python_script(
  script_path="extensions/skills/annual-report-prepare/scripts/validate_sections_index.py",
  argv=["{base_dir}/md/<code>/<stem>.sections.json"]
)
```

`--output` 必须是 Markdown 同级 `<stem>.sections.json`；已存在则覆盖。不要写到 `{base_dir}/index/`。

### Output contract（不可协商）

顶层至少：`report_file`、`company`、`ticker`、`year`、`report_type`、`period_start`、`period_end`、`period_label`、`index_version`、`chapters`

每个 chapter 至少：`chapter_id`、`title`、`line_start`、`line_end`；普通章节可带 `chapter_role`，附注章节可带 `children`。

新生成索引使用 `index_version: 3`。主路径 `report_type` 取 `annual` 或 `semiannual`（`quarterly` 仅尽力，不保证索引完整）。年报常用 `period_start=YYYY-01-01`、`period_end=YYYY-12-31`；半年报常用 `period_start=YYYY-01-01`、`period_end=YYYY-06-30`。普通章节角色取 `profile`、`mda`、`governance`、`important_matters`、`share_capital`、`bonds` 或 `other`。若会计政策位于合并附注内部，可用 `contained_in: financial_report_notes` 标记嵌套区间。

脚本行为：顶层锚点由 PDF 书签、目录链接、目录文本、PDF 正文标题和 Markdown 目录/正文融合产生；`财务报告` 不保留为父节点，报表条目提升为 `财务报告-xxx`；仅对「公司简介和主要财务指标」「管理层讨论与分析」「财务报告-合并报表附注」展开一层 children；最多两级。行号始终相对 Markdown。

### 失败回退（仲裁或补缺后仍失败）

模型仲裁与补缺均已用尽后，**立刻**将该份记为失败，不要进入长程修复：

1. 可选：只读 `references/` 中**一个**相关规则文件（非必须）
2. 可选：只读 `.sections.audit.json` 或审查包确认失败原因，不得据此手改整份索引
3. 该份输出 `status: failed` + 一句 `reason`（如「利润表/现金流量表标题错位，outline 与 MD fallback 均未能纠正」）
4. **立即继续下一份**（批量时）；不得为修这一份再开多轮工具。除非用户明确只要这一份，否则禁止在失败票上继续探索

不要通读年报手写整份索引。单份失败不等于整批失败。

### Canonical rule files

- `references/index-generation-rules.md`
- `templates/section-index-template.json`（半年报结构样例）

不要读 `references/usage-examples.md` 或 `references/section-priority-rules.md`（已废弃，属于旧阅读技能）。

### Guardrails

- 不要默认读整份年报；不要把目录命中当正文命中
- 目视检查与补缺阶段：只碰 `.sections.json` 与索引脚本；发现错位就走 fill，不在 MD 正文里考古
- 不要输出旧平面 `sections`；不要保留原始 `财务报告` 父节点；不要把附注展到第三层
- 路径相对项目根 + `/`；禁止盘符路径；禁止 `cd`

---

## 交卷

按每份报告列清单；不要贴 PDF、Markdown 或索引正文。

单份：

```text
code: 600519
year: 2024
status: ready
pdf: {base_dir}/pdf/600519/<stem>.pdf
markdown: {base_dir}/md/600519/<stem>.md
index: {base_dir}/md/600519/<stem>.sections.json
```

多份时逐条列出（或表格），并给一句汇总，例如 `ready 8 / failed 1 / total 9`。失败条目写 `status: failed` 与一句 `reason`。
