"""检索接口：给前端调试用，也是问答链路的同一套检索。

剧透边界在这里落地：陪读模式读 `reading_progress`，把章号上限交给检索层。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Book
from app.db.session import get_session
from app.schemas.retrieval import SearchHitOut, SearchRequest, SearchResultOut, StepOut
from app.services import progress as progress_service
from app.services.retrieval import service as retrieval

router = APIRouter(prefix="/api", tags=["search"])


async def resolve_chapter_limit(
    session: AsyncSession, *, book_id: int | None, mode: str, override: int | None
) -> tuple[int | None, list[str]]:
    """算出这次检索的章号上限，并说明为什么。

    - 显式给了 `override` 就用它（调试用）；
    - `analysis` 模式不限；
    - `companion` 模式读阅读进度：**没有进度时按第 0 章处理**（宁严勿松，
      否则一上来就能问到结局，剧透过滤等于没做）。
    """
    if override is not None:
        return override, []
    if mode != "companion" or book_id is None:
        return None, []

    row = await progress_service.get_progress(session, book_id)
    if row is None:
        return 0, ["no_progress"]
    return row.chapter_idx, []


@router.post("/search", response_model=SearchResultOut)
async def search(
    payload: SearchRequest, session: AsyncSession = Depends(get_session)
) -> SearchResultOut:
    chapter_limit, notes = await resolve_chapter_limit(
        session, book_id=payload.book_id, mode=payload.mode, override=payload.chapter_idx_max
    )

    result = await retrieval.search(
        session,
        payload.query,
        book_ids=[payload.book_id] if payload.book_id is not None else None,
        chapter_idx_max=chapter_limit,
        k=payload.k,
    )

    titles = {
        int(book_id): title for book_id, title in await session.execute(select(Book.id, Book.title))
    }
    return SearchResultOut(
        query=payload.query,
        mode=payload.mode,
        chapter_idx_max=chapter_limit,
        hits=[
            SearchHitOut(
                chunk_id=hit.chunk_id,
                book_id=hit.book_id,
                book_title=titles.get(hit.book_id, ""),
                chapter_idx=hit.chapter_idx,
                seg_start=hit.seg_start,
                seg_end=hit.seg_end,
                text=hit.text,
                score=hit.score,
                rrf=hit.rrf,
                sources=hit.sources,
            )
            for hit in result.chunks
        ],
        steps=[
            StepOut(
                name=step.name,
                label=step.label,
                status=step.status,
                detail=step.detail,
                elapsed_ms=step.elapsed_ms,
            )
            for step in result.steps
        ],
        routed_books=result.routed_books,
        reranked=result.reranked,
        expanded=result.expanded,
        chapter_layer=result.chapter_layer,
        degraded=result.degraded + notes,
    )
