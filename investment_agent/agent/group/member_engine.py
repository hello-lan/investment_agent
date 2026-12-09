"""群成员引擎构建。

成员是完整 ReAct Agent：复用主 Agent 的 `AgentRunConfig`，
因此自带模型、系统提示、工具、技能、上下文压缩与嵌套 Subagent 能力。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from ..config import AgentRunConfig
from ..runner import AgentRunner

if TYPE_CHECKING:
    from ..core.loop.base_loop import BaseLoopEngine
    from ..protocols import Storage

_log = logging.getLogger(__name__)


def build_member_engine(
    config: AgentRunConfig,
    session_id: str,
    storage: "Storage | None" = None,
    *,
    collaboration_mode: str = "agent",
) -> "BaseLoopEngine":
    """根据成员 Agent 的运行配置构建一个未注册的执行引擎。

    session_id 使用 `父会话--member-<agent_id>-<round>-<delegate_id>` 形式，
    使每个成员的卸载目录、嵌套 Subagent 目录相互隔离。
    注意：不要用 `:` 等 Windows 非法字符，成员会话 ID 会被拼进磁盘目录名。
    """
    factory = AgentRunner(storage=storage)
    engine = factory.create_engine_for_config(
        config, session_id, collaboration_mode=collaboration_mode
    )
    _log.debug(
        "已构建群成员引擎 agent=%s session=%s model=%s",
        getattr(config, "agent_id", ""),
        session_id,
        getattr(getattr(engine, "provider", None), "model", ""),
    )
    return engine
