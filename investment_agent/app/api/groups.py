"""群聊（多 Agent）定义 API 路由 — 薄层，委托 GroupService 处理业务逻辑。"""

from typing import Literal

from fastapi import APIRouter, File, HTTPException, UploadFile
from pydantic import BaseModel, Field

from ..services.group_service import GroupService

router = APIRouter(prefix="/api/groups", tags=["groups"])


class GroupEntry(BaseModel):
    name: str
    description: str = ""
    host_name: str = "主持人"
    host_model_id: str = ""
    host_prompt: str = ""
    host_loop_mode: Literal["simple", "react"] = "simple"
    host_max_steps: int = Field(default=8, ge=1, le=30)
    avatar: str = ""
    member_agent_ids: list[str] = Field(default_factory=list)
    summarize: bool = False
    max_turns: int = 5
    max_rounds: int = 3
    max_members_per_round: int = 3
    route_score_threshold: float = 0.6
    show_in_composer: bool = False
    composer_sort: int = 0


@router.get("")
async def list_groups():
    return await GroupService.list_groups()


@router.post("")
async def create_group(body: GroupEntry):
    group_id = await GroupService.create_group(
        name=body.name,
        description=body.description,
        host_name=body.host_name,
        host_model_id=body.host_model_id,
        host_prompt=body.host_prompt,
        host_loop_mode=body.host_loop_mode,
        host_max_steps=body.host_max_steps,
        member_agent_ids=body.member_agent_ids,
        summarize=body.summarize,
        max_turns=body.max_turns,
        max_rounds=body.max_rounds,
        max_members_per_round=body.max_members_per_round,
        route_score_threshold=body.route_score_threshold,
        show_in_composer=body.show_in_composer,
        composer_sort=body.composer_sort,
        avatar=body.avatar,
    )
    return {"id": group_id}


@router.get("/{group_id}")
async def get_group(group_id: str):
    group = await GroupService.get_group(group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    return group


@router.put("/{group_id}")
async def update_group(group_id: str, body: GroupEntry):
    ok = await GroupService.update_group(
        group_id=group_id,
        name=body.name,
        description=body.description,
        host_name=body.host_name,
        host_model_id=body.host_model_id,
        host_prompt=body.host_prompt,
        host_loop_mode=body.host_loop_mode,
        host_max_steps=body.host_max_steps,
        member_agent_ids=body.member_agent_ids,
        summarize=body.summarize,
        max_turns=body.max_turns,
        max_rounds=body.max_rounds,
        max_members_per_round=body.max_members_per_round,
        route_score_threshold=body.route_score_threshold,
        show_in_composer=body.show_in_composer,
        composer_sort=body.composer_sort,
        avatar=body.avatar,
    )
    if not ok:
        raise HTTPException(status_code=404, detail="Group not found")
    return {"success": True}


@router.post("/{group_id}/avatar")
async def upload_group_avatar(group_id: str, file: UploadFile = File(...)):
    content = await file.read()
    try:
        rel = await GroupService.save_avatar(group_id, file.filename or "", content)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if rel is None:
        raise HTTPException(status_code=404, detail="Group not found")
    return {"avatar": rel}


@router.delete("/{group_id}")
async def delete_group(group_id: str):
    used = await GroupService.find_sessions_using(group_id)
    if used:
        raise HTTPException(status_code=409, detail=f"该群聊已被 {used} 个会话引用，无法删除")
    await GroupService.delete_group(group_id)
    return {"success": True}
