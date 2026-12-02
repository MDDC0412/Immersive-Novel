"""记账：每次真实调用写一条 `usage_events`。

三条口径（M5）：
1. **单价是调用当时的快照**。之后在界面上改价，不会篡改历史金额——否则「上月花了多少」
   每次刷新都可能变，这种账没法对。
2. **没填单价就记 0 并在 `note` 里写明「未配置单价」**。宁可显示「不知道」，
   也不假装免费（沿用 `services/cost.py` 的预估口径）。
3. `record_*` 会**立即 commit**：钱已经花出去了，后面的业务逻辑再失败也不能把账单回滚掉。

调用方只传用量（tokens / chars / 张数），单价与金额在这里算，避免各模块各写一套。
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Provider, UsageEvent

logger = logging.getLogger("novel.usage")

CURRENCY = "CNY"

# 每类能力的计价字段（元 / 单位）。和需求 §3.10 的计价表一一对应。
PRICING_KEYS: dict[str, tuple[str, ...]] = {
    "llm": ("input_per_1m", "output_per_1m"),
    "embed": ("per_1m_tokens",),
    "rerank": ("per_1k_requests",),
    "tts": ("per_1m_chars",),
    "image": ("per_image", "upscale_per_image"),
    "clone": ("per_clone",),
}


def pricing_of(provider: Provider | None) -> dict[str, Any]:
    """读供应商的 pricing_json；解析不了就当没填。"""
    if provider is None or not provider.pricing_json:
        return {}
    try:
        data = json.loads(provider.pricing_json)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def price(provider: Provider | None, key: str) -> float | None:
    """取单价；`None` 表示没填（与 0 元不同，调用方要在 note 里写明）。"""
    value = pricing_of(provider).get(key)
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return None


def _round(value: float) -> float:
    # 单条 TTS 常常不到 1 分钱，保留 6 位小数，避免全被舍成 0
    return round(value, 6)


def _provider_fields(provider: Provider | None) -> tuple[int | None, str]:
    if provider is None:
        return None, ""
    return provider.id, provider.model or ""


async def record(
    session: AsyncSession,
    *,
    kind: str,
    action: str,
    qty: float,
    unit: str,
    unit_price: float,
    cost: float,
    book_id: int | None = None,
    provider: Provider | None = None,
    model: str = "",
    ref_type: str = "",
    ref_id: int | None = None,
    note: str = "",
    currency: str = CURRENCY,
) -> UsageEvent:
    """写一条账单并立即落库。"""
    provider_id, provider_model = _provider_fields(provider)
    event = UsageEvent(
        book_id=book_id,
        kind=kind,
        action=action,
        provider_id=provider_id,
        model=model or provider_model,
        qty=float(qty),
        unit=unit,
        unit_price=_round(unit_price),
        cost=_round(max(0.0, cost)),
        currency=currency,
        ref_type=ref_type,
        ref_id=ref_id,
        note=note[:500],
    )
    session.add(event)
    await session.commit()
    return event


# --------------------------------------------------------------------------- #
# 各能力的便捷入口：算价 + 记账一次完成
# --------------------------------------------------------------------------- #
async def record_llm(
    session: AsyncSession,
    provider: Provider | None,
    *,
    action: str,
    tokens_in: int,
    tokens_out: int,
    book_id: int | None = None,
    ref_type: str = "",
    ref_id: int | None = None,
    note: str = "",
) -> UsageEvent:
    """LLM 一次调用。`action`: chat | summary | book_summary | rewrite | …"""
    price_in = price(provider, "input_per_1m")
    price_out = price(provider, "output_per_1m")
    cost = 0.0
    missing = price_in is None or price_out is None
    if not missing:
        cost = tokens_in / 1_000_000 * price_in + tokens_out / 1_000_000 * price_out
    qty = tokens_in + tokens_out
    details = f"in={tokens_in} out={tokens_out}"
    if missing:
        details += "（未配置单价，金额按 0 记）"
    return await record(
        session,
        kind="llm",
        action=action,
        qty=qty,
        unit="tokens",
        unit_price=(cost / qty) if qty else 0.0,
        cost=cost,
        book_id=book_id,
        provider=provider,
        ref_type=ref_type,
        ref_id=ref_id,
        note=f"{details} {note}".strip(),
    )


async def record_embed(
    session: AsyncSession,
    provider: Provider | None,
    *,
    tokens: int,
    action: str = "embed",
    book_id: int | None = None,
    ref_type: str = "",
    ref_id: int | None = None,
    note: str = "",
) -> UsageEvent:
    unit_price = price(provider, "per_1m_tokens")
    missing = unit_price is None
    cost = 0.0 if missing else tokens / 1_000_000 * unit_price
    detail = note or ""
    if missing:
        detail = f"{detail}（未配置单价，金额按 0 记）".strip()
    return await record(
        session,
        kind="embed",
        action=action,
        qty=tokens,
        unit="tokens",
        unit_price=0.0 if missing else unit_price,
        cost=cost,
        book_id=book_id,
        provider=provider,
        ref_type=ref_type,
        ref_id=ref_id,
        note=detail,
    )


async def record_rerank(
    session: AsyncSession,
    provider: Provider | None,
    *,
    requests: int = 1,
    action: str = "rerank",
    book_id: int | None = None,
    ref_type: str = "",
    ref_id: int | None = None,
    note: str = "",
) -> UsageEvent:
    per_1k = price(provider, "per_1k_requests")
    missing = per_1k is None
    unit_price = 0.0 if missing else per_1k / 1000
    cost = 0.0 if missing else unit_price * requests
    detail = note
    if missing:
        detail = f"{detail}（未配置单价，金额按 0 记）".strip()
    return await record(
        session,
        kind="rerank",
        action=action,
        qty=requests,
        unit="requests",
        unit_price=unit_price,
        cost=cost,
        book_id=book_id,
        provider=provider,
        ref_type=ref_type,
        ref_id=ref_id,
        note=detail,
    )


async def record_tts(
    session: AsyncSession,
    provider: Provider | None,
    *,
    chars: int,
    action: str = "tts",
    book_id: int | None = None,
    ref_type: str = "utterance",
    ref_id: int | None = None,
    note: str = "",
    free: bool = False,
) -> UsageEvent:
    """TTS 按字符计价。`free=True` 表示 Edge-TTS 这类免费兜底（金额恒为 0）。"""
    if free or provider is None:
        return await record(
            session,
            kind="tts",
            action=action,
            qty=chars,
            unit="chars",
            unit_price=0.0,
            cost=0.0,
            book_id=book_id,
            provider=provider,
            ref_type=ref_type,
            ref_id=ref_id,
            note=(note or "免费音色（Edge），金额 0"),
        )
    per_1m = price(provider, "per_1m_chars")
    missing = per_1m is None
    unit_price = 0.0 if missing else per_1m / 1_000_000
    cost = 0.0 if missing else unit_price * chars
    detail = note
    if missing:
        detail = f"{detail}（未配置单价，金额按 0 记）".strip()
    return await record(
        session,
        kind="tts",
        action=action,
        qty=chars,
        unit="chars",
        unit_price=unit_price,
        cost=cost,
        book_id=book_id,
        provider=provider,
        ref_type=ref_type,
        ref_id=ref_id,
        note=detail,
    )


async def record_image(
    session: AsyncSession,
    provider: Provider | None,
    *,
    count: int = 1,
    upscale: bool = False,
    book_id: int | None = None,
    ref_type: str = "scene",
    ref_id: int | None = None,
    note: str = "",
) -> UsageEvent:
    key = "upscale_per_image" if upscale else "per_image"
    unit_price = price(provider, key)
    missing = unit_price is None
    cost = 0.0 if missing else unit_price * count
    detail = note
    if missing:
        detail = f"{detail}（未配置 {key}，金额按 0 记）".strip()
    return await record(
        session,
        kind="upscale" if upscale else "image",
        action="upscale" if upscale else "image",
        qty=count,
        unit="images",
        unit_price=0.0 if missing else unit_price,
        cost=cost,
        book_id=book_id,
        provider=provider,
        ref_type=ref_type,
        ref_id=ref_id,
        note=detail,
    )


async def record_clone(
    session: AsyncSession,
    provider: Provider | None,
    *,
    book_id: int | None = None,
    ref_id: int | None = None,
    note: str = "音色克隆",
) -> UsageEvent:
    unit_price = price(provider, "per_clone")
    missing = unit_price is None
    cost = 0.0 if missing else unit_price
    detail = note
    if missing:
        detail = f"{detail}（未配置 per_clone，金额按 0 记）".strip()
    return await record(
        session,
        kind="clone",
        action="voice_clone",
        qty=1,
        unit="requests",
        unit_price=0.0 if missing else unit_price,
        cost=cost,
        book_id=book_id,
        provider=provider,
        ref_type="voice",
        ref_id=ref_id,
        note=detail,
    )


# --------------------------------------------------------------------------- #
# 查询
# --------------------------------------------------------------------------- #
async def total(
    session: AsyncSession,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
    book_id: int | None = None,
) -> float:
    stmt = select(func.coalesce(func.sum(UsageEvent.cost), 0.0))
    if start is not None:
        stmt = stmt.where(UsageEvent.created_at >= start)
    if end is not None:
        stmt = stmt.where(UsageEvent.created_at < end)
    if book_id is not None:
        stmt = stmt.where(UsageEvent.book_id == book_id)
    value = await session.scalar(stmt)
    return float(value or 0.0)


async def summary(
    session: AsyncSession,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
    book_id: int | None = None,
    group_by: str = "action",
) -> list[dict[str, Any]]:
    """按 action / kind / model 聚合。返回的 `qty` 是各类用量的简单相加（单位可能不同）。"""
    column = {
        "action": UsageEvent.action,
        "kind": UsageEvent.kind,
        "model": UsageEvent.model,
    }.get(group_by, UsageEvent.action)

    stmt = select(
        column.label("key"),
        func.count(UsageEvent.id).label("calls"),
        func.coalesce(func.sum(UsageEvent.qty), 0.0).label("qty"),
        func.coalesce(func.sum(UsageEvent.cost), 0.0).label("cost"),
    ).group_by(column)
    if start is not None:
        stmt = stmt.where(UsageEvent.created_at >= start)
    if end is not None:
        stmt = stmt.where(UsageEvent.created_at < end)
    if book_id is not None:
        stmt = stmt.where(UsageEvent.book_id == book_id)

    rows = (await session.execute(stmt.order_by(func.sum(UsageEvent.cost).desc()))).all()
    return [
        {
            "key": row.key or "（未分类）",
            "calls": int(row.calls or 0),
            "qty": float(row.qty or 0.0),
            "cost": round(float(row.cost or 0.0), 6),
        }
        for row in rows
    ]
