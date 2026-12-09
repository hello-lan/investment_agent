from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from investment_agent.app import db
from investment_agent.app.services.group_service import GroupService


class GroupReactConfigTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._old_db_path = db.DB_PATH
        db.DB_PATH = Path(self._tmp.name) / "agent.db"
        await db.init_db()

    async def asyncTearDown(self) -> None:
        db.DB_PATH = self._old_db_path
        self._tmp.cleanup()

    async def test_react_host_config_round_trip_and_defaults(self) -> None:
        group_id = await GroupService.create_group(
            name="ReAct 群",
            member_agent_ids=["research"],
            host_loop_mode="react",
            host_max_steps=12,
        )
        group = await GroupService.get_group(group_id)
        self.assertEqual(group["host_loop_mode"], "react")
        self.assertEqual(group["host_max_steps"], 12)

        await GroupService.update_group(
            group_id=group_id,
            name="Simple 群",
            member_agent_ids=["research"],
            host_loop_mode="invalid",
            host_max_steps=99,
        )
        updated = await GroupService.get_group(group_id)
        self.assertEqual(updated["host_loop_mode"], "simple")
        self.assertEqual(updated["host_max_steps"], 30)

    async def test_database_migration_adds_host_loop_columns(self) -> None:
        async with db.get_db() as conn:
            cursor = await conn.execute("PRAGMA table_info(groups)")
            columns = {row["name"] for row in await cursor.fetchall()}
        self.assertIn("host_loop_mode", columns)
        self.assertIn("host_max_steps", columns)


if __name__ == "__main__":
    unittest.main()
