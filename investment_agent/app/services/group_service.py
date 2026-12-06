"""群聊（多 Agent）定义服务层 — CRUD。

主持人内嵌配置（model / 提示词），成员引用已有 Agent（agents 表）。
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from ...config import ROOT_DIR
from ..db import get_db

AVATARS_DIR = ROOT_DIR / "data" / "avatars"
ALLOWED_AVATAR_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
MAX_AVATAR_BYTES = 2 * 1024 * 1024
_GROUP_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
# 群聊头像加前缀，避免与同目录下的 Agent 头像（avatars/{agent_id}{ext}）冲突
_GROUP_AVATAR_PREFIX = "group-"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _group_avatar_stem(group_id: str) -> str:
    return f"{_GROUP_AVATAR_PREFIX}{group_id}"


def _remove_avatar_files(group_id: str, keep_ext: str | None = None) -> None:
    """删除该群聊的头像文件。keep_ext 指定要保留的扩展名。"""
    if not _GROUP_ID_RE.fullmatch(group_id or ""):
        return
    stem = _group_avatar_stem(group_id)
    for ext in ALLOWED_AVATAR_EXTS:
        if keep_ext and ext == keep_ext:
            continue
        path = AVATARS_DIR / f"{stem}{ext}"
        try:
            if path.is_file():
                path.unlink()
        except OSError:
            continue


def _normalize_avatar(group_id: str, avatar: str | None) -> str:
    """只接受 avatars/group-{group_id}{ext}，其余一律视为未设置。"""
    raw = (avatar or "").strip().replace("\\", "/")
    if not raw or not _GROUP_ID_RE.fullmatch(group_id or ""):
        return ""
    stem = _group_avatar_stem(group_id)
    for ext in ALLOWED_AVATAR_EXTS:
        if raw == f"avatars/{stem}{ext}":
            return raw
    return ""


def _looks_like_image(content: bytes, ext: str) -> bool:
    if ext == ".png":
        return content.startswith(b"\x89PNG\r\n\x1a\n")
    if ext in {".jpg", ".jpeg"}:
        return content.startswith(b"\xff\xd8\xff")
    if ext == ".gif":
        return content.startswith((b"GIF87a", b"GIF89a"))
    if ext == ".webp":
        return len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP"
    return False


def _parse_json_list(raw) -> list:
    if raw is None:
        return []
    if isinstance(raw, list):
        return raw
    try:
        value = json.loads(raw)
        return value if isinstance(value, list) else []
    except (TypeError, json.JSONDecodeError):
        return []


def _positive_int(value, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


_DEFAULT_ROUTE_SCORE_THRESHOLD = 0.6


def _clamp_threshold(value, default: float = _DEFAULT_ROUTE_SCORE_THRESHOLD) -> float:
    """把路由匹配阈值规范到 [0, 1]，非法值回落到默认值。"""
    if value is None or value == "":
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if parsed != parsed:  # NaN
        return default
    return min(1.0, max(0.0, parsed))


def _normalize_host_max_steps(value) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return 8
    return min(30, max(1, parsed))


def _row_to_dict(row) -> dict:
    d = dict(row)
    d["member_agent_ids"] = _parse_json_list(d.get("member_agent_ids"))
    d["host_name"] = d.get("host_name") or "主持人"
    d["host_model_id"] = d.get("host_model_id") or ""
    d["host_prompt"] = d.get("host_prompt") or ""
    d["host_loop_mode"] = (
        d.get("host_loop_mode")
        if d.get("host_loop_mode") in ("simple", "react")
        else "simple"
    )
    d["host_max_steps"] = _normalize_host_max_steps(d.get("host_max_steps"))
    d["avatar"] = d.get("avatar") or ""
    d["summarize"] = bool(d.get("summarize"))
    d["show_in_composer"] = bool(d.get("show_in_composer"))
    try:
        d["composer_sort"] = int(d.get("composer_sort") or 0)
    except (TypeError, ValueError):
        d["composer_sort"] = 0
    try:
        d["max_rounds"] = int(d.get("max_rounds") or 3)
    except (TypeError, ValueError):
        d["max_rounds"] = 3
    try:
        d["max_members_per_round"] = int(d.get("max_members_per_round") or 3)
    except (TypeError, ValueError):
        d["max_members_per_round"] = 3
    d["route_score_threshold"] = _clamp_threshold(d.get("route_score_threshold"))
    try:
        d["max_turns"] = int(d.get("max_turns") or 5)
    except (TypeError, ValueError):
        d["max_turns"] = 5
    return d


class GroupService:
    """群聊定义 CRUD。"""

    @staticmethod
    async def list_groups() -> list[dict]:
        async with get_db() as db:
            cursor = await db.execute(
                "SELECT * FROM groups ORDER BY created_at"
            )
            rows = await cursor.fetchall()
        return [_row_to_dict(r) for r in rows]

    @staticmethod
    async def get_group(group_id: str) -> dict | None:
        async with get_db() as db:
            cursor = await db.execute(
                "SELECT * FROM groups WHERE id = ?", (group_id,)
            )
            row = await cursor.fetchone()
        return _row_to_dict(row) if row else None

    @staticmethod
    async def create_group(
        name: str,
        description: str = "",
        host_name: str = "主持人",
        host_model_id: str = "",
        host_prompt: str = "",
        host_loop_mode: str = "simple",
        host_max_steps: int = 8,
        member_agent_ids: list[str] | None = None,
        summarize: bool = False,
        max_turns: int = 5,
        max_rounds: int = 3,
        max_members_per_round: int = 3,
        route_score_threshold: float = _DEFAULT_ROUTE_SCORE_THRESHOLD,
        show_in_composer: bool = False,
        composer_sort: int = 0,
        avatar: str = "",
    ) -> str:
        group_id = str(uuid.uuid4())[:8]
        now = _now()
        stored_avatar = _normalize_avatar(group_id, avatar)
        async with get_db() as db:
            await db.execute(
                "INSERT INTO groups (id, name, description, host_name, host_model_id, "
                "host_prompt, host_loop_mode, host_max_steps, avatar, member_agent_ids, summarize, max_turns, "
                "max_rounds, max_members_per_round, route_score_threshold, "
                "show_in_composer, composer_sort, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    group_id,
                    name,
                    description or "",
                    host_name or "主持人",
                    host_model_id or "",
                    host_prompt or "",
                    host_loop_mode if host_loop_mode in ("simple", "react") else "simple",
                    _normalize_host_max_steps(host_max_steps),
                    stored_avatar or None,
                    json.dumps(member_agent_ids or [], ensure_ascii=False),
                    1 if summarize else 0,
                    int(max_turns or 5),
                    _positive_int(max_rounds, 3),
                    _positive_int(max_members_per_round, 3),
                    _clamp_threshold(route_score_threshold),
                    1 if show_in_composer else 0,
                    int(composer_sort or 0),
                    now,
                    now,
                ),
            )
            await db.commit()
        return group_id

    @staticmethod
    async def update_group(
        group_id: str,
        name: str,
        description: str = "",
        host_name: str = "主持人",
        host_model_id: str = "",
        host_prompt: str = "",
        host_loop_mode: str = "simple",
        host_max_steps: int = 8,
        member_agent_ids: list[str] | None = None,
        summarize: bool = False,
        max_turns: int = 5,
        max_rounds: int = 3,
        max_members_per_round: int = 3,
        route_score_threshold: float = _DEFAULT_ROUTE_SCORE_THRESHOLD,
        show_in_composer: bool = False,
        composer_sort: int = 0,
        avatar: str = "",
    ) -> bool:
        now = _now()
        stored_avatar = _normalize_avatar(group_id, avatar)
        async with get_db() as db:
            cursor = await db.execute(
                "SELECT id FROM groups WHERE id = ?", (group_id,)
            )
            if not await cursor.fetchone():
                return False
            await db.execute(
                "UPDATE groups SET name=?, description=?, host_name=?, host_model_id=?, "
                "host_prompt=?, host_loop_mode=?, host_max_steps=?, avatar=?, "
                "member_agent_ids=?, summarize=?, "
                "max_turns=?, max_rounds=?, max_members_per_round=?, route_score_threshold=?, "
                "show_in_composer=?, composer_sort=?, updated_at=? WHERE id=?",
                (
                    name,
                    description or "",
                    host_name or "主持人",
                    host_model_id or "",
                    host_prompt or "",
                    host_loop_mode if host_loop_mode in ("simple", "react") else "simple",
                    _normalize_host_max_steps(host_max_steps),
                    stored_avatar or None,
                    json.dumps(member_agent_ids or [], ensure_ascii=False),
                    1 if summarize else 0,
                    int(max_turns or 5),
                    _positive_int(max_rounds, 3),
                    _positive_int(max_members_per_round, 3),
                    _clamp_threshold(route_score_threshold),
                    1 if show_in_composer else 0,
                    int(composer_sort or 0),
                    now,
                    group_id,
                ),
            )
            await db.commit()
        keep_ext = Path(stored_avatar).suffix.lower() if stored_avatar else None
        _remove_avatar_files(group_id, keep_ext=keep_ext)
        return True

    @staticmethod
    async def save_avatar(group_id: str, filename: str, content: bytes) -> str | None:
        """写入群聊头像文件并更新 avatar 字段。群聊不存在时返回 None。"""
        if not _GROUP_ID_RE.fullmatch(group_id or ""):
            raise ValueError("无效的群聊 ID")
        ext = Path(filename or "").suffix.lower()
        if ext not in ALLOWED_AVATAR_EXTS:
            raise ValueError(f"不支持的文件类型: {ext or 'unknown'}")
        if len(content) > MAX_AVATAR_BYTES:
            raise ValueError("头像过大，最大支持 2MB")
        if not _looks_like_image(content, ext):
            raise ValueError("文件内容与扩展名不符")

        async with get_db() as db:
            cursor = await db.execute(
                "SELECT id FROM groups WHERE id = ?", (group_id,)
            )
            if not await cursor.fetchone():
                return None

        AVATARS_DIR.mkdir(parents=True, exist_ok=True)
        stem = _group_avatar_stem(group_id)
        dest = AVATARS_DIR / f"{stem}{ext}"
        dest.write_bytes(content)
        _remove_avatar_files(group_id, keep_ext=ext)

        rel = f"avatars/{stem}{ext}"
        async with get_db() as db:
            await db.execute(
                "UPDATE groups SET avatar=?, updated_at=? WHERE id=?",
                (rel, _now(), group_id),
            )
            await db.commit()
        return rel

    @staticmethod
    async def delete_group(group_id: str) -> None:
        async with get_db() as db:
            await db.execute("DELETE FROM groups WHERE id = ?", (group_id,))
            await db.commit()
        _remove_avatar_files(group_id)

    @staticmethod
    async def find_sessions_using(group_id: str) -> int:
        """统计仍引用该群的会话数（用于删除前校验）。"""
        async with get_db() as db:
            cursor = await db.execute(
                "SELECT COUNT(*) AS c FROM sessions WHERE group_id = ?",
                (group_id,),
            )
            row = await cursor.fetchone()
        return int(row["c"]) if row else 0
