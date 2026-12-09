"""装配与注册：按配方创建引擎，并维护进程级运行中引擎表。"""

from .engine_factory import AgentFactory, EngineRecipe
from .engine_registry import EngineRegistry, engine_registry
from .loop_factory import create_loop_engine

__all__ = [
    "AgentFactory",
    "EngineRecipe",
    "EngineRegistry",
    "create_loop_engine",
    "engine_registry",
]
