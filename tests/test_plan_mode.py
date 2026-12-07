from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

from investment_agent.agent.core.loop.base_loop import _successful_plan
from investment_agent.agent.llm.types import ToolCall
from investment_agent.agent.runner import AgentRunner
from investment_agent.agent.tools.propose_plan import ProposePlanTool, plan_relpath
from investment_agent.app import db
from investment_agent.app.api.sessions import (
    ApprovePlanRequest,
    _get_plan_payload,
    approve_plan,
)
from investment_agent.app.storage import SqliteStorage


class PlanModeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._old_db_path = db.DB_PATH
        db.DB_PATH = Path(self._tmp.name) / "agent.db"
        await db.init_db()

    async def asyncTearDown(self) -> None:
        db.DB_PATH = self._old_db_path
        self._tmp.cleanup()

    async def test_plan_versions_supersede_previous_pending_plan(self) -> None:
        storage = SqliteStorage()
        first = await storage.save_plan(
            session_id="single-session",
            plan_kind="single",
            overview="第一版",
            steps=[],
            markdown="# 第一版\n\n只做第一件事。",
            markdown_path="data/plans/single-session/run-1.md",
            run_task_id="run-1",
        )
        second = await storage.save_plan(
            session_id="single-session",
            plan_kind="single",
            overview="第二版",
            steps=[],
            markdown="# 第二版\n\n只做第二件事。",
            markdown_path="data/plans/single-session/run-2.md",
            run_task_id="run-2",
        )

        old = await storage.get_plan(first["id"])
        latest = await storage.get_latest_plan("single-session")
        self.assertEqual(old["status"], "superseded")
        self.assertEqual(latest["id"], second["id"])
        self.assertEqual(latest["version"], 2)
        self.assertEqual(latest["plan_kind"], "single")
        self.assertEqual(
            latest["content_hash"],
            hashlib.sha256(latest["markdown_text"].encode("utf-8")).hexdigest(),
        )
        self.assertIsNone(await storage.claim_plan_for_execution(first["id"]))

    async def test_new_plan_supersedes_interrupted_previous_version(self) -> None:
        storage = SqliteStorage()
        interrupted = await storage.save_plan(
            session_id="interrupted-session",
            plan_kind="single",
            overview="中断版本",
            steps=[],
            markdown="# 中断版本",
            markdown_path="data/plans/interrupted-session/run-1.md",
            run_task_id="run-1",
        )
        await storage.claim_plan_for_execution(interrupted["id"])
        await storage.update_plan_status(interrupted["id"], "interrupted", finished=True)
        replacement = await storage.save_plan(
            session_id="interrupted-session",
            plan_kind="single",
            overview="替代版本",
            steps=[],
            markdown="# 替代版本",
            markdown_path="data/plans/interrupted-session/run-2.md",
            run_task_id="run-2",
        )

        old = await storage.get_plan(interrupted["id"])
        self.assertEqual(old["status"], "superseded")
        self.assertEqual(
            (await storage.get_latest_plan("interrupted-session"))["id"],
            replacement["id"],
        )

    async def test_plan_tool_persists_database_snapshot_and_event_metadata(self) -> None:
        storage = SqliteStorage()
        plan_path = Path(self._tmp.name) / "task-1.md"
        tool = ProposePlanTool(
            "tool-session",
            storage=storage,
            run_task_id="task-1",
        )
        with (
            patch(
                "investment_agent.agent.tools.propose_plan.plan_file_path",
                return_value=plan_path,
            ),
            patch(
                "investment_agent.agent.tools.propose_plan.plan_relpath",
                return_value="data/plans/tool-session/task-1.md",
            ),
        ):
            result = await tool.run("测试计划", "# 测试计划\n\n1. 执行。")

        self.assertIn("plan_id=", result)
        self.assertIn("version=1", result)
        latest = await storage.get_latest_plan("tool-session")
        self.assertIsNotNone(latest)
        self.assertEqual(latest["plan_kind"], "single")
        self.assertEqual(latest["markdown_text"], "# 测试计划\n\n1. 执行。")
        self.assertEqual(plan_path.read_text(encoding="utf-8"), latest["markdown_text"])

    async def test_approving_superseded_plan_is_rejected(self) -> None:
        storage = SqliteStorage()
        await storage.create_or_get_session(
            session_id="stale-session",
            agent_id="agent-1",
            title="测试",
        )
        first = await storage.save_plan(
            session_id="stale-session",
            plan_kind="single",
            overview="旧计划",
            steps=[],
            markdown="# 旧计划",
            markdown_path="data/plans/stale-session/run-1.md",
            run_task_id="run-1",
        )
        await storage.save_plan(
            session_id="stale-session",
            plan_kind="single",
            overview="新计划",
            steps=[],
            markdown="# 新计划",
            markdown_path="data/plans/stale-session/run-2.md",
            run_task_id="run-2",
        )

        with self.assertRaises(HTTPException) as raised:
            await approve_plan(
                "stale-session",
                ApprovePlanRequest(plan_id=first["id"]),
            )

        self.assertEqual(raised.exception.status_code, 409)

    async def test_unified_plan_endpoint_returns_single_agent_plan(self) -> None:
        storage = SqliteStorage()
        await storage.create_or_get_session(
            session_id="view-session",
            agent_id="agent-1",
            title="测试",
        )
        saved = await storage.save_plan(
            session_id="view-session",
            plan_kind="single",
            overview="统一视图",
            steps=[],
            markdown="# 统一视图",
            markdown_path="data/plans/view-session/run-1.md",
            run_task_id="run-1",
        )

        view = await _get_plan_payload("view-session")

        self.assertEqual(view["plan"]["id"], saved["id"])
        self.assertEqual(view["plan"]["plan_kind"], "single")
        self.assertEqual(view["steps"], [])

    async def test_approved_snapshot_is_injected_instead_of_file_content(self) -> None:
        runner = AgentRunner(SqliteStorage())
        runner._approved_plan = {
            "id": "plan-1",
            "version": 3,
            "content_hash": "abc123",
            "markdown_text": "# 审批快照\n\n只执行这一项。",
        }
        messages = [{"role": "user", "content": "已批准计划"}]

        result = runner._inject_approved_plan(messages)

        content = result[-1]["content"]
        self.assertIn("已批准计划（不可变快照）", content)
        self.assertIn("# 审批快照", content)
        self.assertIn("content_hash: abc123", content)
        self.assertIn("不要用文件系统中的同名文件替代该快照", content)

    async def test_finalize_approved_plan_updates_terminal_status(self) -> None:
        storage = SqliteStorage()
        saved = await storage.save_plan(
            session_id="finish-session",
            plan_kind="single",
            overview="完成测试",
            steps=[],
            markdown="# 完成测试",
            markdown_path="data/plans/finish-session/run-1.md",
            run_task_id="planning-run",
        )
        await storage.claim_plan_for_execution(saved["id"], "finish-session")
        runner = AgentRunner(storage)
        runner._approved_plan = saved
        runner._approved_plan_task_id = "execution-run"

        await runner.finalize_approved_plan("done")

        final = await storage.get_plan(saved["id"])
        self.assertEqual(final["status"], "completed")
        self.assertEqual(final["run_task_id"], "execution-run")
        self.assertIsNotNone(final["finished_at"])

    def test_new_plan_path_is_task_scoped(self) -> None:
        self.assertEqual(
            plan_relpath("session-1", "task-abc"),
            "data/plans/session-1/task-abc.md",
        )

    def test_plan_success_metadata_is_parsed_for_event(self) -> None:
        ready = _successful_plan(
            [ToolCall(
                id="call-1",
                name="propose_plan",
                input={"overview": "测试"},
            )],
            [{
                "tool_use_id": "call-1",
                "content": (
                    "已写入计划: data/plans/session-1/task-1.md\n"
                    "plan_id=plan-1\nversion=2\nplan_kind=single"
                ),
            }],
        )

        self.assertEqual(ready["path"], "data/plans/session-1/task-1.md")
        self.assertEqual(ready["plan_id"], "plan-1")
        self.assertEqual(ready["version"], 2)
        self.assertEqual(ready["plan_kind"], "single")


if __name__ == "__main__":
    unittest.main()
