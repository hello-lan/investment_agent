"""群聊（多 Agent）运行时：主持人轮次化派发 + 同轮并行隔离编排。"""

from .group_runner import GroupAgentRunner, GroupEngine
from .capabilities import (
    ExecutionRequirements,
    MemberCapabilityProfile,
    build_member_capability_profile,
    capability_summary,
    inspect_capability_payload,
    validate_execution_requirements,
)
from .host_engine import (
    ASK_BOT_TOOL_NAME,
    ASSIGN_TASK_TOOL_NAME,
    FINISH_TOOL_NAME,
    HANDOFF_TOOL_NAME,
    PROPOSE_GROUP_PLAN_TOOL_NAME,
    HostRouter,
    PlanProposalResult,
    PlanResult,
    build_group_plan_tool_schema,
    build_handoff_tool_schema,
    build_tools_schema,
)
from .member_engine import build_member_engine

__all__ = [
    "ASK_BOT_TOOL_NAME",
    "ASSIGN_TASK_TOOL_NAME",
    "FINISH_TOOL_NAME",
    "HANDOFF_TOOL_NAME",
    "PROPOSE_GROUP_PLAN_TOOL_NAME",
    "GroupAgentRunner",
    "GroupEngine",
    "HostRouter",
    "PlanProposalResult",
    "PlanResult",
    "ExecutionRequirements",
    "MemberCapabilityProfile",
    "build_member_capability_profile",
    "build_group_plan_tool_schema",
    "build_handoff_tool_schema",
    "build_member_engine",
    "build_tools_schema",
    "capability_summary",
    "inspect_capability_payload",
    "validate_execution_requirements",
]
