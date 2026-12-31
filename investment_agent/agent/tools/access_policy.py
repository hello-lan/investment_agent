"""run_command 文件系统访问策略（deny list 模式）。

从 shell 命令中提取路径 token，仅检查是否命中禁止目录。
不在黑名单中的路径一律放行，避免对命令内容的误判。

安全模型：
- investment_agent/ → 读写全拒（项目源码）
- extensions/ → 全部拒绝，已启用技能的子目录除外（只读）
- 其他路径 → 放行
"""

from __future__ import annotations

import os
import re
import shlex

# 系统设备路径白名单（允许访问，不检查 ROOT_DIR 限制）
_SYSTEM_PATHS_UNIX = {"/dev/null", "/dev/stdin", "/dev/stdout", "/dev/stderr"}
_SYSTEM_PATHS_WINDOWS = {"NUL", "CON", "PRN", "AUX"}

_SKILL_READ_LINE = "- `extensions/skills/{name}/` — 只读"

_RUN_COMMAND_PROMPT = """

## run_command 文件访问规则

### 禁止访问
- `investment_agent/` — 项目源码，禁止读写
- `extensions/` — 禁止访问，已启用的技能目录除外（只读）；任何技能的 `references/*.md` 规则文件可只读

### 允许访问
- `data/` — 读写
- `.venv/` — 只读
{skill_lines}- 其他目录不受限制

### 命令执行约定（Windows / Linux 通用）
- `run_command` **已在项目根目录执行**，禁止再 `cd`
- 路径一律使用相对项目根的相对路径，分隔符用 `/`（如 `data/reports/...`、`extensions/skills/...`）
- Windows 上禁止盘符绝对路径（`D:\\...`）和 Git Bash 盘符路径（`/d/...`）；Linux 上也请优先相对路径，不要依赖本机绝对路径
- 不要用单独的 `\\` 做行续写；命令写成单行或用 `&&` 连接

**不要尝试访问被禁止的目录**，否则会收到权限拒绝错误并浪费执行步骤。"""

# ── 安全不变量（硬编码，不可由 Agent 配置覆盖）──

# 顶层目录名：读写全拒
_HARD_DENY_TOP_DIRS = {"investment_agent", ".git", ".claude"}
_HARD_DENY_FILES = {"data/agent.db", "daemon.json"}
_WRITE_COMMANDS = {
    "rm", "rmdir", "mv", "cp", "tee", "mkdir", "touch", "chmod", "chown",
    "del", "erase", "move", "copy", "rd", "md", "ren", "ni",
    "set-content", "out-file", "add-content", "sc",
}

# extensions/ 下允许只读的子目录模式：extensions/skills/{name}/
# 其中 {name} 必须在 Agent 的 _skill_names 中


