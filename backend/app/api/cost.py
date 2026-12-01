"""成本预估接口（M3 只预估，不记账）。"""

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
    )
    return CostEstimateOut(
        currency=estimate_result.currency,
        items=[CostItemOut(**asdict(item)) for item in estimate_result.items],
        total=round(estimate_result.total, 6),
        unknown=estimate_result.unknown,
        assumptions=estimate_result.assumptions,
    )
