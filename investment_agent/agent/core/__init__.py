"""引擎核心包——公共门面。

具体实现按职责分布在子包中：

- ``loop/``      执行循环（基类 + ReAct / 双循环 + 慢思考 + 安全检查）
- ``execution/`` 工具执行与 token 计量
- ``assembly/``  引擎装配（工厂）与运行中引擎注册表
- ``subagent/``  用户定义 Subagent 的配置解析与运行时

外部调用方应优先从本模块或 ``agent.core.<子包>`` 导入，不要依赖更深的模块路径。
"""

from .assembly.engine_factory import AgentFactory, EngineRecipe
from .assembly.engine_registry import engine_registry
from .assembly.loop_factory import create_loop_engine
from .execution.token_meter import TokenMeter
from .execution.tool_executor import LoopDetector, ToolExecutor
from .loop.base_loop import BaseLoopEngine
from .loop.dual_loop import DualLoopEngine
from .loop.react_loop import ReactLoopEngine
from .subagent.config import (
    build_child_runtime_compressor,
    extract_runtime_config_from_frontmatter,
    merge_engine_subagent_block,
    normalize_subagent_runtime_dict,
    resolve_subagent_runtime_config,
)

__all__ = [
    "AgentFactory",
    "BaseLoopEngine",
    "DualLoopEngine",
    "EngineRecipe",
    "LoopDetector",
    "ReactLoopEngine",
    "TokenMeter",
    "ToolExecutor",
    "build_child_runtime_compressor",
    "create_loop_engine",
    "engine_registry",
    "extract_runtime_config_from_frontmatter",
    "merge_engine_subagent_block",
    "normalize_subagent_runtime_dict",
    "resolve_subagent_runtime_config",
]
