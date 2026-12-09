import logging
import uuid
from datetime import datetime, timezone
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from ..db import get_db

router = APIRouter(prefix="/api/settings", tags=["settings"])
_log = logging.getLogger(__name__)


# ── 模型管理（CRUD + 默认值 + 连接测试）────────────────────────────────────

class ModelEntry(BaseModel):
    id: str = ""       # 为空则自动生成
    name: str
    type: str          # "anthropic" | "openai_compat" | "claude" | "deepseek" | "qwen"
    api_key: str = ""  # 更新时传 "***" 保留原值
    model: str
    base_url: str = ""
    input_price: float | None = None   # 每百万 token 输入价格（缓存未命中）
    output_price: float | None = None  # 每百万 token 输出价格
    currency: str = "USD"              # 计价币种 USD / CNY
    enable_cache: bool = True          # 是否启用Prompt缓存优化
    cache_read_price: float | None = None       # 每百万 token 缓存命中价格
    cache_creation_price: float | None = None   # 每百万 token 缓存写入价格
    supports_thinking: bool = False    # 是否支持 Think Mode（聊天页显示开关）
    enable_thinking: bool = True       # 支持时的默认开关
    reasoning_effort: str | None = None  # low / high / max，空则不传


@router.get("/models")
async def list_models():
    async with get_db() as db:
        cursor = await db.execute(
            "SELECT id, name, type, model, base_url, is_default, is_utility, "
            "input_price, output_price, currency, enable_cache, cache_read_price, "
            "cache_creation_price, supports_thinking, enable_thinking, reasoning_effort "
            "FROM models ORDER BY created_at"
        )
        rows = await cursor.fetchall()
    items = []
    for r in rows:
        item = dict(r)
        item["supports_thinking"] = bool(item.get("supports_thinking"))
        item["enable_thinking"] = bool(item.get("enable_thinking", 1))
        items.append(item)
    return {
        "default": next((r["id"] for r in rows if r["is_default"]), None),
        "utility": next((r["id"] for r in rows if r["is_utility"]), None),
        "list": items,
    }


@router.post("/models")
async def add_model(body: ModelEntry):
    """添加模型：第一个模型自动设为默认"""
    mid = body.id.strip() or str(uuid.uuid4())[:8]
    now = datetime.now(timezone.utc).isoformat()
    effort = (body.reasoning_effort or "").strip() or None
    async with get_db() as db:
        row = await db.execute("SELECT id FROM models WHERE id = ?", (mid,))
        if await row.fetchone():
            raise HTTPException(status_code=409, detail=f"Model id '{mid}' already exists.")
        # 首个模型自动成为默认模型，同时也是辅助模型
        count = await db.execute("SELECT COUNT(*) FROM models")
        is_first = (await count.fetchone())[0] == 0
        await db.execute(
            "INSERT INTO models (id, name, type, api_key, model, base_url, is_default, "
            "is_utility, input_price, output_price, currency, enable_cache, "
            "cache_read_price, cache_creation_price, supports_thinking, enable_thinking, "
            "reasoning_effort, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                mid, body.name, body.type, body.api_key, body.model, body.base_url,
                1 if is_first else 0, 1 if is_first else 0,
                body.input_price, body.output_price, body.currency, body.enable_cache,
                body.cache_read_price, body.cache_creation_price,
                1 if body.supports_thinking else 0,
                1 if body.enable_thinking else 0,
                effort, now,
            ),
        )
        await db.commit()
    return {"id": mid}


@router.put("/models/default")
async def set_default_model(body: dict):
    """设置默认模型：先将所有模型置为 0，再设置目标模型为 1"""
    model_id = body.get("model_id", "")
    async with get_db() as db:
        await db.execute("UPDATE models SET is_default = 0")
        await db.execute("UPDATE models SET is_default = 1 WHERE id = ?", (model_id,))
        await db.commit()
    return {"success": True}


@router.put("/models/utility")
async def set_utility_model(body: dict):
    """设置辅助模型：确认目标存在后，先全部置 0，再把目标置 1。"""
    model_id = body.get("model_id", "")
    async with get_db() as db:
        row = await db.execute("SELECT id FROM models WHERE id = ?", (model_id,))
        if not await row.fetchone():
            raise HTTPException(status_code=404, detail="Model not found")
        await db.execute("UPDATE models SET is_utility = 0")
        await db.execute("UPDATE models SET is_utility = 1 WHERE id = ?", (model_id,))
        await db.commit()
    return {"success": True}


