"""Structured group plans shared by the coordinator, scheduler, and UI."""

from __future__ import annotations

import re
import json
from dataclasses import dataclass, field
from typing import Any

from .capabilities import (
    ExecutionRequirements,
    capability_error_text,
    normalize_artifact_id,
    validate_execution_requirements,
)

MAX_GROUP_PLAN_STEPS = 12
_STEP_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


@dataclass(frozen=True)
class GroupPlanStep:
    id: str
    title: str
    assignee_agent_id: str
    instruction: str
    depends_on: tuple[str, ...]
    expected_output: str
    acceptance: str
    requirements: ExecutionRequirements = field(default_factory=ExecutionRequirements)
    produces: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "assignee_agent_id": self.assignee_agent_id,
            "instruction": self.instruction,
            "depends_on": list(self.depends_on),
            "expected_output": self.expected_output,
            "acceptance": self.acceptance,
            "requirements": self.requirements.to_dict(),
            "produces": list(self.produces),
        }


@dataclass(frozen=True)
class GroupPlan:
    overview: str
    steps: tuple[GroupPlanStep, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "overview": self.overview,
            "steps": [step.to_dict() for step in self.steps],
        }

    def to_markdown(self) -> str:
        lines = [f"# {self.overview}", "", "## 步骤"]
        for index, step in enumerate(self.steps, 1):
            deps = "、".join(step.depends_on) if step.depends_on else "无"
            lines.extend([
                f"### {index}. {step.title}",
                f"- 步骤 ID：`{step.id}`",
                f"- 负责人：`{step.assignee_agent_id}`",
                f"- 依赖：{deps}",
                f"- 任务：{step.instruction}",
                f"- 期望输出：{step.expected_output}",
                f"- 验收标准：{step.acceptance}",
                f"- 能力要求：{', '.join(step.requirements.capabilities) or '无'}",
                f"- 输入产物：{', '.join(step.requirements.input_artifacts) or '无'}",
                f"- 输出产物：{', '.join(step.produces) or '无'}",
                "",
            ])
        return "\n".join(lines).rstrip() + "\n"


def _clean_text(value: Any, field: str, *, required: bool = True) -> str:
    text = str(value or "").strip()
    if required and not text:
        raise ValueError(f"{field} 不能为空")
    return text


def _bounded_text(
    value: Any,
    field: str,
    max_chars: int,
    *,
    required: bool = True,
) -> str:
    text = _clean_text(value, field, required=required)
    if len(text) > max_chars:
        raise ValueError(f"{field} 最多 {max_chars} 个字符")
    return text


def _resolve_member(raw: Any, members: list[dict]) -> str:
    key = str(raw or "").strip()
    if not key:
        raise ValueError("步骤负责人不能为空")
    by_id = {
        str(member.get("id") or ""): str(member.get("id") or "")
        for member in members
        if member.get("id")
    }
    if key in by_id:
        return by_id[key]
    matches = [
        str(member.get("id"))
        for member in members
        if str(member.get("id") or "")
        and str(member.get("name") or "").strip() == key
    ]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise ValueError(f"成员名称不唯一，请使用成员 ID：{key}")
    raise ValueError(f"步骤负责人不是本群成员：{key}")


def _validate_dag(steps: tuple[GroupPlanStep, ...]) -> None:
    ids = {step.id for step in steps}
    indegree = {step.id: 0 for step in steps}
    outgoing = {step.id: [] for step in steps}
    for step in steps:
        for dependency in step.depends_on:
            if dependency not in ids:
                raise ValueError(f"步骤 {step.id} 引用了不存在的依赖：{dependency}")
            if dependency == step.id:
                raise ValueError(f"步骤 {step.id} 不能依赖自身")
            indegree[step.id] += 1
            outgoing[dependency].append(step.id)
    ready = [step_id for step_id, count in indegree.items() if count == 0]
    visited = 0
    while ready:
        current = ready.pop()
        visited += 1
        for child in outgoing[current]:
            indegree[child] -= 1
            if indegree[child] == 0:
                ready.append(child)
    if visited != len(steps):
        raise ValueError("群计划存在循环依赖")