class AccessPolicy:
    """run_command 的文件系统访问策略（deny list 模式）。

    只检查命令中引用的路径是否命中禁止目录。
    未命中黑名单的路径一律放行。
    """

    def __init__(self, project_root: str, skill_names: list[str] | None = None):
        self.project_root = project_root
        self._skill_names: list[str] = skill_names or []
        self._unrestricted = False

    @property
    def has_skills(self) -> bool:
        return bool(self._skill_names)

    def describe_mode(self) -> str:
        """返回当前权限模式的简短描述。"""
        if not self._skill_names:
            return "无技能(仅data目录)"
        return f"有技能({', '.join(self._skill_names)})"

    def prompt_section(self) -> str:
        """生成 system prompt 注入文本，告知 Agent 文件访问边界。"""
        if self._unrestricted:
            return ""

        skill_lines = "".join(
            _SKILL_READ_LINE.format(name=name) + "\n" for name in self._skill_names
        )
        return _RUN_COMMAND_PROMPT.format(skill_lines=skill_lines)

    def check(self, command: str) -> str | None:
        """检查命令中的路径引用是否命中禁止目录。

        返回 None 表示允许，否则返回错误信息。
        """
        if self._unrestricted:
            return None

        literal_error = self._scan_protected_literals(command)
        if literal_error:
            return literal_error

        tokens = self._extract_tokens(command)

        for token in tokens:
            if not self._is_path_like(token):
                continue

            # 剥离尾部标点（Python dict/list 字面量残留：'path', "path", path;)
            token = token.rstrip(",;:)]}")

            # 剥离外层引号（shell/Python 字符串字面量：'path', "path"）
            if (
                len(token) >= 2
                and token[0] == token[-1]
                and token[0] in ('"', "'")
            ):
                token = token[1:-1]

            # 系统设备路径白名单检查（/dev/null, NUL 等）
            clean_token = token.lstrip("0123456789>&")
            if (
                clean_token in _SYSTEM_PATHS_UNIX
                or clean_token.upper() in _SYSTEM_PATHS_WINDOWS
                or token in _SYSTEM_PATHS_UNIX
                or token.upper() in _SYSTEM_PATHS_WINDOWS
            ):
                continue

            resolved = self._resolve_path_token(token)

            # 防止路径逃逸：resolved 必须是 project_root 本身或其子目录
            root = os.path.normpath(self.project_root)
            if not self._is_within_project(resolved, root):
                return f"权限拒绝: 路径 '{token}' 逃逸出项目目录"

            rel = os.path.relpath(resolved, root)

            # 项目根目录引用（cd 项目根, ls . 等）视为 no-op，放行
            if rel == ".":
                continue

            # ── deny list：只检查是否命中禁止目录 ──
            error = self._check_deny_list(rel, command, token)
            if error:
                return error

        return None  # 未命中任何禁止规则，放行

    def _scan_protected_literals(self, command: str) -> str | None:
        """直接扫描命令文本中的受保护路径，防止引号/代码片段绕过。"""
        text = command.replace("\\", "/")
        if re.search(r"(^|[^A-Za-z0-9_])investment_agent/", text):
            return "权限拒绝: 不允许访问项目源码目录 'investment_agent/'"
        if re.search(r"(^|[^A-Za-z0-9_])\.git(/|$)", text):
            return "权限拒绝: 不允许访问 '.git'"
        if "data/agent.db" in text:
            return "权限拒绝: 不允许访问敏感文件 'data/agent.db'"
        return None

    def _extract_tokens(self, command: str) -> list[str]:
        """抽出命令中的候选路径：shell 词、引号内容和重定向目标。"""
        tokens: list[str] = []
        try:
            tokens.extend(shlex.split(command, posix=True))
        except ValueError:
            tokens.extend(command.split())

        for match in re.finditer(r"""(['"])(.*?)\1""", command):
            tokens.append(match.group(2))
        for match in re.finditer(r"(?:^|[\s])(?:>>?|2>>?)\s*([^\s]+)", command):
            tokens.append(match.group(1).strip("'\""))
        return tokens

    # ── deny list 核心逻辑 ─────────────────────────────────────────────

    def _check_deny_list(
        self, rel_path: str, command: str, path_token: str
    ) -> str | None:
        """检查路径是否命中禁止目录。返回错误信息或 None。"""
        rel_parts = rel_path.replace("\\", "/").split("/")

        rel_posix = rel_path.replace("\\", "/")
        if rel_posix in _HARD_DENY_FILES:
            return f"权限拒绝: 不允许访问敏感文件 '{rel_path}'"

        # 硬拒绝：investment_agent/ — 读写全拒
        if rel_parts[0] in _HARD_DENY_TOP_DIRS:
            return f"权限拒绝: 不允许访问受保护目录 '{rel_path}'"

        # extensions/ 规则
        if rel_parts[0] == "extensions":
            # extensions/skills/{已启用技能}/ — 只读
            if (
                len(rel_parts) >= 3
                and rel_parts[1] == "skills"
                and rel_parts[2] in self._skill_names
            ):
                if self._looks_like_write(command, path_token):
                    return (
                        f"权限拒绝: 技能目录 '{rel_path}' "
                        f"为只读，不允许写入"
                    )
                return None  # 已启用技能目录的读操作，允许

            # 任何技能的 references/*.md 规则文档 — 只读放行
            if self._is_shared_reference_path(rel_path):
                if self._looks_like_write(command, path_token):
                    return f"权限拒绝: 规则文件 '{rel_path}' 为只读，不允许写入"
                return None

            # 其他 extensions/ — 全部拒绝
            return (
                f"权限拒绝: 不允许访问 '{rel_path}'"
                f"（extensions/ 仅限已启用的技能目录）"
            )

        return None  # 不在禁止目录中，放行

    @staticmethod
    def _is_shared_reference_path(rel_path: str) -> bool:
        """extensions/skills/{任意技能}/references/*.md：静态规则文档，只读放行。"""
        parts = rel_path.replace("\\", "/").split("/")
        return (
            len(parts) >= 5
            and parts[0] == "extensions"
            and parts[1] == "skills"
            and parts[3] == "references"
            and parts[-1].lower().endswith(".md")
        )

    # ── 路径解析 ──────────────────────────────────────────────────────

    @staticmethod
    def _normalize_git_bash_path(token: str) -> str | None:
        """仅在 Windows 上将 Git Bash 盘符路径转为本机绝对路径。

        例：`/d/project/foo` → `D:\\project\\foo`

        Linux/macOS 上不得调用：`/etc`、`/home`、`/tmp` 等真实 Unix 路径
        会被误判成盘符路径。无法识别则返回 None。
        """
        if os.name != "nt":
            return None
        unified = token.replace("\\", "/")
        # Git Bash: /d/foo 或 /d
        m = re.match(r"^/([A-Za-z])(?:/(.*))?$", unified)
        if not m:
            return None
        drive = m.group(1).upper()
        rest = (m.group(2) or "").replace("/", "\\")
        if rest:
            return f"{drive}:\\{rest}"
        return f"{drive}:\\"

    def _resolve_path_token(self, token: str) -> str:
        """将命令中的路径 token 解析为规范化绝对路径。"""
        # Windows + Git Bash 盘符路径（/d/...）
        git_bash = self._normalize_git_bash_path(token)
        if git_bash is not None:
            return os.path.normpath(git_bash)

        # 本机绝对路径：Linux/macOS 的 /home/...，或 Windows 的 D:\...
        if os.path.isabs(token):
            return os.path.normpath(token)

        # 相对路径：统一按项目根拼接；Windows 上容忍混合分隔符
        rel = token.replace("\\", os.sep).replace("/", os.sep) if os.name == "nt" else token
        return os.path.normpath(os.path.join(self.project_root, rel))

    @staticmethod
    def _is_within_project(resolved: str, project_root: str) -> bool:
        """判断 resolved 是否为 project_root 本身或其子目录。

        Windows 忽略大小写；比较时强制带目录分隔符前缀，避免
        `/proj` 误匹配 `/project`。
        """
        resolved_cmp = os.path.normpath(resolved)
        root_cmp = os.path.normpath(project_root)
        if os.name == "nt":
            resolved_cmp = os.path.normcase(resolved_cmp)
            root_cmp = os.path.normcase(root_cmp)
        if resolved_cmp == root_cmp:
            return True
        prefix = root_cmp if root_cmp.endswith(os.sep) else root_cmp + os.sep
        return resolved_cmp.startswith(prefix)

    # ── 启发式判断 ────────────────────────────────────────────────────

    def _is_path_like(self, token: str) -> bool:
        """启发式判断 token 是否为文件路径。"""
        if token.startswith("-"):
            return False
        lowered = token.lower()
        if lowered.startswith("http://") or lowered.startswith("https://"):
            return False

        # 裸 "/" / "\" 不是合法路径引用（除号、cmd 行续写残留等）
        if token in {"/", "\\"}:
            return False

        # ── 快速过滤：明显不是路径的 token ──
        # CJK 字符（本项目所有文件路径均为英文/数字/下划线/连字符）
        if re.search(r"[一-鿿㐀-䶿]", token):
            return False
        # markdown 格式标记（**bold**, __italic__）
        if "**" in token or "__" in token:
            return False
        # 全角括号（中文文本特征）
        if "（" in token or "）" in token:
            return False

        # 含路径分隔符的片段即使像代码也要检查，避免 python -c 绕过
        if "/" in token or "\\" in token or ".." in token:
            return True

        # 跳过含不匹配引号或括号的 token（大概率是代码片段，非 shell 路径）
        if self._looks_like_code(token):
            return False
        abs_path = os.path.join(self.project_root, token)
        return os.path.exists(abs_path)

    def _looks_like_code(self, token: str) -> bool:
        """检测 token 是否像 Python 代码片段（而非 shell 路径）。

        heredoc 内的 Python 代码被 split() 拆分后，会产生类似：
          sqlite3.connect('data/agent.db')
          os.path.expanduser('~/.tushare/token')
          ['/home/.../python3','
        的片段。检测方法：
        1. 不匹配的引号 + 不匹配的括号 → 代码
        2. 括号内含引号（函数调用传字符串参数）→ 代码
        3. 不匹配括号 → 代码
        """
        has_quotes = "'" in token or '"' in token

        # 不匹配括号（即使引号匹配也是代码片段）
        if token.count("[") != token.count("]"):
            return True
        if token.count("(") != token.count(")") and has_quotes:
            return True

        if not has_quotes:
            return False

        # 引号不匹配 → 代码片段
        if token.count("'") % 2 != 0 or token.count('"') % 2 != 0:
            return True

        # 括号内含引号：func('path') 或 func("path") 模式 → 代码
        if re.search(r"\([^)]*['\"]", token) or re.search(
            r"\[[^\]]*['\"]", token
        ):
            return True

        return False

    def _looks_like_write(self, command: str, path_token: str) -> bool:
        """判断命令是否对路径执行写操作。"""
        if re.search(r"(?:^|[\s])(?:>>?|2>>?)\s*" + re.escape(path_token), command):
            return True
        if "sed -i" in command.lower() or "sed --in-place" in command.lower():
            return True

        segments = re.split(r"\s*(?:&&|\|\||\||;)\s*", command)
        for segment in segments:
            try:
                words = shlex.split(segment, posix=True)
            except ValueError:
                words = segment.split()
            if not words:
                continue
            verb = os.path.basename(words[0]).lower()
            if verb in _WRITE_COMMANDS:
                return True
        return False

    # ── 工厂方法 ──────────────────────────────────────────────────────

    @classmethod
    def for_agent(cls, project_root: str, skills: list[str]) -> AccessPolicy:
        return cls(project_root, skill_names=list(skills))

    @classmethod
    def unrestricted(cls) -> AccessPolicy:
        """不限制（向后兼容，用于未设置 policy 的场景）。"""
        policy = cls("", skill_names=[])
        policy._unrestricted = True
        return policy
