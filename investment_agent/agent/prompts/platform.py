"""平台级提示词加载。

平台提示词与具体 Agent 的系统提示词无关：只要拼装 system prompt，就会追加
`platform/` 目录下的全部 .md。因此即使用户自定义了 Agent 系统提示词、或没有
启用任何技能，这些约定依然生效。

- 目录默认是包内 `prompts/platform/`，可用 settings.json 的
  `platform_prompts.directory` 覆盖（绝对路径，或相对项目根目录）
- 按 (mtime_ns, size) 缓存，改文件无需重启；`PromptBuilder.build()` 每次
  LLM 调用都会执行，所以不能每次读盘，也不能用 lru_cache 挡住热编辑
- 文件缺失 / 为空 / 读失败只记一次 warning，返回空串，不影响 Agent 运行
"""

from __future__ import annotations

import logging
from pathlib import Path

from ...config import ROOT_DIR, get_settings

logger = logging.getLogger(__name__)

#: 注入顺序即列表顺序
PLATFORM_FILES = ("chart-output",)

#: 每段平台提示词的行内标记前缀，用于幂等判断
MARKER_PREFIX = "<!-- platform:"

_PACKAGE_PLATFORM_DIR = Path(__file__).resolve().parent / "platform"
_CACHE: dict[str, tuple[int, int, str]] = {}
_WARNED: set[str] = set()


def platform_prompts_dir() -> Path:
    """解析平台提示词目录（默认包内目录，可被 settings.json 覆盖）。"""
    raw = ""
    try:
        cfg = get_settings().get("platform_prompts") or {}
        if isinstance(cfg, dict):
            raw = str(cfg.get("directory") or "").strip()
    except Exception:  # settings.json 缺失或格式损坏时不阻断运行
        raw = ""
    if not raw:
        return _PACKAGE_PLATFORM_DIR
    path = Path(raw)
    if not path.is_absolute():
        path = ROOT_DIR / path
    return path


def _is_safe_name(name: str) -> bool:
    return bool(name) and "/" not in name and "\\" not in name and ".." not in name


def _warn_once(path: Path, reason: str) -> None:
    key = str(path)
    if key in _WARNED:
        return
    _WARNED.add(key)
    logger.warning("平台提示词不可用（%s）：%s", reason, path)


def load_platform_prompt(name: str) -> str:
    """读取单个平台提示词文件正文；不可用时返回空串。"""
    if not _is_safe_name(name):
        return ""
    path = platform_prompts_dir() / f"{name}.md"
    try:
        stat = path.stat()
    except OSError:
        _warn_once(path, "文件不存在")
        return ""
    key = str(path)
    stamp = (stat.st_mtime_ns, stat.st_size)
    cached = _CACHE.get(key)
    if cached and cached[0] == stamp[0] and cached[1] == stamp[1]:
        return cached[2]
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        _warn_once(path, "读取失败")
        return ""
    _CACHE[key] = (stamp[0], stamp[1], text)
    return text


def platform_prompt_section() -> str:
    """拼装全部平台提示词；无可用内容时返回空串。

    每段带 `<!-- platform:<name> -->` 标记，便于幂等判断和调试。
    """
    chunks: list[str] = []
    for name in PLATFORM_FILES:
        body = load_platform_prompt(name).strip()
        if not body:
            continue
        chunks.append(f"\n\n{MARKER_PREFIX}{name} -->\n{body}")
    return "".join(chunks)


def has_platform_prompt(prompt: str) -> bool:
    """基础提示词里是否已包含平台提示词标记。"""
    return MARKER_PREFIX in (prompt or "")
