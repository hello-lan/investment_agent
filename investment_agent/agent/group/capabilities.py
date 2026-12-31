"""Generic member capability profiles and execution requirements."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import Any, Iterable

from ...config import ROOT_DIR


def _strings(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        values = [value]
    elif isinstance(value, Iterable):
        values = list(value)
    else:
        values = []
    result: list[str] = []
    for item in values:
        text = str(item or "").strip()
        if text and text not in result:
            result.append(text)
    return tuple(result)


@dataclass(frozen=True)
class CapabilityEntry:
    id: str
    kind: str
    name: str
    description: str = ""
    verified: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "name": self.name,
            "description": self.description,
            "verified": self.verified,
        }


@dataclass(frozen=True)
class ExecutionRequirements:
    capabilities: tuple[str, ...] = ()
    input_artifacts: tuple[str, ...] = ()
    min_token_budget: int = 0
    large_context: bool = False

    @classmethod
    def from_mapping(cls, raw: Any) -> "ExecutionRequirements":
        if raw in (None, ""):
            return cls()
        if not isinstance(raw, dict):
            raise ValueError("requirements 必须是对象")
        try:
            min_budget = int(raw.get("min_token_budget") or 0)
        except (TypeError, ValueError) as exc:
            raise ValueError("requirements.min_token_budget 必须是整数") from exc
        if min_budget < 0:
            raise ValueError("requirements.min_token_budget 不能为负数")
        return cls(
            capabilities=_strings(raw.get("capabilities")),
            input_artifacts=_strings(raw.get("input_artifacts")),
            min_token_budget=min_budget,
            large_context=bool(raw.get("large_context")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "capabilities": list(self.capabilities),
            "input_artifacts": list(self.input_artifacts),
            "min_token_budget": self.min_token_budget,
            "large_context": self.large_context,
        }


@dataclass(frozen=True)
class MemberCapabilityProfile:
    member_id: str
    name: str
    description: str
    capabilities: tuple[CapabilityEntry, ...] = ()
    token_budget: int = 0
    max_steps: int = 0
    max_single_turn_output_tokens: int = 0
    runtime_context_compression_enabled: bool = False
    context_trim_token_threshold: int = 0
    max_subagent_depth: int = 0
    max_parallel_subagents: int = 0

    @property
    def capability_ids(self) -> frozenset[str]:
        return frozenset(item.id for item in self.capabilities)

    def compact_line(self) -> str:
        capabilities = ", ".join(item.id for item in self.capabilities) or "无"
        compression = "on" if self.runtime_context_compression_enabled else "off"
        return (
            f"- {self.name}（id: {self.member_id}）：{self.description or '无描述'}\n"
            f"  capabilities: {capabilities}\n"
            f"  limits: budget={self.token_budget}, max_steps={self.max_steps}, "
            f"max_single_output={self.max_single_turn_output_tokens}, "
            f"compression={compression}, trim_threshold={self.context_trim_token_threshold}, "
            f"subagent_depth={self.max_subagent_depth}, "
            f"parallel_subagents={self.max_parallel_subagents}"
        )

    def detailed(self) -> dict[str, Any]:
        return {
            "id": self.member_id,
            "name": self.name,
            "description": self.description,
            "capabilities": [item.to_dict() for item in self.capabilities],
            "limits": {
                "token_budget": self.token_budget,
                "max_steps": self.max_steps,
                "max_single_turn_output_tokens": self.max_single_turn_output_tokens,
                "runtime_context_compression_enabled": (
                    self.runtime_context_compression_enabled
                ),
                "context_trim_token_threshold": self.context_trim_token_threshold,
                "max_subagent_depth": self.max_subagent_depth,
                "max_parallel_subagents": self.max_parallel_subagents,
            },
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "MemberCapabilityProfile":
        entries = tuple(
            CapabilityEntry(
                id=str(item.get("id") or ""),
                kind=str(item.get("kind") or "unknown"),
                name=str(item.get("name") or ""),
                description=str(item.get("description") or ""),
                verified=bool(item.get("verified", True)),
            )
            for item in raw.get("capabilities") or []
            if isinstance(item, dict) and item.get("id")
        )
        limits = raw.get("limits") or {}
        return cls(
            member_id=str(raw.get("id") or ""),
            name=str(raw.get("name") or ""),
            description=str(raw.get("description") or ""),
            capabilities=entries,
            token_budget=int(limits.get("token_budget") or 0),
            max_steps=int(limits.get("max_steps") or 0),
            max_single_turn_output_tokens=int(
                limits.get("max_single_turn_output_tokens") or 0
            ),
            runtime_context_compression_enabled=bool(
                limits.get("runtime_context_compression_enabled")
            ),
            context_trim_token_threshold=int(
                limits.get("context_trim_token_threshold") or 0
            ),
            max_subagent_depth=int(limits.get("max_subagent_depth") or 0),
            max_parallel_subagents=int(
                limits.get("max_parallel_subagents") or 0
            ),
        )


def _entry_capabilities(
    kind: str,
    name: str,
    description: str,
    raw: Any,
) -> list[CapabilityEntry]:
    entries = [
        CapabilityEntry(
            id=f"{kind}:{name}",
            kind=kind,
            name=name,
            description=description,
        )
    ]
    for capability in _strings(raw):
        entries.append(CapabilityEntry(
            id=capability,
            kind=kind,
            name=name,
            description=description,
            verified=True,
        ))
    return entries


def build_member_capability_profile(
    member: dict[str, Any],
    *,
    tool_descriptions: dict[str, str] | None = None,
    tool_capabilities: dict[str, Any] | None = None,
    skill_descriptions: dict[str, str] | None = None,
    skill_capabilities: dict[str, Any] | None = None,
) -> MemberCapabilityProfile:
    """Derive a sanitized profile from a member's runtime configuration."""
    config = member.get("config")
    member_id = str(member.get("id") or getattr(config, "agent_id", "") or "")
    name = str(
        member.get("name") or getattr(config, "agent_name", "") or member_id
    )
    description = " ".join(str(member.get("description") or "").split())
    tool_descriptions = tool_descriptions or {}
    tool_capabilities = tool_capabilities or {}
    skill_descriptions = skill_descriptions or {}
    skill_capabilities = skill_capabilities or {}
    entries: list[CapabilityEntry] = []

    for tool_name in _strings(getattr(config, "tools", ())):
        entries.extend(_entry_capabilities(
            "tool",
            tool_name,
            tool_descriptions.get(tool_name, "已配置工具"),
            tool_capabilities.get(tool_name),
        ))
    for definition in getattr(config, "mounted_subagents", ()) or ():
        if not isinstance(definition, dict):
            continue
        subagent_name = str(definition.get("name") or "").strip()
        if not subagent_name:
            continue
        entries.extend(_entry_capabilities(
            "subagent",
            subagent_name,
            str(definition.get("description") or "").strip(),
            definition.get("capabilities") or definition.get("capability_tags"),
        ))
    for skill_name in _strings(getattr(config, "skills", ())):
        entries.extend(_entry_capabilities(
            "skill",
            skill_name,
            skill_descriptions.get(skill_name, "已启用 Skill"),
            skill_capabilities.get(skill_name),
        ))

    return MemberCapabilityProfile(
        member_id=member_id,
        name=name,
        description=description,
        capabilities=tuple(entries),
        token_budget=int(getattr(config, "token_budget", 0) or 0),
        max_steps=int(getattr(config, "max_steps", 0) or 0),
        max_single_turn_output_tokens=int(
            getattr(config, "max_single_turn_output_tokens", 0) or 0
        ),
        runtime_context_compression_enabled=bool(
            getattr(config, "runtime_context_compression_enabled", False)
        ),
        context_trim_token_threshold=int(
            getattr(config, "context_trim_token_threshold", 0) or 0
        ),
        max_subagent_depth=int(getattr(config, "max_subagent_depth", 0) or 0),
        max_parallel_subagents=int(
            getattr(config, "max_parallel_subagents", 0) or 0
        ),
    )


