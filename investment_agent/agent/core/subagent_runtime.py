"""用户定义 Subagent 运行时（TaskTool 语义）。

主 Agent 挂载的每个定义暴露为独立工具；调用时创建隔离子引擎，
仅以委托 task 为起点，最终摘要回主对话。

`dynamic` 定义（通用委派入口 `delegate_task`）在调用期接受
`skills` / `tools` / `output_path`：引擎裁剪到父 Agent 已授权的子集，
复杂任务的完整结果落盘，摘要里带回 `artifact:` 路径。
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import AsyncGenerator

from ..config import EngineConfig
from ..prompts import OFFLOAD_AWARE_PROMPT, defined_subagent_preamble, skill_quick_reference
from ..constants import EventType, LoopMode
from ..paths import safe_dirname
from ...config import ROOT_DIR
from .subagent_config import (
    build_child_runtime_compressor,
    resolve_subagent_runtime_config,
)

_log = logging.getLogger(__name__)
_SUBAGENT_TYPE = "subagent"
_DEFAULT_ARTIFACT_NAME = "result.md"


@dataclass
class DefinedSubagentRequest:
    definition: dict
    task: str
    expected_output: str | None = None
    artifact_path: str | None = None  # 子 Agent 落盘完整结果的路径
    notes: list[str] = field(default_factory=list)  # 授权裁剪 / 路径回退提示
    chain: tuple[dict, ...] = ()  # 祖先委派链：[{name, task_fp, delegate_id}]
    task_fp: str = ""


def _task_fingerprint(task: str) -> str:
    """任务文本规范化后的短指纹，用于祖先/兄弟去重。"""
    norm = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", task or "")).strip()
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:16]


def build_subagent_tool_schema(definition: dict) -> dict:
    """将用户定义转为 Anthropic tool schema。"""
    properties: dict = {
        "task": {
            "type": "string",
            "description": "交给该子Agent的完整委托说明，须自包含。",
        },
    }
    if definition.get("dynamic"):
        properties["skills"] = {
            "type": "array",
            "items": {"type": "string"},
            "description": "要挂载的 skill 名列表；只能从父 Agent 已启用 skill 中选择。",
        }
        properties["tools"] = {
            "type": "array",
            "items": {"type": "string"},
            "description": "子 Agent 可用的工具名列表；只能从父 Agent 已注册工具中选择；缺省用内置默认工具。",
        }
        properties["output_path"] = {
            "type": "string",
            "description": (
                "可选。子 Agent 落盘完整结果的路径，必须在 data/ 下；"
                "缺省为 data/tmp/subagents/<父会话>/<委派ID>/result.md。"
            ),
        }
    properties["expected_output"] = {
        "type": "string",
        "description": "期望返回的结果形式（可选）。",
    }
    return {
        "name": definition["name"],
        "description": definition.get("description") or f"委派给子Agent {definition['name']}",
        "input_schema": {
            "type": "object",
            "properties": properties,
            "required": ["task"],
        },
    }


def _strip_sub_prefix(event_type: str) -> tuple[str, int]:
    """剥掉所有前置 sub_，返回 (基础类型, 层数)。"""
    count = 0
    while event_type.startswith("sub_"):
        event_type = event_type[4:]
        count += 1
    return event_type, count


def _forward_event(
    event: dict, subagent_id: str, depth: int, label: str = "",
) -> dict | str | None:
    event_type = event.get("type", "")
    prefix = "sub_" * depth

    if event_type == EventType.DONE:
        return EventType.DONE
    if event_type == EventType.ERROR:
        return EventType.ERROR

    base_type, nested = _strip_sub_prefix(event_type)
    if nested:
        # 内层已带层级前缀：按原有层数重拼，避免 sub_sub_sub_ 叠加
        forwarded = dict(event)
        forwarded["type"] = f"{'sub_' * nested}{base_type}"
        forwarded.setdefault("delegate_id", subagent_id)
        forwarded["parent_delegate_id"] = subagent_id
        forwarded.setdefault("depth", nested)
        forwarded.setdefault("agent_type", _SUBAGENT_TYPE)
        if label:
            forwarded.setdefault("label", label)
        return forwarded

    forwarded = dict(event)
    forwarded["type"] = f"{prefix}{event_type}"
    forwarded.setdefault("delegate_id", subagent_id)
    forwarded.setdefault("depth", depth)
    forwarded.setdefault("agent_type", _SUBAGENT_TYPE)
    if label:
        forwarded.setdefault("label", label)
    return forwarded


def _sync_tokens_from(target, source) -> None:
    """将子引擎用量记入父引擎的 billed_*（费用统计），不占用父 token_budget。"""
    target.billed_input_tokens = getattr(target, "billed_input_tokens", 0) + source.total_input_tokens
    target.billed_output_tokens = getattr(target, "billed_output_tokens", 0) + source.total_output_tokens
    # 子引擎自身也可能带有再委派的 billed_*
    target.billed_input_tokens += getattr(source, "billed_input_tokens", 0)
    target.billed_output_tokens += getattr(source, "billed_output_tokens", 0)
    target.total_cache_read_tokens += source.total_cache_read_tokens
    target.total_cache_creation_tokens += source.total_cache_creation_tokens


def _build_user_prompt(request: DefinedSubagentRequest) -> str:
    parts = [f"任务说明：\n{request.task.strip()}"]
    if request.expected_output and request.expected_output.strip():
        parts.append(f"期望输出：\n{request.expected_output.strip()}")
    if request.notes:
        parts.append("委派提示：\n" + "\n".join(f"- {note}" for note in request.notes))
    return "\n\n".join(parts)


def _to_rel_path(path: str) -> str:
    """绝对路径转相对项目根的 posix 路径（失败时原样返回）。"""
    try:
        return Path(path).resolve().relative_to(Path(ROOT_DIR).resolve()).as_posix()
    except Exception:
        return str(path).replace(os.sep, "/")


def _normalize_name_list(raw) -> list[str]:
    """把模型传入的 skills/tools 规范成去重字符串列表。"""
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = raw.replace("，", ",").split(",")
    if not isinstance(raw, (list, tuple, set)):
        return []
    result: list[str] = []
    for item in raw:
        text = str(item or "").strip()
        if text and text not in result:
            result.append(text)
    return result


def _resolve_dynamic_definition(
    parent, definition: dict, tc_input: dict,
) -> tuple[dict, list[str]]:
    """合并调用期 skills/tools，并裁剪到父 Agent 已授权子集。"""
    resolved = dict(definition)
    notes: list[str] = []
    name = str(resolved.get("name") or "")

    allowed_skills = set(getattr(parent, "_allowed_skill_names", set()) or set())
    base_skills = _normalize_name_list(definition.get("skills"))
    requested_skills = _normalize_name_list(tc_input.get("skills"))
    if requested_skills:
        dropped = [n for n in requested_skills if n not in allowed_skills]
        kept = [n for n in requested_skills if n in allowed_skills]
        if dropped:
            notes.append("未授权的 skill 已忽略：" + "、".join(dropped))
        skills = kept or [n for n in base_skills if n in allowed_skills]
    else:
        skills = [n for n in base_skills if n in allowed_skills]
    resolved["skills"] = skills

    parent_tools = set(getattr(parent, "tool_handlers", {}) or {})
    forbidden = set(getattr(parent, "_mounted_subagent_names", set()) or set())
    forbidden.update({"Skill", name})
    base_tools = _normalize_name_list(definition.get("tools"))
    requested_tools = _normalize_name_list(tc_input.get("tools"))
    if requested_tools:
        kept = [n for n in requested_tools if n in parent_tools and n not in forbidden]
        dropped = [n for n in requested_tools if n not in parent_tools or n in forbidden]
        if dropped:
            notes.append("未授权或不可用的工具已忽略：" + "、".join(dropped))
        tools = kept
    else:
        tools = [n for n in base_tools if n in parent_tools and n not in forbidden]
    resolved["tools"] = tools
    return resolved, notes


def _resolve_artifact_path(
    parent, tc_input: dict, subagent_id: str,
) -> tuple[str, str | None]:
    """解析 artifact 路径；显式路径非法时回退缺省并返回提示。"""
    workspace = str(
        getattr(parent, "subagent_workspace_dir", "data/tmp/subagents")
        or "data/tmp/subagents"
    )
    default_dir = os.path.join(
        ROOT_DIR, workspace,
        safe_dirname(getattr(parent, "session_id", "") or "session"),
        subagent_id,
    )
    default_path = os.path.join(default_dir, _DEFAULT_ARTIFACT_NAME)

    raw = str(tc_input.get("output_path") or "").strip()
    if not raw:
        return default_path, None
    try:
        normalized = raw.replace("\\", "/")
        is_abs = os.path.isabs(normalized) or (
            len(normalized) > 1 and normalized[1] == ":"
        )
        if not is_abs and not normalized.startswith("data/"):
            raise ValueError("必须是 data/ 下的相对路径")
        from ..tools.file_scope_policy import FileScopePolicy

        path = str(FileScopePolicy.check_write_path(normalized))
        if os.path.isdir(path):
            raise ValueError("输出路径是目录")
        return path, None
    except Exception as exc:
        note = (
            f"指定的 output_path 不可用（{exc}），已回退到 "
            f"{_to_rel_path(default_path)}"
        )
        _log.warning("[Subagent] artifact 路径回退: %s", note)
        return default_path, note


def _artifact_instruction(artifact_path: str | None) -> str:
    if not artifact_path:
        return ""
    rel = _to_rel_path(artifact_path)
    return (
        "\n\n## 交付方式\n"
        f"复杂任务把完整结果写入 `{rel}`（推荐输出路径），"
        f"聊天回复只留摘要，并在末尾附一行 `artifact: {rel}`。"
        "短任务不必写文件。\n"
    )


def _published_artifact(request: DefinedSubagentRequest) -> str | None:
    """子 Agent 已写出非空 artifact 时返回其相对路径。"""
    path = request.artifact_path
    if not path:
        return None
    try:
        if os.path.isfile(path) and os.path.getsize(path) > 0:
            return _to_rel_path(path)
    except OSError:
        return None
    return None


def _create_child_engine(parent, request: DefinedSubagentRequest, subagent_id: str):
    from .loop_factory import create_loop_engine
    from ..skills.dependency import expand_with_dependencies
    from ..skills.filtered_runner import make_filtered_skill_runner
    from ..skills.loader import _registry as skill_registry
    from ..tools.access_policy import AccessPolicy
    from ..tools.file_scope_policy import FileScopePolicy
    from ..tools.list_files import ListFilesTool
    from ..tools.read_file import ReadFileTool
    from ..tools.run_command import RunCommandTool
    from ..tools.run_python_script import RunPythonScriptTool
    from ..tools.search_text import SearchTextTool
    from ..tools.skill_tool import SkillTool
    from ..tools.write_file import WriteFileTool

    definition = request.definition
    session_id = f"subagent_{subagent_id}"
    resolved = resolve_subagent_runtime_config(parent, definition)
    child_compressor = build_child_runtime_compressor(
        parent,
        resolved,
        parent_session_id=parent.session_id,
        child_session_id=session_id,
    )
    child_cfg = EngineConfig(
        max_steps=parent.max_steps,
        slow_think_interval=0,
        loop_mode=LoopMode.REACT,
        token_budget=resolved.token_budget,
        subagent_token_budget=resolved.token_budget,
        subagent=dict(getattr(parent, "subagent_runtime_defaults", None) or {}),
        loop_detection_threshold=parent.loop_threshold,
        runtime_context_compression_enabled=resolved.runtime_context_compression_enabled,
        context_trim_token_threshold=resolved.context_trim_token_threshold,
        max_subagent_depth=parent.max_subagent_depth,
        max_parallel_subagents=getattr(parent, "max_parallel_subagents", 3),
        offload_threshold=resolved.offload_threshold,
        offload_summary_strategy=resolved.offload_summary_strategy,
        offload_summary_chars=resolved.offload_summary_chars,
        subagent_workspace_dir=parent.subagent_workspace_dir,
    )

    # 可下放的元 Subagent：来自根引擎快照；到达深度上限则不再下放
    child_depth = parent.subagent_depth + 1
    delegation_defs = dict(getattr(parent, "_delegation_definitions", {}) or {})
    children: dict[str, dict] = (
        dict(delegation_defs) if child_depth < parent.max_subagent_depth else {}
    )

    system_prompt = (definition.get("system_prompt") or "").strip()
    system_prompt += defined_subagent_preamble(
        str(ROOT_DIR), can_delegate=bool(children),
    )
    if resolved.compression_active:
        system_prompt += OFFLOAD_AWARE_PROMPT

    child_provider = definition.get("_provider") or parent.provider
    child = create_loop_engine(
        session_id=session_id,
        system_prompt=system_prompt,
        provider=child_provider,
        temperature=parent.temperature,
        max_single_turn_output_tokens=resolved.max_single_turn_output_tokens,
        config=child_cfg,
        runtime_compressor=child_compressor,
        subagent_depth=parent.subagent_depth + 1,
    )
    child._interrupt = parent._interrupt
    child._delegation_definitions = delegation_defs
    child._delegation_chain = tuple(request.chain)

    skill_names = list(definition.get("skills") or [])
    all_skill_names = expand_with_dependencies(skill_names) if skill_names else []
    # 工具只认定义里的 tools（Markdown frontmatter / 数据库），不补默认写工具
    tool_names = set(definition.get("tools") or [])
    # 委派工具一律由「主 Agent 挂载集 ∩ meta」注册，不接受定义 tools 里的同名项
    tool_names -= {"Subagent", "Skill"} | set(children)
    tool_names.discard(str(definition.get("name") or ""))

    artifact_dir = (
        os.path.dirname(request.artifact_path) if request.artifact_path else None
    )
    scope = FileScopePolicy.for_main_agent(
        skill_names=all_skill_names,
        output_path=request.artifact_path,
        workspace_root=artifact_dir,
    )
    include_write = bool(tool_names & {"write_file", "run_command", "run_python_script"})
    child._system_prompt += scope.main_agent_prompt_section(include_write=include_write)
    if include_write:
        child._system_prompt += _artifact_instruction(request.artifact_path)
    for tool in (
        ListFilesTool(scope),
        ReadFileTool(scope),
        SearchTextTool(scope),
        WriteFileTool(scope),
    ):
        if tool.name in tool_names:
            child.register_tool(tool.schema, tool.run)
            tool_names.discard(tool.name)

    if "run_python_script" in tool_names:
        py_tool = RunPythonScriptTool(
            allowed_skill_names=all_skill_names,
            scope=scope,
        )
        child.register_tool(py_tool.schema, py_tool.run)
        tool_names.discard("run_python_script")

    if "run_command" in tool_names:
        run_tool = RunCommandTool()
        policy = AccessPolicy.for_agent(str(ROOT_DIR), all_skill_names)
        run_tool.access_policy = policy
        child._system_prompt += policy.prompt_section()
        child.register_tool(run_tool.schema, run_tool.run)
        tool_names.discard("run_command")

    from ..tools.http_retrieve import mount_retrieve_tools
    for inst in mount_retrieve_tools(child, tool_names):
        tool_names.discard(inst["tool_name"])

    if skill_names:
        skill_tool = SkillTool()
        filtered_run = make_filtered_skill_runner(set(all_skill_names), skill_tool.run)
        child.register_tool(skill_tool.schema, filtered_run)
        child._allowed_skill_names = set(all_skill_names)
        for name in skill_names:
            skill = skill_registry.get(name)
            if skill:
                child.register_skill(skill)
                if skill.body:
                    child._system_prompt += skill_quick_reference(name, skill.body)

    # 注册可下放的元 Subagent 为委派工具（TaskTool 语义，handler 由 ToolExecutor 拦截）
    if children:
        def _delegation_placeholder(**_kwargs):
            raise NotImplementedError("用户定义 Subagent 由 ToolExecutor 拦截执行")

        for child_name, sa in children.items():
            if child_name in child.tool_handlers:
                continue
            child.register_tool(build_subagent_tool_schema(sa), _delegation_placeholder)
        child._mounted_subagents_by_name = dict(children)
        child._mounted_subagent_names = set(children)
        child._prompt_builder = None

    # 忽略剩余未知工具名
    if tool_names - {"Skill"}:
        _log.warning(
            "[Subagent] 未注册的工具被忽略: %s",
            sorted(tool_names - {"Skill"}),
        )

    return child


async def prepare_defined_subagent(
    engine, tool_name: str, tc_input: dict,
) -> tuple[DefinedSubagentRequest, str] | str:
    """准备用户定义 Subagent 请求；失败返回错误字符串。"""
    definitions = getattr(engine, "_mounted_subagents_by_name", {}) or {}
    definition = definitions.get(tool_name)
    if not definition:
        return f"错误：未挂载名为 '{tool_name}' 的 Subagent"

    if engine.subagent_depth >= engine.max_subagent_depth:
        return (
            f"错误：已达到最大委派深度 {engine.max_subagent_depth}，无法创建子Agent"
        )

    parent_used = engine.total_input_tokens + engine.total_output_tokens
    if parent_used >= engine.token_budget:
        return (
            f"错误：父 Agent token 预算已耗尽 ({parent_used}/{engine.token_budget})，"
            f"无法委派执行子任务"
        )

    resolved = resolve_subagent_runtime_config(engine, definition)
    if resolved.token_budget <= 0:
        return "错误：子Agent Token 预算未配置或为 0，无法委派执行子任务"

    task = (tc_input.get("task") or "").strip()
    if not task:
        return "错误：Subagent 的 task 不能为空。"

    # 防环：链上祖先任务不得重复；本引擎已派任务不得重复
    task_fp = _task_fingerprint(task)
    chain: tuple[dict, ...] = tuple(getattr(engine, "_delegation_chain", ()) or ())
    hit = next((x for x in chain if x.get("task_fp") == task_fp), None)
    if hit:
        return (
            f"错误：任务与祖先 {hit.get('name')}/{hit.get('delegate_id')} 完全相同，"
            f"拒绝递归。请改写成不同输入、不同分块或不同交付范围。"
        )
    delegated_fps = getattr(engine, "_delegated_task_fps", None)
    if delegated_fps is None:
        delegated_fps = set()
        engine._delegated_task_fps = delegated_fps
    if task_fp in delegated_fps:
        return "错误：本次执行已派出过完全相同的任务，跳过。请合并或改写该任务。"

    notes: list[str] = []
    artifact_path: str | None = None
    if definition.get("dynamic"):
        definition, notes = _resolve_dynamic_definition(engine, definition, tc_input)
        if not definition.get("tools"):
            return (
                "错误：动态委派未获得任何可用工具。"
                "请从父 Agent 已注册的只读工具中选择 tools。"
            )
        resolved = resolve_subagent_runtime_config(engine, definition)

    subagent_id = f"subagent_{uuid.uuid4().hex[:8]}"
    if definition.get("dynamic"):
        artifact_path, artifact_note = _resolve_artifact_path(engine, tc_input, subagent_id)
        if artifact_note:
            notes.append(artifact_note)

    # 所有校验通过后再登记，避免失败调用污染兄弟去重集合
    delegated_fps.add(task_fp)

    request = DefinedSubagentRequest(
        definition=definition,
        task=task,
        expected_output=tc_input.get("expected_output"),
        artifact_path=artifact_path,
        notes=notes,
        chain=chain + (
            {"name": tool_name, "task_fp": task_fp, "delegate_id": subagent_id},
        ),
        task_fp=task_fp,
    )
    _log.info(
        "[Subagent] 准备完成: id=%s name=%s dynamic=%s skills=%s tools=%s "
        "child_budget=%d compress=%s trim=%d parent_used=%d/%d depth=%d task=%s",
        subagent_id, tool_name, bool(definition.get("dynamic")),
        definition.get("skills") or [],
        definition.get("tools") or [],
        resolved.token_budget,
        resolved.runtime_context_compression_enabled,
        resolved.context_trim_token_threshold,
        parent_used, engine.token_budget,
        engine.subagent_depth + 1, task[:100],
    )
    return request, subagent_id


async def run_defined_subagent(
    parent, request: DefinedSubagentRequest, subagent_id: str,
) -> AsyncGenerator[dict, None]:
    from ..tools.http_retrieve import refresh_instance_cache
    await refresh_instance_cache()
    child = _create_child_engine(parent, request, subagent_id)
    user_prompt = _build_user_prompt(request)
    child_messages = [{
        "role": "user",
        "content": [
            {"type": "text", "text": user_prompt, "cache_control": {"type": "ephemeral"}}
        ],
    }]
    depth = parent.subagent_depth + 1
    label = (request.definition.get("name") or subagent_id or "").strip() or "子Agent"
    skill_labels = [
        str(n) for n in (request.definition.get("skills") or []) if str(n).strip()
    ]
    if skill_labels:
        label = f"{label}({'、'.join(skill_labels[:2])})"
    if len(label) > 80:
        label = label[:79] + "…"
    prefix = "sub_" * depth
    result_text = ""
    started_at = time.monotonic()
    status = "ok"
    error_message = ""

    def _end_event() -> dict:
        return {
            "type": f"{prefix}agent_end",
            "delegate_id": subagent_id,
            "depth": depth,
            "agent_type": _SUBAGENT_TYPE,
            "label": label,
            "status": status,
            "duration_ms": int((time.monotonic() - started_at) * 1000),
            "error": error_message,
            "result_preview": result_text.strip()[:200],
        }

    yield {
        "type": f"{prefix}agent_start",
        "delegate_id": subagent_id,
        "depth": depth,
        "agent_type": _SUBAGENT_TYPE,
        "label": label,
        "task_preview": (request.task or "")[:200],
    }

    try:
        async for event in child.run(child_messages):
            forwarded = _forward_event(event, subagent_id, depth, label=label)
            if forwarded == EventType.DONE:
                break
            if forwarded == EventType.ERROR:
                status = "error"
                error_message = str(event.get("message", ""))
                _sync_tokens_from(parent, child)
                yield _end_event()
                yield {"type": EventType._DELEGATE_ERROR, "message": error_message}
                return
            if forwarded is not None:
                if forwarded["type"] == f"{prefix}text_delta":
                    result_text += event.get("content", "")
                yield forwarded
    except Exception as e:
        status = "error"
        error_message = str(e)
        _sync_tokens_from(parent, child)
        _log.error("[Subagent:%s] 异常终止: %s", subagent_id, e, exc_info=True)
        yield _end_event()
        yield {"type": EventType._DELEGATE_ERROR, "message": error_message}
        return

    _sync_tokens_from(parent, child)
    result = result_text.strip() or "(子Agent完成，无文本输出)"
    artifact_rel = _published_artifact(request)
    if artifact_rel and "artifact:" not in result:
        result = f"{result}\n\nartifact: {artifact_rel}"
    yield _end_event()
    yield {
        "type": EventType._DELEGATE_DONE,
        "result": result,
    }
