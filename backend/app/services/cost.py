"""成本预估：**按这本书的全文规模算，不按「已经入库多少」算**。

口径来自实测，不是拍脑袋：
- 单块向量化：400 字块 ≈ 280 tokens；
- 单章摘要：实测约 5,800 输入 / 2,900 输出（deepseek-v4.1-flash，压低思考）；
- 一次性提问：输入约 2,500 tokens（系统提示 + 8 段原文 + 记忆窗口），输出约 400 tokens；
- 记忆窗口按最近 6 轮算。

单价从供应商的 `pricing_json` 读（用户自己填，单位：元 / 百万 tokens）。
没填就按 0 计，并在 `unknown` 里列出来——**宁可显示「未配置单价」，也不假装免费**。

2026-12-01 用户反馈修正：旧版用 `chunks` 表里已有的块数算向量化，书刚上架、还没入库时
整项为 0，看起来「无法预估」。现在用 `books.total_chars / 400` 估全书块数，并把
「已入库多少块」只作为参考写进备注。
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Book, Chapter, Chunk
from app.services import providers as provider_service

CURRENCY = "CNY"

# 分块目标字数（与 services/indexing/chunk.DEFAULT_TARGET_CHARS 对齐；这里不 import，
# 避免成本预估把索引模块的进程池依赖一起拖进来）
CHUNK_CHARS = 400
TOKENS_PER_CHUNK = 280
SUMMARY_TOKENS_IN = 5800
SUMMARY_TOKENS_OUT = 2900
# 轻量摘要只输出 {"summary": ...}：实测输出约 400–600 tokens，取 500 估
SUMMARY_TOKENS_OUT_LITE = 500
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
    # UI 分组用：哪一类走哪个模型
    models: dict[str, str] = field(default_factory=dict)
    book_chars: int = 0
    book_chapters: int = 0
    estimated_chunks: int = 0
    indexed_chunks: int = 0
    summary_chapters: int = 0
    image_chapters: int = 0
    tts_chars: int = 0


def _price(pricing: dict, key: str) -> float | None:
    """取单价。没填返回 None（「没填」和「免费」是两件事）。"""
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


def _label(spec, fallback: str) -> str:
    return (spec.model or fallback) if spec is not None else f"{fallback}（未配置）"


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
    summary_whole_book: bool | None = None,
    images_whole_book: bool | None = None,
    with_embedding: bool = True,
    with_tts: bool = False,
    tts_whole_book: bool = False,
    summary_mode: str = "full",
) -> CostEstimate:
    """估算「上架一本书 + 问 N 个问题 + 画 N 张图」的花费。

    两个范围分开：摘要与插图各自可以选「只前 10 章 / 全书」。旧参数 `whole_book`
    仍兼容，未显式传新参数时作为两者的默认值。
    """
    result = CostEstimate()
    summary_all = whole_book if summary_whole_book is None else summary_whole_book
    images_all = whole_book if images_whole_book is None else images_whole_book

    llm = await provider_service.default_spec(session, "llm")
    embed = await provider_service.default_spec(session, "embed")
    rerank = await provider_service.default_spec(session, "rerank")
    image = await provider_service.default_spec(session, "image")
    tts = await provider_service.default_spec(session, "tts")

    llm_pricing = (llm.extra or {}).get("pricing", {}) if llm else {}
    embed_pricing = (embed.extra or {}).get("pricing", {}) if embed else {}
    rerank_pricing = (rerank.extra or {}).get("pricing", {}) if rerank else {}
    image_pricing = (image.extra or {}).get("pricing", {}) if image else {}
    tts_pricing = (tts.extra or {}).get("pricing", {}) if tts else {}

    result.models = {
        "llm": _label(llm, "LLM"),
        "embed": _label(embed, "Embedding"),
        "rerank": _label(rerank, "Rerank"),
        "image": _label(image, "图像"),
        "tts": _label(tts, "TTS"),
    }

    # 这本书的全文规模：**按全文估**，不看当前入库了多少
    chapters = 0
    total_chars = 0
    indexed_chunks = 0
    first_ten_chars = 0
    if book_id is not None:
        book = await session.get(Book, book_id)
        if book is not None:
            chapters = int(book.chapter_count or 0)
            total_chars = int(book.total_chars or 0)
            indexed_chunks = int(
                await session.scalar(
                    select(func.count()).select_from(Chunk).where(Chunk.book_id == book_id)
                )
                or 0
            )
            first_ten_chars = int(
                await session.scalar(
                    select(func.coalesce(func.sum(Chapter.char_count), 0)).where(
                        Chapter.book_id == book_id, Chapter.idx < 10
                    )
                )
                or 0
            )
    result.book_chars = total_chars
    result.book_chapters = chapters
    estimated_chunks = max(1, math.ceil(total_chars / CHUNK_CHARS)) if total_chars else 0
    result.estimated_chunks = estimated_chunks
    result.indexed_chunks = indexed_chunks

    # ① 向量化（全书；是否已入库只写进备注）
    if with_embedding:
        embed_in = estimated_chunks * TOKENS_PER_CHUNK
        embed_price = _price(embed_pricing, "per_1m_tokens")
        embed_cost = _cost(embed_in, 0, embed_price, 0.0)
        if embed is None:
            result.unknown.append("未配置 Embedding：向量化费用按 0 计")
        elif embed_price is None:
            result.unknown.append("Embedding 未填单价（per_1m_tokens，元 / 百万 tokens）")
        if book_id is None:
            note = "未选书：按 0 块估"
        elif total_chars:
            note = (
                f"全书约 {total_chars / 10_000:.1f} 万字 / 约 {estimated_chunks} 块"
                f"（已入库 {indexed_chunks} 块）"
            )
        else:
            note = "这本书没有正文字数，无法估块数"
        result.items.append(
            CostItem(
                name="向量化",
                quantity=estimated_chunks,
                unit="块",
                tokens_in=embed_in,
                cost=embed_cost,
                note=note,
            )
        )
    else:
        result.assumptions.append("向量化已关闭：不建索引，语义检索不可用")

    # ② 章节摘要
    summary_chapters = chapters if summary_all else min(chapters, 10)
    result.summary_chapters = summary_chapters
    if with_summary:
        lite = summary_mode == "lite"
        summary_in = summary_chapters * SUMMARY_TOKENS_IN
        summary_out = summary_chapters * (SUMMARY_TOKENS_OUT_LITE if lite else SUMMARY_TOKENS_OUT)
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
        if book_id is None:
            note = "未选书：按 0 章估"
        elif summary_all:
            note = f"全书 {summary_chapters} 章，每章约 5.8K 入 / " + (
                "0.5K 出（轻量）" if lite else "2.9K 出"
            )
        else:
            note = f"只算前 10 章（全书 {chapters} 章）"
        if lite:
            note += "；轻量版不产出人物/场景"
        result.items.append(
            CostItem(
                name="章节摘要",
                quantity=summary_chapters,
                unit="章",
                tokens_in=summary_in,
                tokens_out=summary_out,
                calls=summary_chapters,
                cost=summary_cost,
                note=note,
            )
        )
    else:
        result.assumptions.append("章节摘要已关闭：全局问答会退化为原文检索")

    # ③ 问答
    q_in = questions * QUESTION_TOKENS_IN
    q_out = questions * QUESTION_TOKENS_OUT
    q_cost = _cost(
        q_in, q_out, _price(llm_pricing, "input_per_1m"), _price(llm_pricing, "output_per_1m")
    )
    if llm is None:
        result.unknown.append("未配置 LLM：问答费用按 0 计")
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
        result.assumptions.append("重排已关闭：省下请求，但排序质量下降")

    # ⑤ 场景生图
    if with_images:
        image_chapters = chapters if images_all else min(chapters, 10)
        result.image_chapters = image_chapters
        per_chapter = max(0, min(4, images_per_chapter))
        shots = image_chapters * per_chapter
        price = _price(image_pricing, "per_image")
        image_cost = 0.0 if price is None else shots * price
        if image is None:
            result.unknown.append("未配置图像模型：插图费用按 0 计，只会生成场景卡")
        elif price is None:
            result.unknown.append("图像未填单价（per_image，元 / 张）")
        note = f"每章 {per_chapter} 张 × {image_chapters} 章"
        if book_id is not None and not images_all and chapters > 10:
            note += f"（全书 {chapters} 章；勾「全书」才按整本估）"
        result.items.append(
            CostItem(
                name="场景生图",
                quantity=shots,
                unit="张",
                calls=shots,
                cost=image_cost,
                note=note,
            )
        )

        if with_upscale:
            provider = await provider_service.default_provider(session, "image")
            caps = _caps(provider.capabilities_json) if provider is not None else {}
            upscale_price = _price(image_pricing, "upscale_per_image")
            if not caps.get("upscale"):
                result.unknown.append("超分未计入：图像服务没有声明支持放大")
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
        result.assumptions.append("插图已关闭：不生成图，也不产生图像费用")

    # ⑥ 朗读合成（TTS）：按字符数 × 元 / 百万字符
    if with_tts:
        tts_chars = total_chars if tts_whole_book else first_ten_chars
        result.tts_chars = tts_chars
        tts_price = _price(tts_pricing, "per_1m_chars")
        tts_cost = 0.0 if tts_price is None else (tts_chars / 1_000_000) * tts_price
        if tts is None:
            result.unknown.append(
                "未配置 TTS：云端朗读费用按 0 计；不选供应商时播放器会走免费的 Edge-TTS"
            )
        elif tts_price is None:
            result.unknown.append("TTS 未填单价（per_1m_chars，元 / 百万字符）")
        if book_id is None:
            note = "未选书：按 0 字符估"
        elif tts_whole_book:
            note = f"全书约 {tts_chars / 10_000:.1f} 万字，按正文字符数估"
        else:
            note = f"前 10 章约 {tts_chars / 10_000:.1f} 万字（全书 {chapters} 章）"
        result.items.append(
            CostItem(
                name="朗读合成",
                quantity=tts_chars,
                unit="字符",
                calls=tts_chars,
                cost=tts_cost,
                note=note,
            )
        )
    else:
        result.assumptions.append("朗读已关闭：不合成音频，也不产生 TTS 费用")

    result.total = sum(item.cost for item in result.items)
    result.assumptions = [
        "单价取自「模型供应商」里填的 pricing；没填的部分会列进「未计入」",
        "向量化按全书字数估块数，与你当前入库到第几块无关",
        "问答按每次 8 段原文上下文估；记忆窗口按最近 6 轮",
        "朗读按正文字符数估，不含试听 / 重合成；Edge-TTS 不收费",
        "只算模型调用，不含本机 CPU、磁盘、朗读与音色克隆",
        *result.assumptions,
    ]
    if (
        _price(llm_pricing, "cached_input_per_1m") is not None
        or _price(llm_pricing, "cached_output_per_1m") is not None
    ):
        result.assumptions.append("已填缓存单价，但预估按「没有命中缓存」计算——实际账单通常更低")
    if with_summary and summary_mode == "lite":
        result.assumptions.append(
            "摘要为轻量版：只写梗概，不产出人物/场景，输出按 0.5K tokens/章估"
        )
    if not summary_all and chapters > 10:
        result.assumptions.append(f"摘要只算前 10 章，整本共 {chapters} 章")
    if with_images and not images_all and chapters > 10:
        result.assumptions.append("生图同样只算前 10 章；勾「全书」才按整本估")
    if with_images:
        result.assumptions.append("生图按张数估，不含失败重试；每章张数上限 4")
    if with_tts and not tts_whole_book and chapters > 10:
        result.assumptions.append(f"朗读只算前 10 章，整本共 {chapters} 章")
    return result
