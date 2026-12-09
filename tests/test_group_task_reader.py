from __future__ import annotations

import unittest

from investment_agent.agent.tools.group_task_reader import (
    GroupTaskReaderTool,
    register_group_runtime_tools,
)
from investment_agent.agent.registry_container import AgentRegistry


class FakeStorage:
    def __init__(self, tasks: list[dict]):
        self.tasks = tasks

    async def list_session_group_tasks(self, session_id: str) -> list[dict]:
        return [
            task
            for task in self.tasks
            if task.get("session_id") == session_id
        ]

    async def get_group_task(self, task_id: str) -> dict | None:
        return next(
            (task for task in self.tasks if task.get("id") == task_id),
            None,
        )

    async def get_agent_config(self, agent_id: str) -> dict | None:
        return {"id": agent_id, "name": f"name-{agent_id}"}


class FakeEngine:
    def __init__(self) -> None:
        self.registered: list[dict] = []

    def register_tool(self, schema: dict, handler, risk_level: int = 0) -> None:
        self.registered.append(
            {
                "schema": schema,
                "handler": handler,
                "risk_level": risk_level,
            }
        )


class GroupTaskReaderTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.storage = FakeStorage(
            [
                {
                    "id": "task-basic",
                    "session_id": "group-session",
                    "run_task_id": "run-1",
                    "assignee_agent_id": "analyst",
                    "title": "基本面分析",
                    "status": "done",
                    "result_text": "A" * 20 + "B" * 20,
                    "round_no": 1,
                    "created_at": "2026-12-07T01:00:00+00:00",
                    "finished_at": "2026-12-07T01:01:00+00:00",
                },
                {
                    "id": "task-review",
                    "session_id": "group-session",
                    "run_task_id": "run-2",
                    "assignee_agent_id": "reviewer",
                    "title": "复核",
                    "status": "done",
                    "result_text": "review result",
                    "round_no": 1,
                    "created_at": "2026-12-07T02:00:00+00:00",
                    "finished_at": "2026-12-07T02:01:00+00:00",
                },
                {
                    "id": "task-running",
                    "session_id": "group-session",
                    "run_task_id": "run-2",
                    "assignee_agent_id": "reviewer",
                    "title": "当前任务",
                    "status": "running",
                    "result_text": "",
                    "round_no": 2,
                    "created_at": "2026-12-07T03:00:00+00:00",
                    "finished_at": None,
                },
                {
                    "id": "task-other",
                    "session_id": "other-session",
                    "run_task_id": "run-3",
                    "assignee_agent_id": "analyst",
                    "title": "其他会话",
                    "status": "done",
                    "result_text": "secret",
                    "round_no": 1,
                    "created_at": "2026-12-07T04:00:00+00:00",
                    "finished_at": "2026-12-07T04:01:00+00:00",
                },
            ]
        )
        self.tool = GroupTaskReaderTool(
            storage=self.storage,
            session_id="group-session",
            current_task_id="task-running",
        )

    async def test_list_reads_prior_turns_and_only_completed_tasks(self) -> None:
        output = await self.tool.run(action="list")

        self.assertIn("count=2", output)
        self.assertIn("task-basic", output)
        self.assertIn("task-review", output)
        self.assertIn("name-analyst", output)
        self.assertNotIn("task-running", output)
        self.assertNotIn("task-other", output)

    async def test_read_supports_pagination(self) -> None:
        first = await self.tool.run(
            action="read",
            task_id="task-basic",
            offset=0,
            max_chars=1000,
        )
        self.assertIn("complete=true", first)
        self.assertIn("A" * 20, first)

        self.storage.tasks[0]["result_text"] = "A" * 600 + "B" * 600
        first = await self.tool.run(
            action="read",
            task_id="task-basic",
            offset=0,
            max_chars=1000,
        )
        second = await self.tool.run(
            action="read",
            task_id="task-basic",
            offset=1000,
            max_chars=1000,
        )
        self.assertIn("complete=false", first)
        self.assertIn("next_offset=1000", first)
        self.assertIn("complete=true", second)
        self.assertNotIn("next_offset=1000", second)

    async def test_rejects_cross_session_and_unfinished_tasks(self) -> None:
        other = await self.tool.run(action="read", task_id="task-other")
        running = await self.tool.run(action="read", task_id="task-running")

        self.assertIn("不属于当前群聊会话", other)
        self.assertIn("只能读取已完成任务", running)
        self.assertNotIn("secret", other)

    async def test_tool_is_read_only(self) -> None:
        self.assertEqual(self.tool.risk_level, 0)
        self.assertIn("read_only", self.tool.capability_tags)

    def test_tool_is_visible_in_catalog_but_not_auto_bound(self) -> None:
        registry = AgentRegistry()
        registry.bootstrap_default_tools()
        info = next(
            item
            for item in registry.get_all_tool_infos()
            if item["name"] == "group_task_reader"
        )

        self.assertFalse(info["auto_bound"])
        self.assertIn("read_only", info["capability_tags"])

    def test_group_runtime_injection_uses_current_session(self) -> None:
        engine = FakeEngine()
        registered = register_group_runtime_tools(
            engine=engine,
            tool_names=["read_file", "group_task_reader"],
            storage=self.storage,
            session_id="group-session",
            current_task_id="task-running",
        )

        self.assertEqual(registered, ("group_task_reader",))
        self.assertEqual(len(engine.registered), 1)
        self.assertEqual(
            engine.registered[0]["schema"]["name"],
            "group_task_reader",
        )
        self.assertEqual(engine.registered[0]["risk_level"], 0)


if __name__ == "__main__":
    unittest.main()