def member_profile(member: dict[str, Any]) -> MemberCapabilityProfile:
    profile = member.get("capability_profile")
    if isinstance(profile, MemberCapabilityProfile):
        return profile
    if isinstance(profile, dict):
        return MemberCapabilityProfile.from_dict(profile)
    return build_member_capability_profile(member)


def capability_summary(members: list[dict[str, Any]]) -> str:
    lines = ["## 成员能力快照"]
    if not members:
        lines.append("（暂无成员）")
    else:
        lines.extend(member_profile(member).compact_line() for member in members)
    lines.extend([
        "",
        "能力标识由运行时配置生成；不确定时调用 inspect_member_capabilities。",
        "不要假设未列出的工具、Skill、子 Agent、预算或输入材料可用。",
    ])
    return "\n".join(lines)


def inspect_capability_payload(
    members: list[dict[str, Any]], member_key: str,
) -> dict[str, Any]:
    key = str(member_key or "").strip()
    for member in members:
        if key in {str(member.get("id") or ""), str(member.get("name") or "")}:
            return {
                "found": True,
                "member": member_profile(member).detailed(),
            }
    return {
        "found": False,
        "error": f"member not found: {key}",
        "available_members": [
            {"id": member.get("id"), "name": member.get("name")}
            for member in members
        ],
    }


