"""聊天 API — HTTP 请求解析 + SSE 流式响应。

Agent 逻辑全部委托给 AgentRunner，本层只处理 HTTP 层面的事务。
任务执行通过 TaskManager 在后台独立运行，与 SSE 连接解耦。
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from types import SimpleNamespace

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ...agent import AgentRunner
from ...agent.group import GroupAgentRunner
from ...agent.group.capabilities import build_member_capability_profile
from ...agent.registry_container import AgentRegistry
from ...agent.skills.loader import get_skill
from ...config import ROOT_DIR
from ..config_factory import get_provider, load_agent_run_config
from ..services.group_service import GroupService
from ..storage import SqliteStorage
from ..task_manager import task_manager
from ..utils.file_parser import (
    ALLOWED_EXTS,
    build_user_message,
    normalize_name,
    timestamped_filename,
)

router = APIRouter(prefix="/api/chat", tags=["chat"])

def _normalize_context_mode(value: str | None) -> str | None:
    if not value:
        return None
    mode = str(value).strip().lower()
    return mode if mode in ("chat", "full") else None


def _normalize_collaboration_mode(value: str | None) -> str | None:
    if not value:
        return None
    mode = str(value).strip().lower()
    return mode if mode in ("agent", "plan") else None


def _normalize_mention_ids(value) -> list[str]:
    """把前端的 @ 提及值规范成字符串列表：去空白、去空串、按出现顺序去重。"""
    if value is None:
        return []
    if isinstance(value, str):
        raw = [value]
    elif isinstance(value, (list, tuple)):
        raw = list(value)
    else:
        return []
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        text = item.strip()
        if text and text not in out:
            out.append(text)
    return out


def _parse_mention_form_value(value) -> list[str]:
    """multipart 里的 mention_agent_ids 可能是 JSON 数组字符串，也可能是逗号分隔。"""
    if value is None:
        return []
    text = str(value).strip()
    if not text:
        return []
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError, json.JSONDecodeError):
        parsed = text.split(",")
    if isinstance(parsed, str):
        parsed = [parsed]
    if not isinstance(parsed, list):
        parsed = text.split(",")
    return _normalize_mention_ids(parsed)


MAX_UPLOAD_BYTES = 100 * 1024 * 1024
UPLOADS_DIR = ROOT_DIR / "data" / "uploads"


class ChatRequest(BaseModel):
    session_id: str | None = None
    message: str
    agent_id: str | None = None
    group_id: str | None = None
    model_id: str | None = None
    context_mode: str | None = None
    collaboration_mode: str | None = None
    mention_agent_ids: list[str] = Field(default_factory=list)
    think_mode: bool | None = None


class RetryRequest(BaseModel):
    session_id: str
    model_id: str | None = None
    think_mode: bool | None = None


class EditRequest(BaseModel):
    session_id: str
    message_id: str
    message: str
    model_id: str | None = None
    think_mode: bool | None = None


def _parse_think_mode(value) -> bool | None:
    """解析 think_mode：缺失返回 None；兼容 bool / 字符串。"""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    return None


def _apply_think_mode_override(config, think_mode: bool | None) -> None:
    """仅当模型支持 Think Mode 时允许请求覆盖默认开关。"""
    if think_mode is None:
        return
    if getattr(config, "supports_thinking", False):
        config.think_mode = bool(think_mode)


# ── 请求解析（HTTP 层专属）────────────────────────────────────────────


async def _parse_request_payload(
    request: Request,
) -> tuple[
    str | None, str, str | None, str | None,
    str | None, str | None, str | None, str | None,
    list[str], bool | None,
]:
    """解析请求体：支持 JSON 和 multipart/form-data（带文件上传）。

    返回: session_id, message, agent_id, uploaded_path, model_id,
          context_mode, collaboration_mode, group_id, mention_agent_ids,
          think_mode
    uploaded_path 为相对项目根的路径（正斜杠），如 data/uploads/xxx.pdf。
    """
    content_type = request.headers.get("content-type", "")

    if "application/json" in content_type:
        body = ChatRequest.model_validate(await request.json())
        model_id = (body.model_id or "").strip() or None
        group_id = (body.group_id or "").strip() or None
        return (
            body.session_id, body.message, body.agent_id, None, model_id,
            _normalize_context_mode(body.context_mode),
            _normalize_collaboration_mode(body.collaboration_mode),
            group_id,
            _normalize_mention_ids(body.mention_agent_ids),
            body.think_mode,
        )

    if "multipart/form-data" in content_type:
        form = await request.form()
        session_id = (form.get("session_id") or "").strip() or None
        message = str(form.get("message") or "").strip()
        agent_id = (form.get("agent_id") or "").strip() or None
        model_id = (form.get("model_id") or "").strip() or None
        context_mode = _normalize_context_mode(str(form.get("context_mode") or ""))
        collaboration_mode = _normalize_collaboration_mode(str(form.get("collaboration_mode") or ""))
        group_id = (form.get("group_id") or "").strip() or None
        mention_agent_ids = _parse_mention_form_value(form.get("mention_agent_ids"))
        think_mode = _parse_think_mode(form.get("think_mode"))
        upload = form.get("file")

        filename_attr = getattr(upload, "filename", None)
        if not upload or not filename_attr:
            return (
                session_id, message, agent_id, None, model_id,
                context_mode, collaboration_mode, group_id, mention_agent_ids,
                think_mode,
            )

        filename = normalize_name(str(filename_attr))
        ext = Path(filename).suffix.lower()
        if ext not in ALLOWED_EXTS:
            raise HTTPException(status_code=400, detail=f"不支持的文件类型: {ext or 'unknown'}")

        content = await upload.read()
        if len(content) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=400, detail="文件过大，最大支持 100MB")

        saved_name = timestamped_filename(filename)
        UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
        dest = UPLOADS_DIR / saved_name
        dest.write_bytes(content)

        uploaded_path = f"data/uploads/{saved_name}"
        return (
            session_id, message, agent_id, uploaded_path, model_id,
            context_mode, collaboration_mode, group_id, mention_agent_ids,
            think_mode,
        )

    raise HTTPException(status_code=415, detail="仅支持 application/json 或 multipart/form-data")


async def _load_group_members(group: dict, storage: SqliteStorage) -> list[dict]:
    """加载群成员：运行配置 + 展示信息（名称/头像/描述）。"""
    members: list[dict] = []
    registry = AgentRegistry()
    registry.bootstrap_default_tools()
    tool_descriptions: dict[str, str] = {}
    tool_capabilities: dict[str, tuple[str, ...]] = {}
    for info in registry.get_all_tool_infos():
        tool_descriptions[info["name"]] = info.get("description") or ""
        tool_capabilities[info["name"]] = tuple(info.get("capability_tags") or ())
    for member_id in group.get("member_agent_ids") or []:
        row = await storage.get_agent_config(member_id)
        if not row:
            continue
        try:
            config = await load_agent_run_config(member_id)
        except Exception:  # noqa: BLE001
            continue
        members.append({
            "id": member_id,
            "name": row.get("name") or getattr(config, "agent_name", member_id),
            "avatar": row.get("avatar") or "",
            # 主持人把描述拼成单行成员目录，多行描述需压成一行
            "description": " ".join((row.get("description") or "").split()),
            "config": config,
        })
        skill_descriptions = {}
        skill_capabilities = {}
        for skill_name in getattr(config, "skills", ()) or ():
            skill = get_skill(str(skill_name))
            if skill is not None:
                skill_descriptions[str(skill_name)] = skill.description
                skill_capabilities[str(skill_name)] = tuple(
                    getattr(skill, "capability_tags", ()) or ()
                )
        members[-1]["capability_profile"] = build_member_capability_profile(
            members[-1],
            tool_descriptions=tool_descriptions,
            tool_capabilities=tool_capabilities,
            skill_descriptions=skill_descriptions,
            skill_capabilities=skill_capabilities,
        )
    return members


def _resolve_group_mention_ids(values, members: list[dict]) -> list[str]:
    """把 @ 提及值（agent_id 或成员名称）解析成本群成员 id 列表。

    非本群成员一律丢弃；顺序按成员在群内的定义顺序，避免前端顺序影响派发顺序。
    """
    if not values or not members:
        return []
    wanted: set[str] = set()
    for raw in values:
        text = str(raw or "").strip()
        if text:
            wanted.add(text)
    if not wanted:
        return []
    resolved: list[str] = []
    for member in members:
        member_id = str(member.get("id") or "")
        if not member_id:
            continue
        keys = {member_id, str(member.get("name") or "").strip()}
        if keys & wanted:
            resolved.append(member_id)
    return resolved


async def _start_group_chat(
    *,
    group_id: str,
    session_id: str | None,
    message: str,
    context_mode: str | None,
    uploaded_path: str | None,
    mention_agent_ids: list[str] | None = None,
    collaboration_mode: str | None = None,
    approved_plan_id: str | None = None,
    plan_draft_id: str | None = None,
) -> dict[str, str]:
    """群聊分支：加载群定义与成员，交由 GroupAgentRunner 驱动。"""
    group = await GroupService.get_group(group_id)
    if not group:
        raise HTTPException(status_code=404, detail="群聊不存在")

    storage = SqliteStorage()
    members = await _load_group_members(group, storage)
    if not members:
        raise HTTPException(status_code=400, detail="群聊未配置有效成员")

    # @ 指定成员：只保留本群成员的 id（值可能是 id 或名称），顺序按成员列表
    direct_member_ids = _resolve_group_mention_ids(mention_agent_ids, members)

    try:
        host_provider = await get_provider(group.get("host_model_id") or None)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"群聊主持人模型不可用：{exc}") from exc
    runner = GroupAgentRunner(
        storage=storage,
        group=group,
        host_provider=host_provider,
        members=members,
        host_model_name=getattr(host_provider, "model", ""),
    )
    task_id, session_id = await runner.start(
        session_id=session_id or str(uuid.uuid4()),
        message=message,
        context_mode=context_mode,
        collaboration_mode=collaboration_mode,
        mention_agent_ids=direct_member_ids,
        approved_plan_id=approved_plan_id,
        plan_draft_id=plan_draft_id,
    )
    config = SimpleNamespace(agent_name=group.get("name") or "群聊", agent_id=None)
    return await _start_background_task(
        runner, task_id, config, session_id, uploaded_path=uploaded_path
    )


async def _start_background_task(
    runner: AgentRunner,
    task_id: str,
    config,
    session_id: str,
    *,
    uploaded_path: str | None = None,
) -> dict[str, str]:
    """统一注册后台任务并返回标准响应体。"""
    engine = AgentRunner.get_engine(task_id)
    await task_manager.start_task(task_id, engine, runner, config, session_id)
    result: dict[str, str] = {"task_id": task_id, "session_id": session_id}
    message_id = runner.turn_user_message_id()
    if message_id:
        result["message_id"] = message_id
    if uploaded_path:
        result["uploaded_path"] = uploaded_path
    return result


# ── 端点 ─────────────────────────────────────────────────────────────


@router.post("")
async def start_chat(request: Request):
    """发起对话：解析请求，加载配置，创建引擎并在后台启动任务。"""
    (
        session_id, message, agent_id, uploaded_path, model_id,
        context_mode, collaboration_mode, group_id, mention_agent_ids,
        think_mode,
    ) = await _parse_request_payload(request)
    final_message = build_user_message(message, uploaded_path)
    if not final_message.strip():
        raise HTTPException(status_code=400, detail="消息和文件不能同时为空")

    # 群聊分支：主持人路由 + 成员串行发言（@ 指定成员时跳过主持人路由）
    if group_id:
        return await _start_group_chat(
            group_id=group_id,
            session_id=session_id,
            message=final_message,
            context_mode=context_mode,
            uploaded_path=uploaded_path,
            mention_agent_ids=mention_agent_ids,
            collaboration_mode=collaboration_mode,
        )

    config = await load_agent_run_config(agent_id, model_id=model_id)
    _apply_think_mode_override(config, think_mode)
    runner = AgentRunner(storage=SqliteStorage())
    task_id, session_id = await runner.start(
        session_id=session_id or str(uuid.uuid4()),
        config=config,
        message=final_message,
        context_mode=context_mode,
        collaboration_mode=collaboration_mode,
    )
    return await _start_background_task(
        runner, task_id, config, session_id, uploaded_path=uploaded_path
    )


@router.get("/{task_id}/stream")
async def stream_chat(task_id: str):
    """SSE 流式端点：订阅 TaskManager 事件，支持断开重连回放。"""
    async def event_stream():
        async for event in task_manager.stream_events(task_id):
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/{task_id}/interrupt")
async def interrupt_chat(task_id: str):
    ok = AgentRunner.interrupt(task_id)
    return {"success": ok}


@router.post("/retry")
async def retry_chat(body: RetryRequest):
    """重试对话：复用同一 session，重新创建引擎执行。"""
    session_id = body.session_id
    storage = SqliteStorage()

    # 检查是否有正在运行的任务
    running_task = await storage.get_session_running_task(session_id)
    if running_task:
        raise HTTPException(status_code=409, detail="该会话有正在运行的任务，无法重试")

    conv = await storage.get_session_conversation(session_id)
    if conv.get("conversation_type") == "group":
        raise HTTPException(status_code=400, detail="群聊会话暂不支持重试，请继续对话")

    # 加载会话的 agent 配置（可带会话级 model 覆盖）
    agent_id = await storage.get_session_agent_id(session_id)
    model_id = (body.model_id or "").strip() or None
    config = await load_agent_run_config(agent_id, model_id=model_id)
    _apply_think_mode_override(config, body.think_mode)

    runner = AgentRunner(storage=storage)
    task_id, session_id = await runner.setup(session_id, config)
    return await _start_background_task(runner, task_id, config, session_id)


@router.post("/edit")
async def edit_chat(body: EditRequest):
    """编辑用户消息并时间倒流：截断后续记录后按新内容重跑。"""
    session_id = body.session_id
    message_id = (body.message_id or "").strip()
    message = (body.message or "").strip()
    if not message_id:
        raise HTTPException(status_code=400, detail="message_id 不能为空")
    if not message:
        raise HTTPException(status_code=400, detail="消息内容不能为空")

    storage = SqliteStorage()
    running_task = await storage.get_session_running_task(session_id)
    if running_task:
        raise HTTPException(status_code=409, detail="该会话有正在运行的任务，无法编辑")

    conv = await storage.get_session_conversation(session_id)
    if conv.get("conversation_type") == "group":
        raise HTTPException(status_code=400, detail="群聊会话暂不支持编辑重跑")

    try:
        await storage.rewind_and_update_user_message(session_id, message_id, message)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e

    agent_id = await storage.get_session_agent_id(session_id)
    model_id = (body.model_id or "").strip() or None
    config = await load_agent_run_config(agent_id, model_id=model_id)
    _apply_think_mode_override(config, body.think_mode)

    runner = AgentRunner(storage=storage)
    task_id, session_id = await runner.setup(session_id, config)
    return await _start_background_task(runner, task_id, config, session_id)


@router.get("/{task_id}/status")
async def task_status(task_id: str):
    """查询任务运行状态。"""
    running = task_manager.is_running(task_id)
    session_id = task_manager.get_session_id(task_id)
    return {
        "running": running,
        "done": not running,
        "session_id": session_id,
    }
