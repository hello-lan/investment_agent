"""Subagent / 主 Agent 文件作用域策略。"""

from __future__ import annotations

from pathlib import Path

from ...config import ROOT_DIR

_READ_RESULT_SECTION = """### 读取结果说明
- `read_file` / `list_files` / `search_text` 会先返回 `[result]` 元信息头，再给出正文
- 如头部出现 `complete=false` 或 `has_more=true`，表示结果不完整，不能据此声称已覆盖全部内容
- 继续读取时，优先使用头部提供的 `next_start_line`（`read_file`）或 `next_offset`（`list_files`）；`search_text` 命中超限时按提示收窄 `path` 或行区间重搜"""

_DENY_COMMON = """- `investment_agent/` 项目源码
- `extensions/` 中未启用的技能目录（例外：任何技能 `references/*.md` 规则文件可只读）
- `.git/`、`.claude/`、虚拟环境目录、数据库文件"""

_FILE_SCOPE_PROMPT = """

## 文件作用域规则

### 允许读取
{read_lines}
### 允许写入
- `{data_root}/` 及其子目录
- 仅提供文件名时，默认写入 `{default_write}/`
{output_line}- 子Agent工作区：`{workspace}/`

{read_result}

### 禁止访问
{deny_common}
- 任何未列入 targets 的读取路径"""

_MAIN_SCOPE_WRITE = """### 可写入范围
- 仅允许写入 `{data_root}/` 及其子目录
- 仅提供文件名时，默认写入 `{default_write}/`
{output_line}"""

_MAIN_SCOPE_NO_WRITE = """### 写入
- 未挂载写入或执行工具。不要写文件，不要执行命令。"""

_MAIN_SCOPE_PROMPT = """

## 安全文件工具访问规则

### 可读取范围
{read_lines}
{write_block}

{read_result}

### 禁止访问
{deny_common}
- 任何未列入可读取范围的路径"""

_OUTPUT_LINE = "- 推荐输出路径：`{path}`"