def _ancestor_artifacts(
    step: GroupPlanStep,
    by_id: dict[str, GroupPlanStep],
    seen: set[str] | None = None,
) -> set[str]:
    seen = set(seen or ())
    result: set[str] = set()
    for dependency in step.depends_on:
        if dependency in seen:
            continue
        seen.add(dependency)
        upstream = by_id.get(dependency)
        if upstream is None:
            continue
        result.update(upstream.produces)
        result.update(_ancestor_artifacts(upstream, by_id, seen))
    return result


def _validate_plan_requirements(plan: GroupPlan, members: list[dict]) -> None:
    by_member = {
        str(member.get("id") or ""): member
        for member in members
        if member.get("id")
    }
    by_id = {step.id: step for step in plan.steps}
    for step in plan.steps:
        member = by_member.get(step.assignee_agent_id)
        if member is None:
            raise ValueError(f"步骤 {step.id} 的负责人不存在")
        available = _ancestor_artifacts(step, by_id)
        errors = validate_execution_requirements(
            member,
            step.requirements,
            available_artifacts=available,
        )
        if errors:
            raise ValueError(
                f"步骤 {step.id} 能力预检失败：{capability_error_text(errors)}"
            )


def normalize_group_plan(raw: Any, members: list[dict]) -> GroupPlan:
    """Validate a model proposal and normalize owners and dependencies."""
    if not isinstance(raw, dict):
        raise ValueError("计划必须是对象")
    overview = _bounded_text(raw.get("overview"), "计划概述", 2000)
    raw_steps = raw.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise ValueError("计划至少需要一个步骤")
    if len(raw_steps) > MAX_GROUP_PLAN_STEPS:
        raise ValueError(f"计划最多允许 {MAX_GROUP_PLAN_STEPS} 个步骤")

    steps: list[GroupPlanStep] = []
    seen_ids: set[str] = set()
    for index, item in enumerate(raw_steps, 1):
        if not isinstance(item, dict):
            raise ValueError(f"第 {index} 个步骤必须是对象")
        step_id = _clean_text(item.get("id"), f"第 {index} 个步骤 ID")
        if not _STEP_ID_RE.fullmatch(step_id):
            raise ValueError(
                f"步骤 ID 只能包含字母、数字、下划线或连字符：{step_id}"
            )
        if step_id in seen_ids:
            raise ValueError(f"步骤 ID 重复：{step_id}")
        seen_ids.add(step_id)

        title = _bounded_text(
            item.get("title") or item.get("name"),
            f"步骤 {step_id} 的标题",
            200,
        )
        assignee = _resolve_member(
            item.get("assignee_agent_id") or item.get("assignee"),
            members,
        )
        instruction = _bounded_text(
            item.get("instruction") or item.get("task"),
            f"步骤 {step_id} 的任务",
            16000,
        )
        raw_dependencies = item.get("depends_on") or []
        if isinstance(raw_dependencies, str):
            raw_dependencies = [raw_dependencies]
        if not isinstance(raw_dependencies, list):
            raise ValueError(f"步骤 {step_id} 的 depends_on 必须是数组")
        dependencies: list[str] = []
        for dependency in raw_dependencies:
            normalized = str(dependency or "").strip()
            if not normalized:
                continue
            if normalized not in dependencies:
                dependencies.append(normalized)
        expected_output = _bounded_text(
            item.get("expected_output"),
            f"步骤 {step_id} 的期望输出",
            8000,
        )
        acceptance = _bounded_text(
            item.get("acceptance"),
            f"步骤 {step_id} 的验收标准",
            4000,
        )
        try:
            requirements = ExecutionRequirements.from_mapping(
                item.get("requirements")
            )
        except ValueError as exc:
            raise ValueError(f"步骤 {step_id} 的 requirements 无效：{exc}") from exc
        raw_produces = item.get("produces") or []
        if isinstance(raw_produces, str):
            raw_produces = [raw_produces]
        if not isinstance(raw_produces, list):
            raise ValueError(f"步骤 {step_id} 的 produces 必须是数组")
        produces: list[str] = []
        for artifact in raw_produces:
            normalized = normalize_artifact_id(artifact)
            if normalized and normalized not in produces:
                produces.append(normalized)
        steps.append(GroupPlanStep(
            id=step_id,
            title=title,
            assignee_agent_id=assignee,
            instruction=instruction,
            depends_on=tuple(dependencies),
            expected_output=expected_output,
            acceptance=acceptance,
            requirements=requirements,
            produces=tuple(produces),
        ))

    result = GroupPlan(overview=overview, steps=tuple(steps))
    _validate_dag(result.steps)
    _validate_plan_requirements(result, members)
    return result


