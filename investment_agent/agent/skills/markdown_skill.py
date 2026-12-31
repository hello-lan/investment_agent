from pathlib import Path

from .base import BaseSkill
from .markdown_parser import ParsedSkill
from .script_runner import run_skill_entry


class MarkdownSkill(BaseSkill):
    def __init__(self, parsed: ParsedSkill):
        self.name = parsed.name
        self.description = parsed.description
        self.tools = parsed.tools
        self.skill_type = parsed.skill_type
        self.depends_on = parsed.depends_on
        self.capability_tags = tuple(parsed.capabilities)
        self._schema = parsed.schema
        self._entry = parsed.entry
        self._skill_dir = parsed.skill_dir
        self._body = parsed.body
        self.main_md_path = parsed.main_md_path

    @property
    def body(self) -> str:
        return self._body.strip()

    @property
    def skill_dir(self) -> Path:
        return self._skill_dir

    @property
    def schema(self) -> dict:
        return self._schema

    async def run(self, **kwargs) -> str:
        if self._entry:
            return await run_skill_entry(self._skill_dir, self._entry, kwargs)
        return self._body.strip()
