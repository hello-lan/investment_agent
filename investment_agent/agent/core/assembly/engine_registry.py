"""运行中引擎注册表。

此前 ``AgentRunner`` 用一个类变量 ``_engines`` 保存全局引擎表，``GroupRunner``
既维护自己的字典又直接改这张表（``AgentRunner._engines[...] = ...``），
导致同一份状态有两个写入者，且外部只能靠私有属性访问。

这里把「任务 id → 引擎」的映射收进一个有明确生命周期的对象：

- 谁执行任务，谁 ``register``；
- 中断、取快照、清理都走同一个入口；
- 单 Agent 与群聊共用一张表，不再需要跨类改私有字段。

注意：注册表是进程级单例（``engine_registry``），因为 task_id 是全局唯一的，
它与 HTTP 请求 / Runner 实例无关。
"""

from __future__ import annotations

from typing import Any


class EngineRegistry:
    """任务 id 到运行中引擎的映射。

    存放的对象只需实现 ``interrupt()`` 与 ``session_id``（``BaseLoopEngine``
    与群聊 ``GroupEngine`` 均满足）。
    """

    def __init__(self) -> None:
        self._engines: dict[str, Any] = {}

    # ── 生命周期 ──────────────────────────────────────────────────────

    def register(self, engine: Any) -> str:
        """登记引擎，返回其 task_id。"""
        self._engines[engine.task_id] = engine
        return engine.task_id

    def get(self, task_id: str) -> Any | None:
        """按任务 id 取引擎，不存在返回 None。"""
        return self._engines.get(task_id)

    def pop(self, task_id: str) -> Any | None:
        """移除并返回引擎，用于任务结束后的清理。"""
        return self._engines.pop(task_id, None)

    # ── 操作 ──────────────────────────────────────────────────────────

    def interrupt(self, task_id: str) -> bool:
        """向指定任务发送中断信号；任务不存在返回 False。"""
        engine = self._engines.get(task_id)
        if engine is None:
            return False
        engine.interrupt()
        return True

    # ── 诊断 / 测试辅助 ───────────────────────────────────────────────

    def task_ids(self) -> list[str]:
        """当前所有运行中的任务 id。"""
        return list(self._engines)

    def clear(self) -> None:
        """清空注册表（仅用于测试或进程级重置）。"""
        self._engines.clear()

    def __len__(self) -> int:
        return len(self._engines)

    def __contains__(self, task_id: object) -> bool:
        return task_id in self._engines


#: 进程级单例：所有 Runner 共享，task_id 全局唯一。
engine_registry = EngineRegistry()

__all__ = ["EngineRegistry", "engine_registry"]
