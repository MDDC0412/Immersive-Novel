"""成本预估（M3 只做预估，不做记账）。

口径来自实测，不是拍脑袋：
- 一次性提问：输入约 2,500 tokens（系统提示 + 8 段原文 + 记忆窗口），输出约 400 tokens；
- 单块向量化：400 字块 ≈ 280 tokens；
- 单章摘要：实测约 5,800 输入 / 2,900 输出（deepseek-v4.1-flash，压低思考）；
- 记忆窗口按最近 6 轮算。

单价从供应商的 `pricing_json` 读（用户自己填，单位：元 / 百万 tokens）。
没填就按 0 计，并在 `unknown` 里列出来——**宁可显示「未配置单价」，也不假装免费**。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Book, Chunk
from app.services import providers as provider_service

CURRENCY = "CNY"

# 实测常量（《三体》2,142 块 / 72 章）
TOKENS_PER_CHUNK = 280
SUMMARY_TOKENS_IN = 5800
SUMMARY_TOKENS_OUT = 2900
QUESTION_TOKENS_IN = 2500
QUESTION_TOKENS_OUT = 400
RERANK_PER_QUESTION = 1


@dataclass(slots=True)
class CostItem:
    name: str
    quantity: float
    unit: str
    tokens_in: int = 0
    tokens_out: int = 0
    calls: int = 0
    cost: float = 0.0
    note: str = ""


@dataclass(slots=True)
class CostEstimate:
    currency: str = CURRENCY
    items: list[CostItem] = field(default_factory=list)
    total: float = 0.0
    unknown: list[str] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)


def _price(pricing: dict, key: str) -> float | None:
    """取单价。字段名沿用需求 §3.10：`input_per_1m` / `output_per_1m` / `per_1m_tokens` / `per_1k_requests`。

    没填返回 None（不要当成 0——「没填」和「免费」是两件事，前者要出现在「未计入」里）。
    """
    value = pricing.get(key)
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return None


def _cost(
    tokens_in: int, tokens_out: int, price_in: float | None, price_out: float | None
) -> float:
    """按 token 计价（元 / 百万 tokens）。"""
    if price_in is None or price_out is None:
        return 0.0
    return (tokens_in / 1_000_000) * price_in + (tokens_out / 1_000_000) * price_out


def _caps(raw: str | None) -> dict[str, bool]:
    """供应商声明的能力开关（text_to_image / image_edit / reference_lock / upscale）。"""
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return {str(k): bool(v) for k, v in data.items()} if isinstance(data, dict) else {}


async def estimate(
    session: AsyncSession,
    *,
    book_id: int | None = None,
    questions: int = 10,
    with_summary: bool = True,
    with_rerank: bool = True,
    with_images: bool = False,
    images_per_chapter: int = 1,
    with_upscale: bool = False,
    whole_book: bool = False,
) -> CostEstimate:
    """估算「索引这本书 + 问 N 个问题 + 画 N 张图」的花费。"""
    result = CostEstimate()

    llm = await provider_service.default_spec(session, "llm")
    embed = await provider_service.default_spec(session, "embed")
    rerank = await provider_service.default_spec(session, "rerank")
    image = await provider_service.default_spec(session, "image")

    llm_pricing = (llm.extra or {}).get("pricing", {}) if llm else {}
    embed_pricing = (embed.extra or {}).get("pricing", {}) if embed else {}
    rerank_pricing = (rerank.extra or {}).get("pricing", {}) if rerank else {}
    image_pricing = (image.extra or {}).get("pricing", {}) if image else {}

    # 这本书的规模
    chunks = 0
    chapters = 0
    if book_id is not None:
        book = await session.get(Book, book_id)
        if book is not None:
            chunks = int(
                await session.scalar(
                    select(func.count()).select_from(Chunk).where(Chunk.book_id == book_id)
                )
                or 0
            )
            chapters = int(book.chapter_count or 0)

    # ① 向量化
    embed_in = chunks * TOKENS_PER_CHUNK
    embed_cost = _cost(embed_in, 0, _price(embed_pricing, "per_1m_tokens"), 0.0)
    if embed is None:
        result.unknown.append("未配置 Embedding：向量化费用按 0 计")
    elif _price(embed_pricing, "per_1m_tokens") is None:
        result.unknown.append("Embedding 未填单价（per_1m_tokens，元 / 百万 tokens）")
    result.items.append(
        CostItem(
            name="向量化",
            quantity=chunks,
            unit="块",
            tokens_in=embed_in,
            cost=embed_cost,
            note=f"按每块 {TOKENS_PER_CHUNK} tokens 估",
        )
    )

    # ② 章节摘要
    summary_chapters = chapters if whole_book else min(chapters, 10)
    if with_summary:
        summary_in = summary_chapters * SUMMARY_TOKENS_IN
        summary_out = summary_chapters * SUMMARY_TOKENS_OUT
        summary_cost = _cost(
            summary_in,
            summary_out,
            _price(llm_pricing, "input_per_1m"),
            _price(llm_pricing, "output_per_1m"),
        )
        if llm is None:
            result.unknown.append("未配置 LLM：摘要费用按 0 计")
        elif _price(llm_pricing, "input_per_1m") is None:
            result.unknown.append("LLM 未填单价（input_per_1m / output_per_1m）")
        result.items.append(
            CostItem(
                name="章节摘要",
                quantity=summary_chapters,
                unit="章",
                tokens_in=summary_in,
                tokens_out=summary_out,
                calls=summary_chapters,
                cost=summary_cost,
                note="整本" if whole_book else "只跑前 10 章（省钱口径）",
            )
        )

    # ③ 问答
    q_in = questions * QUESTION_TOKENS_IN
    q_out = questions * QUESTION_TOKENS_OUT
    q_cost = _cost(
        q_in, q_out, _price(llm_pricing, "input_per_1m"), _price(llm_pricing, "output_per_1m")
    )
    result.items.append(
        CostItem(
            name="问答",
            quantity=questions,
            unit="次",
            tokens_in=q_in,
            tokens_out=q_out,
            calls=questions,
            cost=q_cost,
            note=f"每次约 {QUESTION_TOKENS_IN} 入 / {QUESTION_TOKENS_OUT} 出",
        )
    )

    # ④ 重排（需求 §3.10：重排按 `per_1k_requests` 计，即元 / 千次请求）
    if with_rerank:
        rerank_calls = questions * RERANK_PER_QUESTION
        rerank_price = _price(rerank_pricing, "per_1k_requests")
        rerank_cost = 0.0 if rerank_price is None else (rerank_calls / 1000) * rerank_price
        if rerank is None:
            result.unknown.append("未配置重排：这部分按 0 计，检索会退回 RRF 顺序")
        elif rerank_price is None:
            result.unknown.append("重排未填单价（per_1k_requests，元 / 千次请求）")
        result.items.append(
            CostItem(
                name="重排",
                quantity=rerank_calls,
                unit="次",
                calls=rerank_calls,
                cost=rerank_cost,
                note="按「元 / 千次请求」计，每次提问 1 次请求",
            )
        )
    else:
        result.unknown.append("重排已关闭：省下请求，但排序质量下降")

    # ⑤ 场景生图（需求 §3.10：张数 = 章数 × 每章张数）
    if with_images:
        image_chapters = chapters if whole_book else min(chapters, 10)
        per_chapter = max(0, min(4, images_per_chapter))
        shots = image_chapters * per_chapter
        price = _price(image_pricing, "per_image")
        image_cost = 0.0 if price is None else shots * price
        if image is None:
            result.unknown.append("未配置图像模型：插图费用按 0 计，只会生成场景卡")
        elif price is None:
            result.unknown.append("图像未填单价（per_image，元 / 张）")
        result.items.append(
            CostItem(
                name="场景生图",
                quantity=shots,
                unit="张",
                calls=shots,
                cost=image_cost,
                note=f"每章 {per_chapter} 张 × {image_chapters} 章",
            )
        )

        if with_upscale:
            provider = await provider_service.default_provider(session, "image")
            caps = _caps(provider.capabilities_json) if provider is not None else {}
            upscale_price = _price(image_pricing, "upscale_per_image")
            if not caps.get("upscale"):
                result.unknown.append("超分未计入：图像服务没有声明支持放大（M4 尚未实现超分）")
            elif upscale_price is None:
                result.unknown.append("图像未填放大单价（upscale_per_image，元 / 张）")
            else:
                result.items.append(
                    CostItem(
                        name="超分",
                        quantity=shots,
                        unit="张",
                        calls=shots,
                        cost=shots * upscale_price,
                        note="按同张数估",
                    )
                )
    else:
        result.unknown.append("插图已关闭：不生成图，也不产生图像费用")

    result.total = sum(item.cost for item in result.items)
    result.assumptions = [
        "单价取自「模型供应商」里填的 pricing（元 / 百万 tokens）",
        "问答按每次 8 段原文上下文估；记忆窗口按最近 6 轮",
        "只算模型调用，不含本机 CPU、磁盘与朗读合成",
    ]
    # 填了缓存单价就说明白：预估按「无缓存命中」算，实际可能更便宜
    if (
        _price(llm_pricing, "cached_input_per_1m") is not None
        or _price(llm_pricing, "cached_output_per_1m") is not None
    ):
        result.assumptions.append("已填缓存单价，但预估按「没有命中缓存」计算——实际账单通常更低")
    if not whole_book and chapters > 10:
        result.assumptions.append(f"摘要只算前 10 章，整本共 {chapters} 章")
    if with_images and not whole_book and chapters > 10:
        result.assumptions.append("生图同样只算前 10 章；勾「按整本算」才按全书章数估")
    if with_images:
        result.assumptions.append("生图按张数估，不含失败重试；每章张数上限 4")
    return result
