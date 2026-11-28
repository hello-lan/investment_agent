"""会话磁盘路径工具。

`session_id` 是逻辑标识，允许包含 `::member:` 这类分隔符；
但它会被拼进 `data/.offload/<session_id>` 等目录名，而 Windows 不允许 `:`。
所有「逻辑 ID → 目录名」的转换都集中在这里，保证创建与清理使用同一套规则。
"""

from __future__ import annotations

import os
import re

# Windows 非法文件名字符 + 控制字符
_ILLEGAL_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_NAMES = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


def safe_dirname(name: str) -> str:
    """把任意逻辑 ID 转成跨平台可用的单层目录名。"""
    cleaned = _ILLEGAL_CHARS.sub("-", str(name or "").strip())
    cleaned = cleaned.rstrip(" .")
    if not cleaned:
        return "session"
    if cleaned.split(".")[0].lower() in _RESERVED_NAMES:
        cleaned = f"_{cleaned}"
    return cleaned


def session_offload_dir(root_dir: str, *session_ids: str) -> str:
    """上下文卸载目录：data/.offload/<session_id>/[<child_session_id>/]。"""
    parts = [safe_dirname(sid) for sid in session_ids if sid] or ["session"]
    return os.path.join(root_dir, "data", ".offload", *parts)


def subagent_tmp_dir(root_dir: str, session_id: str) -> str:
    """子 Agent 临时目录：data/tmp/subagents/<session_id>/。"""
    return os.path.join(root_dir, "data", "tmp", "subagents", safe_dirname(session_id))
