"""运行期共享可变状态。

只承载「会被编排层（runner / subagent_runtime / 群聊）读写的状态」，
不放 messages、不放 config —— 那些由引擎自身或其他组件负责。

外部模块不直接读写本对象，一律经 ``BaseLoopEngine`` 的公开配置面方法。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field


@dataclass
class RunState:
    """单次运行的共享可变状态。仅 BaseLoopEngine 持有。"""

    # 允许访问的技能名（含依赖展开结果）
    allowed_skills: set[str] = field(default_factory=set)
    # 已挂载的用户定义 Subagent：name → 定义快照
    mounted_subagents: dict[str, dict] = field(default_factory=dict)
    # 可下放的元 Subagent 定义快照（根引擎写入，子引擎继承）
    delegation_definitions: dict[str, dict] = field(default_factory=dict)
    # 委派链：[{name, task_fp, delegate_id}]，用于祖先任务去重
    delegation_chain: tuple[dict, ...] = ()
    # 本引擎已派出的任务指纹（兄弟去重），不向下继承
    delegated_task_fps: set[str] = field(default_factory=set)
    # 中断信号；子引擎与父引擎共享同一 Event
    interrupt: asyncio.Event = field(default_factory=asyncio.Event)