@router.put("/models/{model_id}")
async def update_model(model_id: str, body: ModelEntry):
    """更新模型：API Key 传 "***" 时保留原值（前端脱敏回传）"""
    async with get_db() as db:
        row = await db.execute("SELECT api_key FROM models WHERE id = ?", (model_id,))
        existing = await row.fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Model not found")
        # 前端传来脱敏值 *** 表示不修改 Key
        api_key = existing["api_key"] if body.api_key == "***" else body.api_key
        effort = (body.reasoning_effort or "").strip() or None
        await db.execute(
            "UPDATE models SET name=?, type=?, api_key=?, model=?, base_url=?, "
            "input_price=?, output_price=?, currency=?, enable_cache=?, "
            "cache_read_price=?, cache_creation_price=?, supports_thinking=?, "
            "enable_thinking=?, reasoning_effort=? WHERE id=?",
            (
                body.name, body.type, api_key, body.model, body.base_url,
                body.input_price, body.output_price, body.currency, body.enable_cache,
                body.cache_read_price, body.cache_creation_price,
                1 if body.supports_thinking else 0,
                1 if body.enable_thinking else 0,
                effort, model_id,
            ),
        )
        await db.commit()
    return {"success": True}


@router.delete("/models/{model_id}")
async def delete_model(model_id: str):
    """删除模型：默认模型、辅助模型被删时，各自把剩余模型里最早的一条接上"""
    async with get_db() as db:
        row = await db.execute(
            "SELECT is_default, is_utility FROM models WHERE id = ?", (model_id,)
        )
        m = await row.fetchone()
        await db.execute("DELETE FROM models WHERE id = ?", (model_id,))
        # 删除默认模型时，将第一个剩余模型提升为默认
        if m and m["is_default"]:
            await db.execute(
                "UPDATE models SET is_default = 1 WHERE id = (SELECT id FROM models LIMIT 1)"
            )
        # 删除辅助模型时，将创建时间最早的剩余模型提升为辅助模型
        if m and m["is_utility"]:
            await db.execute(
                "UPDATE models SET is_utility = 1 WHERE id = "
                "(SELECT id FROM models ORDER BY created_at LIMIT 1)"
            )
        await db.commit()
    return {"success": True}


class TestModelRequest(BaseModel):
    model_id: str


def _collect_exception_chain(exc: Exception) -> list[Exception]:
    chain: list[Exception] = []
    seen: set[int] = set()
    current: Exception | None = exc
    while current and id(current) not in seen and len(chain) < 6:
        seen.add(id(current))
        chain.append(current)
        current = current.__cause__ or current.__context__
    return chain


def _build_test_model_error(exc: Exception) -> dict:
    chain = _collect_exception_chain(exc)
    root = chain[-1] if chain else exc

    parts: list[str] = []
    for item in chain:
        message = str(item).strip()
        parts.append(f"{item.__class__.__name__}: {message}" if message else item.__class__.__name__)

    text_blob = "\n".join(parts).lower()
    hint = "请检查 API Key、Base URL、模型名，以及当前网络连通性。"
    if any(key in text_blob for key in ["proxy", "socks", "tunnel", "connection refused"]):
        hint = "检测到代理/VPN 相关异常，请检查代理设置，或重启服务后再试。"
    elif any(key in text_blob for key in ["401", "403", "unauthorized", "authentication", "invalid api key"]):
        hint = "认证失败，请检查 API Key 是否正确、是否仍然有效，以及是否有对应模型权限。"
    elif any(key in text_blob for key in ["404", "model_not_found", "not found"]):
        hint = "接口或模型不存在，请检查 Base URL 是否正确，以及模型名是否与供应商文档一致。"
    elif any(key in text_blob for key in ["timeout", "timed out"]):
        hint = "请求超时，请检查网络连通性、代理/VPN 状态，或稍后重试。"

    return {
        "ok": False,
        "error": str(exc) or exc.__class__.__name__,
        "error_type": exc.__class__.__name__,
        "root_error": str(root) or root.__class__.__name__,
        "root_error_type": root.__class__.__name__,
        "detail": "\n".join(parts),
        "hint": hint,
    }


@router.post("/models/test")
async def test_model(body: TestModelRequest):
    """测试模型连接：发送一个简单请求验证 API Key 和 endpoint 是否可用"""
    try:
        from ..config_factory import get_provider
        provider = await get_provider(body.model_id)
        resp = await provider.chat(
            messages=[{"role": "user", "content": "reply with the single word: ok"}],
            max_tokens=10,
        )
        return {"ok": True, "response": resp.content}
    except Exception as e:
        _log.exception("Model connection test failed: %s", body.model_id)
        return _build_test_model_error(e)