def _json_objects(text: str):
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char != "{":
            continue
        try:
            value, _ = decoder.raw_decode(text[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            yield value


def parse_group_plan_text(text: str, members: list[dict]) -> GroupPlan:
    """Parse strict JSON or a JSON object embedded in a Markdown response."""
    raw = str(text or "").strip()
    if not raw:
        raise ValueError("模型返回为空")
    candidates: list[str | dict] = [raw]
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", raw, re.DOTALL | re.IGNORECASE)
    if fenced:
        candidates.insert(0, fenced.group(1))
    candidates.extend(_json_objects(raw))
    last_error: Exception | None = None
    seen: set[str] = set()
    for candidate in candidates:
        if isinstance(candidate, dict):
            candidate_key = json.dumps(
                candidate,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        else:
            candidate_key = str(candidate)
        if candidate_key in seen:
            continue
        seen.add(candidate_key)
        if isinstance(candidate, dict):
            value = candidate
        else:
            try:
                value = json.loads(candidate)
            except json.JSONDecodeError as exc:
                last_error = exc
                continue
        try:
            return normalize_group_plan(value, members)
        except ValueError as exc:
            last_error = exc
    raise ValueError(f"未找到有效的计划 JSON：{last_error or '格式无效'}")


def compact_research_text(text: str, max_chars: int) -> str:
    """Keep structured research within a deterministic prompt budget."""
    value = str(text or "").strip()
    if len(value) <= max_chars:
        return value
    if max_chars <= 20:
        return value[:max_chars]
    head = max_chars * 3 // 4
    tail = max_chars - head - 18
    return (
        value[:head]
        + "\n…（调研简报已按预算截断）…\n"
        + value[-tail:]
    )


def plan_step_states(
    steps: list[dict],
    task_by_step: dict[str, dict],
) -> dict[str, str]:
    """Return persisted task states, deriving blocked states from failed dependencies."""
    states = {
        str(step.get("id")): str(task_by_step.get(str(step.get("id")), {}).get("status") or "waiting")
        for step in steps
    }
    changed = True
    while changed:
        changed = False
        for step in steps:
            step_id = str(step.get("id") or "")
            if states.get(step_id) != "waiting":
                continue
            dependencies = [str(value) for value in step.get("depends_on") or []]
            if any(states.get(dep) in {"error", "blocked", "cancelled", "interrupted"} for dep in dependencies):
                states[step_id] = "blocked"
                changed = True
    return states


def ready_step_ids(steps: list[dict], states: dict[str, str]) -> list[str]:
    ready: list[str] = []
    for step in steps:
        step_id = str(step.get("id") or "")
        if states.get(step_id) != "waiting":
            continue
        dependencies = [str(value) for value in step.get("depends_on") or []]
        if all(states.get(dep) == "done" for dep in dependencies):
            ready.append(step_id)
    return ready