def _resolve_artifact_path(value: str) -> Path | None:
    raw = value.strip()
    if not raw or raw.startswith("artifact:"):
        return None
    path = Path(raw)
    if not path.is_absolute():
        path = ROOT_DIR / path
    try:
        resolved = path.resolve()
        resolved.relative_to(Path(ROOT_DIR).resolve())
    except (OSError, ValueError):
        return None
    return resolved


def validate_execution_requirements(
    member: dict[str, Any],
    requirements: ExecutionRequirements | dict[str, Any],
    *,
    available_artifacts: set[str] | frozenset[str] | None = None,
    require_existing_available_paths: bool = False,
) -> list[dict[str, str]]:
    req = (
        requirements
        if isinstance(requirements, ExecutionRequirements)
        else ExecutionRequirements.from_mapping(requirements)
    )
    profile = member_profile(member)
    errors: list[dict[str, str]] = []
    missing = sorted(set(req.capabilities) - set(profile.capability_ids))
    if missing:
        errors.append({
            "code": "capability_mismatch",
            "message": "member lacks capabilities: " + ", ".join(missing),
        })

    available = set(available_artifacts or ())
    for artifact in req.input_artifacts:
        path = _resolve_artifact_path(artifact)
        if artifact in available and not (
            require_existing_available_paths and path is not None
        ):
            continue
        if artifact.startswith("artifact:"):
            errors.append({
                "code": "missing_required_artifact",
                "message": f"required artifact is unavailable: {artifact}",
            })
        elif path is None:
            errors.append({
                "code": "missing_required_artifact",
                "message": f"artifact path is invalid: {artifact}",
            })
        elif not path.exists():
            errors.append({
                "code": "missing_required_artifact",
                "message": f"required path does not exist: {artifact}",
            })

    if req.min_token_budget and req.min_token_budget > profile.token_budget:
        errors.append({
            "code": "budget_policy_mismatch",
            "message": (
                f"member budget {profile.token_budget} is below required "
                f"{req.min_token_budget}"
            ),
        })
    if req.large_context and not profile.runtime_context_compression_enabled:
        errors.append({
            "code": "context_policy_mismatch",
            "message": "large-context work requires runtime context compression",
        })
    return errors


def capability_error_text(errors: list[dict[str, str]]) -> str:
    return "; ".join(
        f"{item.get('code', 'error')}: {item.get('message', '')}".strip()
        for item in errors
    )


def capability_payload_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def normalize_artifact_id(value: Any) -> str:
    text = str(value or "").strip().replace("\\", "/")
    if not text:
        return ""
    if text.startswith("artifact:") or PurePath(text).suffix:
        return text
    return f"artifact:{text}"
