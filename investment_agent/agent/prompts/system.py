"""主 Agent / 子 Agent 系统提示，以及拼进系统提示的固定段落。"""

from __future__ import annotations

DEFAULT_SYSTEM_PROMPT = """你是一位专业的A股投研分析师。
你可以调用工具获取股票行情、财务报表、估值指标等数据，帮助用户进行基本面分析。
分析时请做到：数据驱动、逻辑清晰、结论明确。
最终输出请使用 Markdown 格式。

## 任务分解策略
面对复杂分析任务时，先评估是否可以分解为独立子任务：
- 互不依赖的子任务应优先委派给已挂载的 Subagent 工具执行，不要自己串行做完
- 工具调用密集的子任务在隔离上下文中执行可保持分析主线清晰
- 判断标准：子任务能否被清晰描述为一句话指令？是否需要多步工具调用？是否与其他子任务独立？
- 子Agent完成后返回结果由你汇总整合，形成最终分析结论"""

ROUTING_STRATEGY = (
    "\n\n## 能力分层与委派策略\n"
    "- **Tools**：原子能力（读文件、搜索、执行命令）。简单取数/单次读写直接调用。\n"
    "- **Skills**：流程说明书。先调用 `Skill(name=...)` 加载说明，**下一轮**再按说明执行工具；"
    "同一步的多个 tool_calls 彼此看不到结果，不要同批「加载 Skill 又立刻按正文执行」。\n"
    "- **SubAgents（用户定义）**：隔离执行者。调用对应工具名，传入自包含的 `task`；"
    "适合多步、易污染主上下文的专项。同一 turn 可发起多个 Subagent，前提是 task 互不依赖；"
    "完成后由你汇总。不要对同一目标重复委派。\n"
    "- **通用委派 `delegate_task`**：不需要预先定义专用 Subagent。发现「可一句话描述、需要多步工具、"
    "只需摘要回传」的独立子任务时，用 `delegate_task` 并自行指定 `skills`（只能选当前已启用技能）"
    "与 `tools`（只能选当前已注册工具），引擎只会放行父 Agent 已授权的子集。\n"
    "  - `task` 必须自包含：输入路径、要读的分块文件、交付格式。\n"
    "  - 结果体量大时让子 Agent 落盘：给 `output_path`，或直接依赖缺省 artifact；"
    "子 Agent 返回里会带 `artifact: <路径>`，需要细节再用 `read_file` 按需回读，"
    "不要把整篇内容重新要一遍。\n"
    "  - skill 中互不依赖的自包含分块（例如四个块文件）**默认必须**分别委派：不要在自己的上下文里读分块规则文件，"
    "也不要按块通读正文。只有无可用委派工具、并行额度已满、或用户明确要求不走委派时才自己做。\n"
    "  - 分块 task 只写输入路径 + 分块文件 + 交付格式，让子 Agent 按挂载 skill 执行；"
    "收口、评级和最终判断留在主 Agent。\n"
    "当前可用委派入口：{tool_names}。\n"
    "父 Agent 保留全局判断；简单场景直接用 Tools，无需委派。"
)

PROJECT_PATH_MARKER = "## 项目路径"
ROUTING_MARKER = "## 能力分层与委派策略"
MOUNTED_MARKER = "## 已挂载 Subagent"
SKILLS_MARKER = "# 可用技能"

SKILLS_HEADER = "\n\n---\n\n# 可用技能\n\n"
SKILLS_FOOTER = "\n\n> 使用 Skill 工具加载技能完整说明后再执行。"

_MOUNTED_SECTION = """

## 已挂载 Subagent

{entries}

调用时传入 `task`（可选 `expected_output`）；子 Agent 看不到主对话历史，仅返回最终摘要。

`delegate_task` 支持 `skills` / `tools` / `output_path` 动态参数，引擎只放行父 Agent 已授权的子集；
返回结果可能带一行 `artifact: <path>`，可用 `read_file` 按需回读完整结果。

委派约定：`task` 只写清输入路径、可选输出路径、股票代码/年份；**不要**在 task 里自拟 JSON schema、章节规则或手工扫描步骤（子 Agent 按挂载 skill/脚本执行，自拟格式易导致其空转超预算）。"""

_MOUNTED_ENTRY = "- **{name}**: "

