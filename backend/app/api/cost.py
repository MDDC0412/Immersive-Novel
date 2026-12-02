"""成本预估接口。"""

from __future__ import annotations

from dataclasses import asdict

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session
from app.schemas.cost import CostEstimateOut, CostItemOut, CostRequest
from app.services import cost as cost_service

router = APIRouter(prefix="/api/cost", tags=["cost"])


@router.post("/estimate", response_model=CostEstimateOut)
async def estimate(
    payload: CostRequest, session: AsyncSession = Depends(get_session)
) -> CostEstimateOut:
    estimate_result = await cost_service.estimate(
        session,
        book_id=payload.book_id,
        questions=payload.questions,
        with_summary=payload.with_summary,
        with_rerank=payload.with_rerank,
        with_images=payload.with_images,
        images_per_chapter=payload.images_per_chapter,
        with_upscale=payload.with_upscale,
        whole_book=payload.whole_book,
        summary_whole_book=payload.summary_whole_book,
        images_whole_book=payload.images_whole_book,
        with_embedding=payload.with_embedding,
        with_tts=payload.with_tts,
        tts_whole_book=payload.tts_whole_book,
        summary_mode=payload.summary_mode,
    )
    return CostEstimateOut(
        currency=estimate_result.currency,
        items=[CostItemOut(**asdict(item)) for item in estimate_result.items],
        total=round(estimate_result.total, 6),
        unknown=estimate_result.unknown,
        assumptions=estimate_result.assumptions,
        models=estimate_result.models,
        book_chars=estimate_result.book_chars,
        book_chapters=estimate_result.book_chapters,
        estimated_chunks=estimate_result.estimated_chunks,
        indexed_chunks=estimate_result.indexed_chunks,
        summary_chapters=estimate_result.summary_chapters,
        image_chapters=estimate_result.image_chapters,
        tts_chars=estimate_result.tts_chars,
    )
