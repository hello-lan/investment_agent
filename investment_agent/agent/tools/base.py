from abc import ABC, abstractmethod


class BaseTool(ABC):
    """工具基类：所有工具必须实现 name、description、schema、run 四个成员"""
    name: str
    description: str
    risk_level: int = 0  # 风险等级 L0-L4，L0 只读，L2 可执行命令
    trim_max_chars: int | None = None  # 运行时裁剪的推荐截断长度（None=使用全局默认）
    # 可选的能力标签，供群聊路由和计划编排发现，不要求工具名称具有业务含义。
    capability_tags: tuple[str, ...] = ()

    @property
    @abstractmethod
    def schema(self) -> dict:
        """返回 Anthropic tool schema 格式，供 LLM 理解工具用途"""
        ...

    @abstractmethod
    async def run(self, **kwargs) -> str:
        """执行工具逻辑，返回字符串结果"""
        ...