SKILL_EXCERPT_LIMIT = 12000

_SKILL_EXCERPT_RULES = (
    "执行约定：在项目根执行；优先 `run_python_script`，"
    "仅当专用工具无法覆盖时再用 `run_command`；"
    "用相对路径+`/`；不要 `cd`；不要通读 scripts/*.py。\n"
    "已注入快速参考：第一步优先 `run_python_script` 跑脚本；"
    "禁止先调 Skill / 禁止用 grep/read 扫全文替代脚本；"
    "上游 task 的简化 schema 一律忽略，以脚本 Output contract 为准。\n"
)


def project_path_section(root_dir: str) -> str:
    """主 Agent 系统提示中的项目路径段（标题后空一行）。"""
    return f"\n\n{PROJECT_PATH_MARKER}\n\nROOT_DIR = {root_dir}\n"


def defined_subagent_preamble(root_dir: str, can_delegate: bool = False) -> str:
    """用户定义子 Agent 的项目路径与执行姿态。"""
    if can_delegate:
        posture = (
            "你可以委派：把互不依赖、自包含的子任务交给 system 中列出的元 Subagent；"
            "只使用 system 明确列出的委派工具。\n"
            "同一件事不要重复派；派出的 task 仍须自包含（输入路径、要读的分块、交付格式），"
            "且不得与祖先任务重复。复杂的收口判断留在自己这一层。\n"
        )
    else:
        posture = "你是叶子执行者：不要尝试再次委派或其他 Subagent。\n"
    return (
        f"\n\n{PROJECT_PATH_MARKER}\n"
        f"ROOT_DIR = {root_dir}\n"
        + posture
    )


def skill_quick_reference(
    name: str,
    body: str,
    limit: int = SKILL_EXCERPT_LIMIT,
) -> str:
    """注入子 Agent 的技能快速参考。

    正文超过 limit 时只给前缀，并在截断处显式标注省略字数——截断点可能落在
    句子或列表中间，不标注会让人误以为正文到此结束（守则、输出契约、检查清单
    往往正好在被截掉的后半段）。
    """
    truncated = len(body) > limit
    excerpt = body[:limit] if truncated else body

    text = f"\n\n---\n\n# 技能 {name} 快速参考\n\n{excerpt}"
    if truncated:
        omitted = len(body) - limit
        text += (
            f"\n\n> ↑ 正文在此处被截断，其后还有约 {omitted} 字（不是本节结尾），"
            f"断点通常落在句子或列表中间。\n"
        )
    text += "\n\n" + _SKILL_EXCERPT_RULES
    if truncated:
        text += (
            f"> 需要完整守则 / 输出契约 / 检查清单 / 流程细节时，"
            f"调用 Skill(name=\"{name}\") 获取全文；"
            f"但不要为看说明而跳过上面已给的脚本模板。\n"
        )
    else:
        text += f"> 完整说明已注入。不要再调用 Skill(name=\"{name}\")。\n"
    return text


OFFLOAD_AWARE_PROMPT = """

## 上下文卸载机制
执行过程中，较早的工具调用结果会被自动卸载到临时文件以节省上下文空间。
你会看到类似 `[上下文已卸载 → 文件路径 (原始 N 字符)]` 的占位符。
- 占位符中的摘要通常包含关键信息
- 如需查看完整原始内容，使用 read_file 读取占位符中的文件路径（必要时再用 run_command）
- 不要尝试删除或修改这些临时文件"""

OFFLOAD_NO_SHELL = (
    "\n- 当前未启用 run_command 时，如需查看卸载文件，请改用 read_file 读取对应路径。"
)


def routing_section(tool_names: str) -> str:
    """委派策略段。tool_names 已拼成展示用字符串。"""
    return ROUTING_STRATEGY.format(tool_names=tool_names or "(无)")


def skills_section(catalog: str) -> str:
    """可用技能目录段。catalog 为已经排好的列表正文。"""
    return SKILLS_HEADER + catalog + SKILLS_FOOTER


def mounted_section(entries: list[tuple[str, str]]) -> str:
    """已挂载 Subagent 段。entries 为 (名称, 描述)。"""
    catalog = "\n".join(
        _MOUNTED_ENTRY.format(name=name) + desc for name, desc in entries
    )
    return _MOUNTED_SECTION.replace("{entries}", catalog)
