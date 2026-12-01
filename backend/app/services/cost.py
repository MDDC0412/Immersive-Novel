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
    """单价：元 / 百万 tokens。没填返回 None（不要当成 0）。"""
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
    if price_in is None or price_out is None:
        return 0.0
    return (tokens_in / 1_000_000) * price_in + (tokens_out / 1_000_000) * price_out


async def estimate(
    session: AsyncSession,
    *,
    book_id: int | None = None,
    questions: int = 10,
    with_summary: bool = True,
    with_rerank: bool = True,
    whole_book: bool = False,
) -> CostEstimate:
    """估算「索引这本书 + 问 N 个问题」的花费。"""
    result = CostEstimate()

    llm = await provider_service.default_spec(session, "llm")
    embed = await provider_service.default_spec(session, "embed")
    rerank = await provider_service.default_spec(session, "rerank")

    llm_pricing = (llm.extra or {}).get("pricing", {}) if llm else {}
    embed_pricing = (embed.extra or {}).get("pricing", {}) if embed else {}
    rerank_pricing = (rerank.extra or {}).get("pricing", {}) if rerank else {}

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
    embed_cost = _cost(embed_in, 0, _price(embed_pricing, "input"), 0.0)
    if embed is None:
        result.unknown.append("未配置 Embedding：向量化费用按 0 计")
    elif _price(embed_pricing, "input") is None:
        result.unknown.append("Embedding 未填单价（元/百万 tokens）")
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
            summary_in, summary_out, _price(llm_pricing, "input"), _price(llm_pricing, "output")
        )
        if llm is None:
            result.unknown.append("未配置 LLM：摘要费用按 0 计")
        elif _price(llm_pricing, "input") is None:
            result.unknown.append("LLM 未填单价，摘要与问答费用无法计算")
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
    q_cost = _cost(q_in, q_out, _price(llm_pricing, "input"), _price(llm_pricing, "output"))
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

    # ④ 重排
    if with_rerank:
        rerank_calls = questions * RERANK_PER_QUESTION
        rerank_cost = 0.0
        price = _price(rerank_pricing, "input")
        # 重排按请求计费，很多网关按 token 计；这里用「每次约 1,800 tokens」的粗估
        rerank_tokens = rerank_calls * 1800
        rerank_cost = _cost(rerank_tokens, 0, price, 0.0)
        if rerank is None:
            result.unknown.append("未配置重排：这部分按 0 计，检索会退回 RRF 顺序")
        elif price is None:
            result.unknown.append("重排未填单价")
        result.items.append(
            CostItem(
                name="重排",
                quantity=rerank_calls,
                unit="次",
                tokens_in=rerank_tokens,
                calls=rerank_calls,
                cost=rerank_cost,
                note="每次约 1,800 tokens（查询 + 20 段候选）",
            )
        )
    else:
        result.unknown.append("重排已关闭：省下请求，但排序质量下降")

    result.total = sum(item.cost for item in result.items)
    result.assumptions = [
        "单价取自「模型供应商」里填的 pricing（元 / 百万 tokens）",
        "问答按每次 8 段原文上下文估；记忆窗口按最近 6 轮",
        "只算模型调用，不含本机 CPU、磁盘与朗读合成",
    ]
    # 填了缓存单价就说明白：预估按「无缓存命中」算，实际可能更便宜
    if (
        _price(llm_pricing, "cached_input") is not None
        or _price(llm_pricing, "cached_output") is not None
    ):
        result.assumptions.append("已填缓存单价，但预估按「没有命中缓存」计算——实际账单通常更低")
    if not whole_book and chapters > 10:
        result.assumptions.append(f"摘要只算前 10 章，整本共 {chapters} 章")
    return result
