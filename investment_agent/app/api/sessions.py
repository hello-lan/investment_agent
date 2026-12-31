"""会话 API 路由 — 薄层，委托 SessionService 处理业务逻辑。"""

import logging

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..services.session_service import SessionService

_log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/sessions", tags=["sessions"])


class ContextModeRequest(BaseModel):
    mode: str


class CollaborationModeRequest(BaseModel):
    mode: str


class ApprovePlanRequest(BaseModel):
    plan_id: str


class ForkRequest(BaseModel):
    message_id: str


@router.get("")
async def list_sessions():
    """历史会话列表（最近 50 条）"""
    return await SessionService.list_sessions()


@router.get("/{session_id}")
async def get_session(session_id: str):
    """会话详情 + 全部消息记录"""
    result = await SessionService.get_session_with_messages(session_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return result


@router.patch("/{session_id}/context")
async def set_context_mode(session_id: str, body: ContextModeRequest):
    """切换会话的上下文回放方式：chat 可见对话，full 完整轨迹。"""
    if body.mode not in ("chat", "full"):
        raise HTTPException(status_code=400, detail="mode 只能是 chat 或 full")
    updated = await SessionService.set_context_mode(session_id, body.mode)
    if not updated:
        raise HTTPException(status_code=404, detail="Session not found")
    return {"success": True, "context_mode": body.mode}


@router.patch("/{session_id}/collaboration-mode")
async def set_collaboration_mode(session_id: str, body: CollaborationModeRequest):
    """切换会话协作模式：agent 执行，plan 规划。"""
    if body.mode not in ("agent", "plan"):
        raise HTTPException(status_code=400, detail="mode 只能是 agent 或 plan")
    updated = await SessionService.set_collaboration_mode(session_id, body.mode)
    if not updated:
        raise HTTPException(status_code=404, detail="Session not found")
    return {"success": True, "collaboration_mode": body.mode}


async def _get_plan_payload(session_id: str) -> dict:
    """Return the normalized latest plan view for single and group sessions."""
    from ..storage import SqliteStorage

    detail = await SessionService.get_session_with_messages(session_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Session not found")
    storage = SqliteStorage()
    plan = await storage.get_plan_view(session_id)
    if plan:
        return plan
    session = detail["session"]
    if session.get("conversation_type") == "group":
        recovered = await storage.find_legacy_group_plan_research(session_id)
        if recovered:
            return {
                "plan": None,
                "steps": [],
                "tasks": [],
                "draft": {
                    "id": "legacy",
                    "status": "retry_pending",
                    "error_code": "legacy_reconstructed",
                    "error_message": "已从历史执行消息恢复调研结果，可只重试计划生成。",
                },
            }
    return {"plan": None, "steps": [], "tasks": [], "draft": None}


@router.get("/{session_id}/plan")
async def get_plan(session_id: str):
    """Return the latest versioned plan for a single or group session."""
    return await _get_plan_payload(session_id)


@router.get("/{session_id}/group-plan")
async def get_group_plan(session_id: str):
    """Backward-compatible alias for the unified plan endpoint."""
    return await _get_plan_payload(session_id)


@router.post("/{session_id}/group-plan/retry")
async def retry_group_plan(session_id: str):
    """Compile a plan again from persisted research without rerunning members."""
    from ..storage import SqliteStorage
    from .chat import _start_group_chat

    detail = await SessionService.get_session_with_messages(session_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Session not found")
    session = detail["session"]
    if session.get("conversation_type") != "group" or not session.get("group_id"):
        raise HTTPException(status_code=400, detail="该会话不是群聊")
    storage = SqliteStorage()
    running_task = await storage.get_session_running_task(session_id)
    if running_task:
        raise HTTPException(status_code=409, detail="该会话有正在运行的任务")

    draft = await storage.get_latest_group_plan_draft(session_id)
    if not draft:
        recovered = await storage.find_legacy_group_plan_research(session_id)
        if not recovered:
            raise HTTPException(status_code=400, detail="没有可重试的群计划调研草稿")
        draft = await storage.create_group_plan_draft(
            session_id=session_id,
            source_task_id=recovered["source_task_id"],
            source_user_message_id=recovered["source_user_message_id"],
            research_outputs=recovered["research_outputs"],
        )
        await storage.update_group_plan_draft(
            draft["id"], "retry_pending",
            error_code="legacy_reconstructed",
            error_message="从历史执行消息恢复调研草稿",
        )
    if draft.get("status") == "completed":
        raise HTTPException(status_code=409, detail="该草稿已经生成计划")
    if draft.get("status") != "retry_pending":
        raise HTTPException(status_code=409, detail="群计划草稿当前不可重试")
    claimed = await storage.claim_group_plan_draft_for_compile(draft["id"])
    if not claimed:
        raise HTTPException(status_code=409, detail="群计划草稿状态已变化")

    source = (
        await storage.get_message(claimed.get("source_user_message_id") or "")
        if claimed.get("source_user_message_id")
        else None
    )
    message = str((source or {}).get("content") or "重试生成群计划")
    try:
        result = await _start_group_chat(
            group_id=session["group_id"],
            session_id=session_id,
            message=message,
            context_mode=session.get("context_mode"),
            uploaded_path=None,
            collaboration_mode="plan",
            plan_draft_id=claimed["id"],
        )
    except Exception as exc:
        await storage.update_group_plan_draft(
            claimed["id"], "retry_pending",
            error_code="retry_start_failed",
            error_message=str(exc),
        )
        raise
    result["draft_id"] = claimed["id"]
    return result


@router.post("/{session_id}/approve-plan")
async def approve_plan(session_id: str, body: ApprovePlanRequest):
    """批准一个明确版本的计划：切回执行模式，并读取不可变快照执行。"""
    from ...agent.tools.propose_plan import approve_plan_message
    from ...agent import AgentRunner
    from ..config_factory import load_agent_run_config
    from ..storage import SqliteStorage
    from .chat import _start_background_task

    detail = await SessionService.get_session_with_messages(session_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Session not found")

    session = detail["session"]
    plan_id = str(body.plan_id or "").strip()
    if not plan_id:
        raise HTTPException(status_code=400, detail="plan_id 不能为空")

    if session.get("conversation_type") == "group":
        from .chat import _start_group_chat

        storage = SqliteStorage()
        running_task = await storage.get_session_running_task(session_id)
        if running_task:
            raise HTTPException(status_code=409, detail="该会话有正在运行的任务，无法批准计划")
        claimed = await storage.claim_plan_for_execution(plan_id, session_id)
        if not claimed:
            raise HTTPException(status_code=409, detail="计划已更新或不可批准，请刷新后重试")
        group_id = session.get("group_id")
        if not group_id:
            await storage.update_group_plan_status(
                plan_id, "interrupted", finished=True
            )
            raise HTTPException(status_code=400, detail="群聊会话缺少 group_id")
        message = approve_plan_message(claimed)
        try:
            result = await _start_group_chat(
                group_id=group_id,
                session_id=session_id,
                message=message,
                context_mode=session.get("context_mode"),
                uploaded_path=None,
                collaboration_mode="agent",
                approved_plan_id=plan_id,
            )
        except Exception:
            await storage.update_group_plan_status(
                plan_id, "interrupted", finished=True
            )
            raise
        result["message"] = message
        result["plan_id"] = plan_id
        return result

    storage = SqliteStorage()
    running_task = await storage.get_session_running_task(session_id)
    if running_task:
        raise HTTPException(status_code=409, detail="该会话有正在运行的任务，无法批准计划")
    claimed = await storage.claim_plan_for_execution(plan_id, session_id)
    if not claimed:
        raise HTTPException(status_code=409, detail="计划已更新或不可批准，请刷新后重试")
    try:
        if not str(claimed.get("markdown_text") or "").strip():
            raise HTTPException(status_code=409, detail="计划快照缺失，请重新生成计划")
        updated = await SessionService.set_collaboration_mode(session_id, "agent")
        if not updated:
            raise HTTPException(status_code=404, detail="Session not found")
        message = approve_plan_message(claimed)
        agent_id = session.get("agent_id")
        config = await load_agent_run_config(agent_id)
        runner = AgentRunner(storage=storage)
        task_id, session_id = await runner.start(
            session_id=session_id,
            config=config,
            message=message,
            collaboration_mode="agent",
            approved_plan=claimed,
        )
        result = await _start_background_task(runner, task_id, config, session_id)
    except Exception:
        await storage.update_plan_status(plan_id, "interrupted", finished=True)
        raise
    result["message"] = message
    result["plan_id"] = plan_id
    return result


@router.post("/{session_id}/title")
async def generate_session_title(session_id: str):
    """根据本 session 的用户消息生成标题并写入数据库。

    是否调用由前端根据用户消息条数决定；后端只读消息、生成、写回。
    """
    try:
        title = await SessionService.generate_title(session_id)
    except LookupError:
        raise HTTPException(status_code=404, detail="Session not found")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception:
        _log.exception("generate session title failed: %s", session_id)
        raise HTTPException(status_code=502, detail="标题生成失败")
    return {"title": title}


@router.post("/{session_id}/fork")
async def fork_session(session_id: str, body: ForkRequest):
    """在指定消息处分叉：复制该节点及之前的消息到新会话。"""
    message_id = (body.message_id or "").strip()
    if not message_id:
        raise HTTPException(status_code=400, detail="message_id 不能为空")
    try:
        new_id = await SessionService.fork_session_at_message(session_id, message_id)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    return {"session_id": new_id}


@router.delete("/{session_id}")
async def delete_session(session_id: str):
    """删除会话及其关联消息"""
    await SessionService.delete_session(session_id)
    return {"success": True}
