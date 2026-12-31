"""SqliteStorage — 实现 agent.protocols.Storage 协议。

封装 agent 所需的所有 DB 操作，agent 包不直接依赖 app.db。
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from datetime import datetime, timezone

from ..agent.group.planning import GroupPlan, plan_step_states
from .db import get_db

logger = logging.getLogger(__name__)


class SqliteStorage:
    """SQLite 持久化实现，满足 agent.protocols.Storage 协议。"""

    async def create_or_get_session(
        self, session_id: str, agent_id: str | None, title: str,
        context_mode: str | None = None,
        collaboration_mode: str | None = None,
        conversation_type: str | None = None,
        group_id: str | None = None,
    ) -> str:
        """创建或复用会话，返回 session_id。"""
        mode = context_mode if context_mode in ("chat", "full") else None
        collab = collaboration_mode if collaboration_mode in ("agent", "plan") else None
        conv = conversation_type if conversation_type in ("single", "group") else None
        async with get_db() as db:
            row = await db.execute("SELECT id FROM sessions WHERE id = ?", (session_id,))
            exists = await row.fetchone()
            if not exists:
                now = datetime.now(timezone.utc).isoformat()
                await db.execute(
                    "INSERT INTO sessions "
                    "(id, agent_id, title, status, context_mode, collaboration_mode, "
                    " conversation_type, group_id, created_at) "
                    "VALUES (?, ?, ?, 'active', ?, ?, ?, ?, ?)",
                    (
                        session_id, agent_id, title[:50],
                        mode or "chat", collab or "agent",
                        conv or "single", group_id, now,
                    ),
                )
                await db.commit()
            else:
                updates = []
                params: list = []
                if mode:
                    updates.append("context_mode = ?")
                    params.append(mode)
                if collab:
                    updates.append("collaboration_mode = ?")
                    params.append(collab)
                if conv:
                    updates.append("conversation_type = ?")
                    params.append(conv)
                if group_id:
                    updates.append("group_id = ?")
                    params.append(group_id)
                if updates:
                    params.append(session_id)
                    await db.execute(
                        f"UPDATE sessions SET {', '.join(updates)} WHERE id = ?",
                        params,
                    )
                    await db.commit()
        return session_id

    async def save_user_message(
        self, session_id: str, content: str, task_id: str | None = None,
    ) -> str:
        """保存用户消息，返回 message_id。"""
        msg_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        async with get_db() as db:
            await db.execute(
                "INSERT INTO messages (id, session_id, task_id, role, content, created_at) "
                "VALUES (?, ?, ?, 'user', ?, ?)",
                (msg_id, session_id, task_id, content, now),
            )
            await db.commit()
        return msg_id

    async def save_assistant_message(
        self, session_id: str, content: str, task_id: str | None = None,
    ) -> str:
        """保存 assistant 回复，返回 message_id。"""
        if not content:
            return ""
        msg_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        async with get_db() as db:
            await db.execute(
                "INSERT INTO messages "
                "(id, session_id, task_id, role, content, created_at) "
                "VALUES (?, ?, ?, 'assistant', ?, ?)",
                (msg_id, session_id, task_id, content, now),
            )
            await db.commit()
        return msg_id

    async def save_group_message(
        self, session_id: str, content: str, speaker: str, speaker_name: str,
        task_id: str | None = None, group_task_id: str | None = None,
    ) -> str:
        """保存群聊消息（带发言者标签），返回 message_id。"""
        if not content:
            return ""
        msg_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        role = "user" if speaker == "user" else "assistant"
        async with get_db() as db:
            await db.execute(
                "INSERT INTO messages "
                "(id, session_id, task_id, group_task_id, role, content, "
                " speaker, speaker_name, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    msg_id, session_id, task_id, group_task_id, role, content,
                    speaker, speaker_name, now,
                ),
            )
            await db.commit()
        return msg_id

    async def set_message_task(self, message_id: str | None, task_id: str) -> None:
        """把已保存的消息归到某个 task 名下。"""
        if not message_id or not task_id:
            return
        async with get_db() as db:
            await db.execute(
                "UPDATE messages SET task_id = ? WHERE id = ?",
                (task_id, message_id),
            )
            await db.commit()

    async def load_group_timeline(self, session_id: str) -> list[dict]:
        """加载群聊时间线（含发言者），供主持人/成员共享上下文。"""
        async with get_db() as db:
            cursor = await db.execute(
                "SELECT role, content, speaker, speaker_name, group_task_id "
                "FROM messages "
                "WHERE session_id = ? ORDER BY created_at, rowid",
                (session_id,),
            )
            rows = await cursor.fetchall()
        timeline: list[dict] = []
        for r in rows:
            role = r["role"]
            if role not in ("user", "assistant"):
                continue
            speaker = r["speaker"] or ("user" if role == "user" else "host")
            speaker_name = r["speaker_name"] or ("用户" if role == "user" else "助手")
            timeline.append({
                "role": role,
                "speaker": speaker,
                "speaker_name": speaker_name,
                "content": r["content"] or "",
                "group_task_id": r["group_task_id"],
            })
        return timeline

    @staticmethod
    async def save_plan(
        *,
        session_id: str,
        plan_kind: str,
        overview: str,
        steps: list[dict],
        markdown: str,
        markdown_path: str,
        run_task_id: str | None = None,
        source_user_message_id: str | None = None,
    ) -> dict:
        """Persist an immutable plan version and supersede pending predecessors."""
        if plan_kind not in {"single", "group"}:
            raise ValueError(f"unsupported plan kind: {plan_kind}")
        body = str(markdown or "").strip()
        if not body:
            raise ValueError("plan markdown cannot be empty")
        plan_overview = str(overview or "").strip()
        if not plan_overview:
            raise ValueError("plan overview cannot be empty")
        plan_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        plan_payload = {
            "overview": plan_overview,
            "steps": steps if isinstance(steps, list) else [],
        }
        content_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
        async with get_db() as db:
            if not source_user_message_id and run_task_id:
                cursor = await db.execute(
                    "SELECT id FROM messages WHERE session_id = ? AND task_id = ? "
                    "AND role = 'user' ORDER BY created_at DESC, rowid DESC LIMIT 1",
                    (session_id, run_task_id),
                )
                source_row = await cursor.fetchone()
                if source_row:
                    source_user_message_id = source_row["id"]
            await db.execute(
                "UPDATE group_plans SET status = 'superseded', finished_at = ? "
                "WHERE session_id = ? "
                "AND status IN ('pending_approval', 'interrupted')",
                (now, session_id),
            )
            row = await db.execute(
                "SELECT COALESCE(MAX(version), 0) AS version FROM group_plans "
                "WHERE session_id = ?",
                (session_id,),
            )
            current = await row.fetchone()
            version = int(current["version"] if current else 0) + 1
            await db.execute(
                "INSERT INTO group_plans "
                "(id, session_id, run_task_id, source_user_message_id, plan_kind, version, "
                " status, overview, plan_json, markdown_text, markdown_path, content_hash, "
                " created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 'pending_approval', ?, ?, ?, ?, ?, ?)",
                (
                    plan_id,
                    session_id,
                    run_task_id,
                    source_user_message_id,
                    plan_kind,
                    version,
                    plan_overview,
                    json.dumps(plan_payload, ensure_ascii=False),
                    body,
                    markdown_path,
                    content_hash,
                    now,
                ),
            )
            await db.commit()
        return {
            "id": plan_id,
            "session_id": session_id,
            "run_task_id": run_task_id,
            "source_user_message_id": source_user_message_id,
            "plan_kind": plan_kind,
            "version": version,
            "status": "pending_approval",
            "overview": plan_overview,
            "plan": plan_payload,
            "markdown_text": body,
            "markdown_path": markdown_path,
            "content_hash": content_hash,
            "created_at": now,
            "approved_at": None,
            "finished_at": None,
        }

    @staticmethod
    async def save_group_plan(
        session_id: str,
        run_task_id: str | None,
        plan: GroupPlan,
        markdown_path: str,
        source_user_message_id: str | None = None,
    ) -> dict:
        """Persist a structured group plan through the shared plan repository."""
        return await SqliteStorage.save_plan(
            session_id=session_id,
            plan_kind="group",
            overview=plan.overview,
            steps=[step.to_dict() for step in plan.steps],
            markdown=plan.to_markdown(),
            markdown_path=markdown_path,
            run_task_id=run_task_id,
            source_user_message_id=source_user_message_id,
        )

    async def get_message(self, message_id: str) -> dict | None:
        async with get_db() as db:
            cursor = await db.execute(
                "SELECT * FROM messages WHERE id = ?", (message_id,)
            )
            row = await cursor.fetchone()
        return dict(row) if row else None

    @staticmethod
    def _group_plan_row(row) -> dict | None:
        if not row:
            return None
        value = dict(row)
        try:
            payload = json.loads(value.get("plan_json") or "{}")
        except json.JSONDecodeError:
            payload = {}
        if isinstance(payload, dict):
            steps = payload.get("steps") or []
            overview = payload.get("overview") or value.get("overview") or ""
        else:
            steps = payload if isinstance(payload, list) else []
            overview = value.get("overview") or ""
        value.pop("plan_json", None)
        value["plan"] = {
            "overview": overview,
            "steps": steps if isinstance(steps, list) else [],
        }
        value["plan_kind"] = value.get("plan_kind") or "group"
        value["markdown_text"] = value.get("markdown_text") or ""
        value["content_hash"] = value.get("content_hash") or ""
        return value

    async def get_latest_plan(self, session_id: str) -> dict | None:
        async with get_db() as db:
            cursor = await db.execute(
                "SELECT * FROM group_plans WHERE session_id = ? "
                "ORDER BY version DESC LIMIT 1",
                (session_id,),
            )
            row = await cursor.fetchone()
        return self._group_plan_row(row)

    async def get_latest_group_plan(self, session_id: str) -> dict | None:
        return await self.get_latest_plan(session_id)

    async def get_plan(self, plan_id: str) -> dict | None:
        async with get_db() as db:
            cursor = await db.execute(
                "SELECT * FROM group_plans WHERE id = ?", (plan_id,)
            )
            row = await cursor.fetchone()
        return self._group_plan_row(row)

    async def get_group_plan(self, plan_id: str) -> dict | None:
        return await self.get_plan(plan_id)

    async def claim_plan_for_execution(
        self, plan_id: str, session_id: str | None = None,
    ) -> dict | None:
        """Atomically admit one pending/interrupted plan for execution."""
        now = datetime.now(timezone.utc).isoformat()
        session_clause = " AND session_id = ?" if session_id else ""
        params: tuple[str, ...] = (
            (now, plan_id, session_id) if session_id else (now, plan_id)
        )
        async with get_db() as db:
            cursor = await db.execute(
                "UPDATE group_plans SET status = 'running', approved_at = ?, "
                "finished_at = NULL WHERE id = ? "
                "AND status IN ('pending_approval', 'interrupted')"
                + session_clause,
                params,
            )
            if cursor.rowcount <= 0:
                await db.rollback()
                return None
            await db.execute(
                "UPDATE group_tasks SET status = 'waiting', error = NULL, "
                "started_at = NULL, finished_at = NULL "
                "WHERE plan_id = ? AND status = 'interrupted'",
                (plan_id,),
            )
            await db.commit()
        return await self.get_plan(plan_id)

    async def claim_group_plan_for_execution(self, plan_id: str) -> dict | None:
        return await self.claim_plan_for_execution(plan_id)

    async def update_plan_status(
        self,
        plan_id: str,
        status: str,
        *,
        run_task_id: str | None = None,
        finished: bool = False,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        async with get_db() as db:
            await db.execute(
                "UPDATE group_plans SET status = ?, run_task_id = COALESCE(?, run_task_id), "
                "finished_at = CASE WHEN ? THEN ? ELSE finished_at END WHERE id = ?",
                (status, run_task_id, 1 if finished else 0, now, plan_id),
            )
            await db.commit()

    async def update_group_plan_status(
        self,
        plan_id: str,
        status: str,
        *,
        run_task_id: str | None = None,
        finished: bool = False,
    ) -> None:
        await self.update_plan_status(
            plan_id,
            status,
            run_task_id=run_task_id,
            finished=finished,
        )

    async def create_group_plan_tasks(
        self,
        *,
        plan_id: str,
        session_id: str,
        run_task_id: str,
        plan: dict,
    ) -> list[dict]:
        """Create one persistent group task for every plan step if not already present."""
        async with get_db() as db:
            cursor = await db.execute(
                "SELECT id FROM group_tasks WHERE plan_id = ? AND step_id IS NOT NULL",
                (plan_id,),
            )
            if await cursor.fetchone():
                return await self.list_group_plan_tasks(plan_id)

            now = datetime.now(timezone.utc).isoformat()
            for step in plan.get("steps") or []:
                await db.execute(
                    "INSERT INTO group_tasks "
                    "(id, session_id, run_task_id, plan_id, step_id, assignee_agent_id, "
                    " title, instruction, expected_output, depends_on, status, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'waiting', ?)",
                    (
                        str(uuid.uuid4()),
                        session_id,
                        run_task_id,
                        plan_id,
                        step.get("id"),
                        step.get("assignee_agent_id"),
                        step.get("title"),
                        step.get("instruction"),
                        step.get("expected_output") or "",
                        json.dumps(step.get("depends_on") or [], ensure_ascii=False),
                        now,
                    ),
                )
            await db.commit()
        return await self.list_group_plan_tasks(plan_id)

    @staticmethod
    def _group_task_row(row) -> dict:
        value = dict(row)
        try:
            value["depends_on"] = json.loads(value.get("depends_on") or "[]")
        except json.JSONDecodeError:
            value["depends_on"] = []
        return value

    async def list_group_plan_tasks(self, plan_id: str) -> list[dict]:
        async with get_db() as db:
            cursor = await db.execute(
                "SELECT * FROM group_tasks WHERE plan_id = ? "
                "ORDER BY created_at, rowid",
                (plan_id,),
            )
            rows = await cursor.fetchall()
        return [self._group_task_row(row) for row in rows]

    async def create_group_task(
        self,
        *,
        session_id: str,
        run_task_id: str,
        assignee_agent_id: str,
        title: str,
        instruction: str,
        expected_output: str = "",
        depends_on: list[str] | None = None,
        parent_task_id: str | None = None,
        round_no: int | None = None,
        status: str = "waiting",
    ) -> dict:
        task_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        async with get_db() as db:
            await db.execute(
                "INSERT INTO group_tasks "
                "(id, session_id, run_task_id, parent_task_id, assignee_agent_id, "
                " title, instruction, expected_output, depends_on, status, round_no, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    task_id, session_id, run_task_id, parent_task_id,
                    assignee_agent_id, title, instruction, expected_output or "",
                    json.dumps(depends_on or [], ensure_ascii=False),
                    status, round_no, now,
                ),
            )
            await db.commit()
        return await self.get_group_task(task_id)

    async def get_group_task(self, task_id: str) -> dict | None:
        async with get_db() as db:
            cursor = await db.execute(
                "SELECT * FROM group_tasks WHERE id = ?", (task_id,)
            )
            row = await cursor.fetchone()
        return self._group_task_row(row) if row else None

    async def list_run_group_tasks(self, run_task_id: str) -> list[dict]:
        async with get_db() as db:
            cursor = await db.execute(
                "SELECT * FROM group_tasks WHERE run_task_id = ? "
                "ORDER BY created_at, rowid",
                (run_task_id,),
            )
            rows = await cursor.fetchall()
        return [self._group_task_row(row) for row in rows]

    async def list_session_group_tasks(self, session_id: str) -> list[dict]:
        """List all group tasks in one conversation across user turns."""
        async with get_db() as db:
            cursor = await db.execute(
                "SELECT * FROM group_tasks WHERE session_id = ? "
                "ORDER BY created_at, rowid",
                (session_id,),
            )
            rows = await cursor.fetchall()
        return [self._group_task_row(row) for row in rows]

    async def find_duplicate_group_task(
        self,
        run_task_id: str,
        assignee_agent_id: str,
        title: str,
        instruction: str,
    ) -> dict | None:
        async with get_db() as db:
            cursor = await db.execute(
                "SELECT * FROM group_tasks WHERE run_task_id = ? "
                "AND assignee_agent_id = ? AND title = ? AND instruction = ? "
                "AND plan_id IS NULL "
                "AND status IN ('waiting', 'running', 'done') "
                "ORDER BY created_at DESC LIMIT 1",
                (run_task_id, assignee_agent_id, title, instruction),
            )
            row = await cursor.fetchone()
        return self._group_task_row(row) if row else None

    async def update_group_task_status(
        self,
        task_id: str,
        status: str,
        *,
        result_message_id: str | None = None,
        result_text: str | None = None,
        error: str | None = None,
        started: bool = False,
        finished: bool = False,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        async with get_db() as db:
            await db.execute(
                "UPDATE group_tasks SET status = ?, "
                "result_message_id = COALESCE(?, result_message_id), "
                "result_text = COALESCE(?, result_text), error = ?, "
                "started_at = CASE WHEN ? THEN ? ELSE started_at END, "
                "finished_at = CASE WHEN ? THEN ? ELSE finished_at END "
                "WHERE id = ?",
                (
                    status, result_message_id, result_text, error,
                    1 if started else 0, now,
                    1 if finished else 0, now,
                    task_id,
                ),
            )
            await db.commit()

    async def get_plan_view(self, session_id: str) -> dict | None:
        plan = await self.get_latest_plan(session_id)
        draft = await self.get_latest_group_plan_draft(session_id)
        if not plan:
            if not draft:
                return None
            return {"plan": None, "steps": [], "tasks": [], "draft": draft}
        tasks = await self.list_group_plan_tasks(plan["id"])
        by_step = {
            str(task.get("step_id")): task
            for task in tasks
            if task.get("step_id")
        }
        states = plan_step_states(plan["plan"].get("steps") or [], by_step)
        steps = []
        for step in plan["plan"].get("steps") or []:
            item = dict(step)
            task = by_step.get(str(step.get("id")))
            item["status"] = states.get(str(step.get("id")), "waiting")
            item["task_id"] = task.get("id") if task else None
            item["error"] = task.get("error") if task else None
            steps.append(item)
        return {"plan": plan, "steps": steps, "tasks": tasks, "draft": draft}

    async def get_group_plan_view(self, session_id: str) -> dict | None:
        return await self.get_plan_view(session_id)

    @staticmethod
    async def create_group_plan_draft(
        *,
        session_id: str,
        source_task_id: str | None,
        source_user_message_id: str | None,
        research_outputs: list[dict],
    ) -> dict:
        draft_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        async with get_db() as db:
            await db.execute(
                "UPDATE group_plan_drafts SET status = 'superseded', updated_at = ? "
                "WHERE session_id = ? AND status IN "
                "('research_ready', 'compiling', 'retry_pending')",
                (now, session_id),
            )
            await db.execute(
                "INSERT INTO group_plan_drafts "
                "(id, session_id, source_task_id, source_user_message_id, "
                " research_json, status, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, 'research_ready', ?, ?)",
                (
                    draft_id,
                    session_id,
                    source_task_id,
                    source_user_message_id,
                    json.dumps(research_outputs, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            await db.commit()
        return await SqliteStorage().get_group_plan_draft(draft_id)

    @staticmethod
    def _group_plan_draft_row(row) -> dict | None:
        if not row:
            return None
        value = dict(row)
        try:
            research = json.loads(value.get("research_json") or "[]")
        except json.JSONDecodeError:
            research = []
        value["research_outputs"] = research if isinstance(research, list) else []
        value.pop("research_json", None)
        return value

    async def get_group_plan_draft(self, draft_id: str) -> dict | None:
        async with get_db() as db:
            cursor = await db.execute(
                "SELECT * FROM group_plan_drafts WHERE id = ?", (draft_id,)
            )
            row = await cursor.fetchone()
        return self._group_plan_draft_row(row)

    async def get_latest_group_plan_draft(
        self, session_id: str,
    ) -> dict | None:
        async with get_db() as db:
            cursor = await db.execute(
                "SELECT * FROM group_plan_drafts WHERE session_id = ? "
                "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (session_id,),
            )
            row = await cursor.fetchone()
        return self._group_plan_draft_row(row)

    async def update_group_plan_draft(
        self,
        draft_id: str,
        status: str,
        *,
        plan_id: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        async with get_db() as db:
            await db.execute(
                "UPDATE group_plan_drafts SET status = ?, "
                "plan_id = COALESCE(?, plan_id), error_code = ?, "
                "error_message = ?, updated_at = ? WHERE id = ?",
                (
                    status, plan_id, error_code, error_message, now, draft_id,
                ),
            )
            await db.commit()

    async def claim_group_plan_draft_for_compile(
        self, draft_id: str,
    ) -> dict | None:
        now = datetime.now(timezone.utc).isoformat()
        async with get_db() as db:
            cursor = await db.execute(
                "UPDATE group_plan_drafts SET status = 'compiling', "
                "error_code = NULL, error_message = NULL, updated_at = ? "
                "WHERE id = ? AND status = 'retry_pending'",
                (now, draft_id),
            )
            if cursor.rowcount <= 0:
                await db.rollback()
                return None
            await db.commit()
        return await self.get_group_plan_draft(draft_id)

    async def find_legacy_group_plan_research(
        self, session_id: str,
    ) -> dict | None:
        """Recover one unambiguous failed planning task without inventing content."""
        async with get_db() as db:
            cursor = await db.execute(
                "SELECT task_id FROM trace_log WHERE session_id = ? "
                "AND event_type = 'error' "
                "AND detail LIKE '%群计划生成失败%' "
                "ORDER BY created_at DESC LIMIT 1",
                (session_id,),
            )
            failed = await cursor.fetchone()
            if not failed or not failed["task_id"]:
                return None
            task_id = str(failed["task_id"])
            cursor = await db.execute(
                "SELECT 1 FROM group_plans WHERE session_id = ? "
                "AND run_task_id = ? LIMIT 1",
                (session_id, task_id),
            )
            if await cursor.fetchone():
                return None
            cursor = await db.execute(
                "SELECT id, role, content, speaker, speaker_name, created_at "
                "FROM messages WHERE session_id = ? AND task_id = ? "
                "ORDER BY created_at, rowid",
                (session_id, task_id),
            )
            rows = await cursor.fetchall()
        user_message = next((row for row in rows if row["role"] == "user"), None)
        outputs = [
            {
                "member": row["speaker"],
                "name": row["speaker_name"] or row["speaker"],
                "text": row["content"] or "",
            }
            for row in rows
            if row["role"] == "assistant"
            and row["speaker"]
            and row["speaker"] != "host"
            and str(row["content"] or "").strip()
        ]
        if not user_message or not outputs:
            return None
        return {
            "source_task_id": task_id,
            "source_user_message_id": user_message["id"],
            "source_user_content": user_message["content"] or "",
            "research_outputs": outputs,
        }

    async def get_session_conversation(self, session_id: str) -> dict:
        """查询会话类型与所属群聊：{"conversation_type", "group_id"}。"""
        async with get_db() as db:
            row = await db.execute(
                "SELECT conversation_type, group_id FROM sessions WHERE id = ?",
                (session_id,),
            )
            result = await row.fetchone()
        if not result:
            return {"conversation_type": "single", "group_id": None}
        return {
            "conversation_type": result["conversation_type"] or "single",
            "group_id": result["group_id"],
        }

    async def get_context_mode(self, session_id: str) -> str:
        """查询会话的上下文回放方式。缺省为 chat。"""
        async with get_db() as db:
            row = await db.execute(
                "SELECT context_mode FROM sessions WHERE id = ?", (session_id,),
            )
            result = await row.fetchone()
        if not result:
            return "chat"
        mode = result["context_mode"] or "chat"
        return mode if mode in ("chat", "full") else "chat"

    async def set_context_mode(self, session_id: str, mode: str) -> None:
        """设置会话的上下文回放方式。"""
        if mode not in ("chat", "full"):
            raise ValueError(f"invalid context mode: {mode}")
        async with get_db() as db:
            await db.execute(
                "UPDATE sessions SET context_mode = ? WHERE id = ?",
                (mode, session_id),
            )
            await db.commit()

    async def get_collaboration_mode(self, session_id: str) -> str:
        """查询会话协作模式。缺省为 agent。"""
        async with get_db() as db:
            row = await db.execute(
                "SELECT collaboration_mode FROM sessions WHERE id = ?", (session_id,),
            )
            result = await row.fetchone()
        if not result:
            return "agent"
        mode = result["collaboration_mode"] or "agent"
        return mode if mode in ("agent", "plan") else "agent"

    async def set_collaboration_mode(self, session_id: str, mode: str) -> None:
        """设置会话协作模式。"""
        if mode not in ("agent", "plan"):
            raise ValueError(f"invalid collaboration mode: {mode}")
        async with get_db() as db:
            await db.execute(
                "UPDATE sessions SET collaboration_mode = ? WHERE id = ?",
                (mode, session_id),
            )
            await db.commit()

    async def latest_user_message_id(self, session_id: str) -> str | None:
        """最近一条用户消息的 id。"""
        async with get_db() as db:
            row = await db.execute(
                "SELECT id FROM messages WHERE session_id = ? AND role = 'user' "
                "ORDER BY created_at DESC LIMIT 1",
                (session_id,),
            )
            result = await row.fetchone()
        return result["id"] if result else None

    async def rewind_and_update_user_message(
        self, session_id: str, message_id: str, content: str,
    ) -> None:
        """更新指定用户消息，并删除其后的 messages / 相关 context_snapshots。

        Raises:
            ValueError: 内容为空
            LookupError: 消息不存在或不属于该会话 / 非 user
        """
        text = (content or "").strip()
        if not text:
            raise ValueError("消息内容不能为空")

        async with get_db() as db:
            row = await db.execute(
                "SELECT id, role, created_at FROM messages "
                "WHERE id = ? AND session_id = ?",
                (message_id, session_id),
            )
            target = await row.fetchone()
            if not target:
                raise LookupError("消息不存在")
            if target["role"] != "user":
                raise LookupError("只能编辑用户消息")

            created_at = target["created_at"] or ""

            # 先收集将被删除的消息 id，用于清理快照引用
            cursor = await db.execute(
                "SELECT id FROM messages WHERE session_id = ? AND created_at > ?",
                (session_id, created_at),
            )
            deleted_ids = [r["id"] for r in await cursor.fetchall()]

            await db.execute(
                "DELETE FROM messages WHERE session_id = ? AND created_at > ?",
                (session_id, created_at),
            )
            await db.execute(
                "UPDATE messages SET content = ? WHERE id = ?",
                (text, message_id),
            )

            # 删除该轮及之后的快照，以及指向已删消息 / 目标消息的快照
            await db.execute(
                "DELETE FROM context_snapshots "
                "WHERE session_id = ? AND created_at >= ?",
                (session_id, created_at),
            )
            await db.execute(
                "DELETE FROM context_snapshots "
                "WHERE session_id = ? AND user_message_id = ?",
                (session_id, message_id),
            )
            for did in deleted_ids:
                await db.execute(
                    "DELETE FROM context_snapshots "
                    "WHERE session_id = ? AND user_message_id = ?",
                    (session_id, did),
                )
            await db.commit()

    async def save_context_snapshot(
        self, session_id: str, user_message_id: str | None, messages: list,
    ) -> None:
        """保存一轮结束时模型实际看到的完整消息。"""
        if not messages:
            return
        snap_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        payload = json.dumps(messages, ensure_ascii=False)
        async with get_db() as db:
            await db.execute(
                "INSERT INTO context_snapshots "
                "(id, session_id, user_message_id, messages, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (snap_id, session_id, user_message_id, payload, now),
            )
            await db.commit()

    async def load_messages(self, session_id: str, mode: str | None = None) -> list[dict]:
        """加载历史。chat 只含可见对话；full 用最新快照，并接上快照之后的新消息。"""
        if mode is None:
            mode = await self.get_context_mode(session_id)
        visible = await self._load_visible_rows(session_id)
        if mode != "full":
            return self._dedupe_consecutive(visible)

        snapshot = await self._latest_snapshot(session_id)
        if not snapshot:
            return self._dedupe_consecutive(visible)

        try:
            messages = json.loads(snapshot["messages"] or "[]")
        except json.JSONDecodeError:
            logger.warning("context snapshot JSON invalid for session %s", session_id)
            return self._dedupe_consecutive(visible)
        if not isinstance(messages, list):
            return self._dedupe_consecutive(visible)

        snap_at = snapshot["created_at"] or ""
        async with get_db() as db:
            cursor = await db.execute(
                "SELECT role, content FROM messages "
                "WHERE session_id = ? AND created_at > ? ORDER BY created_at",
                (session_id, snap_at),
            )
            tail = await cursor.fetchall()
        for r in tail:
            if r["role"] in ("user", "assistant"):
                messages.append({"role": r["role"], "content": r["content"] or ""})
        return messages

    async def _load_visible_rows(self, session_id: str) -> list[dict]:
        async with get_db() as db:
            cursor = await db.execute(
                "SELECT role, content FROM messages WHERE session_id = ? ORDER BY created_at",
                (session_id,),
            )
            rows = await cursor.fetchall()
        messages: list[dict] = []
        for r in rows:
            if r["role"] in ("user", "assistant"):
                messages.append({"role": r["role"], "content": r["content"] or ""})
        return messages

    async def _latest_snapshot(self, session_id: str):
        async with get_db() as db:
            row = await db.execute(
                "SELECT messages, created_at FROM context_snapshots "
                "WHERE session_id = ? ORDER BY created_at DESC LIMIT 1",
                (session_id,),
            )
            return await row.fetchone()

    @staticmethod
    def _dedupe_consecutive(messages: list[dict]) -> list[dict]:
        """当连续出现同角色消息（前次运行未完成就重试所致），仅保留最后一条。"""
        if len(messages) <= 1:
            return messages

        result = []
        i = len(messages) - 1
        while i >= 0:
            current = messages[i]
            role = current.get("role", "")
            # 跳过前面与当前同角色的连续消息
            j = i - 1
            while j >= 0 and messages[j].get("role") == role:
                j -= 1
            result.append(current)
            i = j

        result.reverse()
        return result

    async def get_agent_config(self, agent_id: str) -> dict | None:
        """查询 agent 配置。"""
        async with get_db() as db:
            row = await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))
            result = await row.fetchone()
            return dict(result) if result else None

    async def get_model_config(self, model_id: str | None = None) -> dict | None:
        """查询模型配置。默认模型时 model_id 为 None。"""
        async with get_db() as db:
            if model_id:
                row = await db.execute("SELECT * FROM models WHERE id = ?", (model_id,))
            else:
                row = await db.execute("SELECT * FROM models WHERE is_default = 1 LIMIT 1")
            cfg = await row.fetchone()
            if not cfg:
                row = await db.execute("SELECT * FROM models LIMIT 1")
                cfg = await row.fetchone()
        return dict(cfg) if cfg else None

    async def get_utility_model_config(self) -> dict | None:
        """查询辅助模型配置（is_utility=1）。未设置则返回 None。"""
        async with get_db() as db:
            row = await db.execute(
                "SELECT * FROM models WHERE is_utility = 1 LIMIT 1"
            )
            cfg = await row.fetchone()
        return dict(cfg) if cfg else None

    async def get_session_agent_id(self, session_id: str) -> str | None:
        """查询会话绑定的 agent_id。"""
        async with get_db() as db:
            row = await db.execute("SELECT agent_id FROM sessions WHERE id = ?", (session_id,))
            session = await row.fetchone()
            if session:
                return session["agent_id"]
        return None

    async def update_session_task(
        self, session_id: str, *, status: str, task_id: str | None = None,
    ) -> None:
        """更新会话的运行状态和当前 task_id。"""
        async with get_db() as db:
            await db.execute(
                "UPDATE sessions SET status = ?, current_task_id = ? WHERE id = ?",
                (status, task_id, session_id),
            )
            await db.commit()

    async def update_session_usage(
        self, session_id: str, *, input_tokens: int, output_tokens: int, cost_usd: float,
        cache_read_tokens: int = 0, cache_creation_tokens: int = 0, currency: str = "USD",
    ) -> None:
        """累加会话的 token 用量和费用。"""
        async with get_db() as db:
            await db.execute(
                "UPDATE sessions SET "
                "input_tokens = COALESCE(input_tokens, 0) + ?, "
                "output_tokens = COALESCE(output_tokens, 0) + ?, "
                "cost_usd = COALESCE(cost_usd, 0) + ?, "
                "cache_read_tokens = COALESCE(cache_read_tokens, 0) + ?, "
                "cache_creation_tokens = COALESCE(cache_creation_tokens, 0) + ?, "
                "currency = CASE WHEN currency IS NULL THEN ? ELSE currency END "
                "WHERE id = ?",
                (input_tokens, output_tokens, cost_usd,
                 cache_read_tokens, cache_creation_tokens, currency,
                 session_id),
            )
            await db.commit()

    async def get_session_running_task(self, session_id: str) -> str | None:
        """查询会话当前运行中的 task_id（仅 status='running' 时返回）。"""
        async with get_db() as db:
            row = await db.execute(
                "SELECT current_task_id FROM sessions WHERE id = ? AND status = 'running'",
                (session_id,),
            )
            session = await row.fetchone()
            if session:
                return session["current_task_id"]
        return None