class FileScopePolicy:
    """约束 Agent 可读写的文件范围。"""

    _FORBIDDEN_TOP_DIRS = {
        "investment_agent",
        "extensions",
        ".git",
        ".claude",
        ".venv",
        ".venv_2",
        "__pycache__",
    }
    _FORBIDDEN_PATHS = {
        "data/agent.db",
        "daemon.json",
    }

    def __init__(
        self,
        project_root: str | Path,
        targets: list[str | Path],
        workspace_root: str | Path,
        output_path: str | None = None,
        skill_names: list[str] | None = None,
    ):
        self.project_root = Path(project_root).resolve()
        self.data_root = self.project_root / "data"
        self.default_write_root = self.data_root / "tmp"
        self._skill_names: list[str] = list(skill_names or [])
        # 共享规则目录：任何技能的 references/*.md 都是静态规则文档，对所有 Agent 只读放行
        self._shared_reference_roots: list[Path] = [
            path.resolve()
            for path in (self.project_root / "extensions" / "skills").glob("*/references")
            if path.is_dir()
        ]
        self.workspace_root = self._resolve_within_data(workspace_root, default_to_tmp=False)
        self.workspace_root.mkdir(parents=True, exist_ok=True)
        self.default_write_root.mkdir(parents=True, exist_ok=True)
        self.output_path = (
            self._validate_write_path(output_path)
            if output_path else None
        )

        if not targets:
            raise ValueError("Agent 必须提供至少一个 targets 路径")

        self.read_targets = [
            self._validate_allowed_path(path, purpose="read")
            for path in targets
        ]

    @classmethod
    def check_write_path(
        cls,
        raw_path: str,
        *,
        project_root: str | Path = ROOT_DIR,
    ) -> Path:
        """只校验写入路径是否在 data/ 内并返回绝对路径，不创建目录。"""
        root = Path(project_root).resolve()
        data_root = root / "data"
        path = Path(raw_path)
        if not path.is_absolute():
            path = root / path
        resolved = path.resolve()
        if resolved == data_root or data_root not in resolved.parents:
            raise ValueError(f"写入路径必须位于 data 目录内: {raw_path}")
        rel = resolved.relative_to(root).as_posix()
        if rel in cls._FORBIDDEN_PATHS:
            raise ValueError(f"禁止访问敏感文件: {rel}")
        return resolved

    @classmethod
    def for_main_agent(
        cls,
        project_root: str | Path = ROOT_DIR,
        skill_names: list[str] | None = None,
        output_path: str | None = None,
        workspace_root: str | Path | None = None,
    ) -> "FileScopePolicy":
        """创建主 Agent 的文件作用域。

        可读：`data/` + 已启用 `extensions/skills/{name}/`（只读）。
        可写：仅 `data/`。
        """
        project_root = Path(project_root).resolve()
        data_root = project_root / "data"
        data_root.mkdir(parents=True, exist_ok=True)

        names = list(skill_names or [])
        targets: list[str | Path] = ["data"]
        for name in names:
            skill_dir = project_root / "extensions" / "skills" / name
            if skill_dir.is_dir():
                targets.append(skill_dir)

        return cls(
            project_root=project_root,
            targets=targets,
            workspace_root=workspace_root or "data/tmp/main-agent",
            output_path=output_path,
            skill_names=names,
        )

    @classmethod
    def for_subagent(
        cls,
        *,
        project_root: str | Path = ROOT_DIR,
        targets: list[str],
        workspace_root: str | Path,
        output_path: str | None = None,
        skill_names: list[str] | None = None,
    ) -> "FileScopePolicy":
        """创建子 Agent 的任务级窄作用域。"""
        return cls(
            project_root=project_root,
            targets=targets,
            workspace_root=workspace_root,
            output_path=output_path,
            skill_names=skill_names,
        )

    def prompt_section(self) -> str:
        read_lines = "\n".join(f"- `{self._to_rel(path)}`" for path in self.read_targets)
        output_line = ""
        if self.output_path:
            output_line = _OUTPUT_LINE.format(path=self._to_rel(self.output_path)) + "\n"
        return _FILE_SCOPE_PROMPT.format(
            read_lines=read_lines + "\n",
            data_root=self._to_rel(self.data_root),
            default_write=self._to_rel(self.default_write_root),
            output_line=output_line,
            workspace=self._to_rel(self.workspace_root),
            read_result=_READ_RESULT_SECTION,
            deny_common=_DENY_COMMON,
        )

    def main_agent_prompt_section(self, *, include_write: bool = True) -> str:
        read_lines = []
        for path in self.read_targets:
            suffix = "/" if path.is_dir() else ""
            read_lines.append(f"- `{self._to_rel(path)}{suffix}`")
        if include_write:
            output_line = ""
            if self.output_path:
                output_line = _OUTPUT_LINE.format(path=self._to_rel(self.output_path))
            write_block = _MAIN_SCOPE_WRITE.format(
                data_root=self._to_rel(self.data_root),
                default_write=self._to_rel(self.default_write_root),
                output_line=output_line,
            )
        else:
            write_block = _MAIN_SCOPE_NO_WRITE
        return _MAIN_SCOPE_PROMPT.format(
            read_lines="\n".join(read_lines) + "\n",
            write_block=write_block,
            read_result=_READ_RESULT_SECTION,
            deny_common=_DENY_COMMON,
        )

    def read_roots(self) -> list[Path]:
        roots: list[Path] = []
        for path in self.read_targets:
            roots.append(path if path.is_dir() else path.parent)
        return roots

    def resolve_read_path(self, raw_path: str, *, allow_dir: bool = False) -> Path:
        path = self._resolve_within_project(raw_path)
        if not path.exists():
            raise ValueError(f"路径不存在: {raw_path}")
        self._reject_forbidden(path)
        if path.is_dir() and not allow_dir:
            raise ValueError(f"需要文件路径，收到目录: {raw_path}")
        if not self._is_within_read_scope(path):
            raise ValueError(f"路径未授权读取: {raw_path}")
        return path

    def resolve_write_path(self, raw_path: str) -> Path:
        path = self._resolve_within_data(raw_path, default_to_tmp=True)
        self._reject_forbidden(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def iter_search_files(self, base_path: str | None = None) -> list[Path]:
        files: list[Path] = []
        if base_path:
            resolved = self.resolve_read_path(base_path, allow_dir=True)
            candidates = [resolved]
        else:
            candidates = list(self.read_targets)

        for candidate in candidates:
            if candidate.is_file():
                files.append(candidate)
                continue
            files.extend(
                p for p in candidate.rglob("*")
                if p.is_file() and self._is_within_read_scope(p)
            )
        return sorted(set(files))

    def _validate_allowed_path(self, raw_path: str | Path, *, purpose: str) -> Path:
        path = self._resolve_within_project(raw_path)
        self._reject_forbidden(path)
        if purpose == "read" and not path.exists():
            raise ValueError(f"targets 路径不存在: {raw_path}")
        return path

    def _validate_write_path(self, raw_path: str) -> Path:
        path = self._resolve_within_data(raw_path, default_to_tmp=True)
        self._reject_forbidden(path)
        return path

    def _is_enabled_skill_path(self, rel: str) -> bool:
        """extensions/skills/{已启用技能}/... 只读白名单。"""
        if not self._skill_names:
            return False
        parts = rel.split("/")
        return (
            len(parts) >= 3
            and parts[0] == "extensions"
            and parts[1] == "skills"
            and parts[2] in self._skill_names
        )

    def _is_shared_reference(self, path: Path) -> bool:
        """任何技能的 references/*.md 规则文档：只读放行（不依赖技能是否启用）。"""
        if path.suffix.lower() != ".md":
            return False
        resolved = path.resolve()
        return any(root in resolved.parents for root in self._shared_reference_roots)

    def _reject_forbidden(self, path: Path) -> None:
        rel = self._to_rel(path)
        if rel == ".":
            return
        top = rel.split("/", 1)[0]
        if top in self._FORBIDDEN_TOP_DIRS:
            if top == "extensions" and (
                self._is_enabled_skill_path(rel) or self._is_shared_reference(path)
            ):
                return
            raise ValueError(f"禁止访问敏感目录: {rel}")
        if rel in self._FORBIDDEN_PATHS:
            raise ValueError(f"禁止访问敏感文件: {rel}")

    def _is_within_read_scope(self, path: Path) -> bool:
        if self._is_shared_reference(path):
            return True
        for target in self.read_targets:
            if path == target:
                return True
            if target.is_dir() and target in path.parents:
                return True
            if target.is_file() and path == target:
                return True
        return False

    def _resolve_within_project(self, raw_path: str | Path) -> Path:
        path = Path(raw_path)
        if not path.is_absolute():
            path = self.project_root / path
        resolved = path.resolve()
        if resolved != self.project_root and self.project_root not in resolved.parents:
            raise ValueError(f"路径逃逸出项目目录: {raw_path}")
        return resolved

    def _resolve_within_data(
        self,
        raw_path: str | Path,
        *,
        default_to_tmp: bool,
    ) -> Path:
        path = Path(raw_path)
        if path.is_absolute():
            resolved = path.resolve()
        else:
            if path.parent == Path("."):
                base = self.default_write_root if default_to_tmp else self.data_root
            elif path.parts and path.parts[0] == "data":
                base = self.project_root
            else:
                base = self.data_root
            resolved = (base / path).resolve()

        if resolved != self.data_root and self.data_root not in resolved.parents:
            raise ValueError(f"写入路径必须位于 data 目录内: {raw_path}")
        return resolved

    def _to_rel(self, path: Path) -> str:
        try:
            return path.relative_to(self.project_root).as_posix()
        except ValueError:
            return path.as_posix()
