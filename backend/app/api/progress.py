"""阅读 / 收听进度接口。

陪读模式的剧透边界读的就是这里（`chapter_idx`）。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session
from app.schemas.progress import ProgressIn, ProgressOut
from app.services import progress as progress_service

router = APIRouter(prefix="/api/books", tags=["progress"])


def _to_out(row) -> ProgressOut:
    if row is None:
        return ProgressOut(exists=False)
    return ProgressOut(
        exists=True,
        chapter_idx=row.chapter_idx,
        utterance_idx=row.utterance_idx,
        seg_id=row.seg_id,
        mode=row.mode,
        audio_ms=row.audio_ms,
        updated_at=row.updated_at,
    )


@router.get("/{book_id}/progress", response_model=ProgressOut)
async def get_progress(book_id: int, session: AsyncSession = Depends(get_session)) -> ProgressOut:
    return _to_out(await progress_service.get_progress(session, book_id))


@router.put("/{book_id}/progress", response_model=ProgressOut)
async def put_progress(
    book_id: int, payload: ProgressIn, session: AsyncSession = Depends(get_session)
) -> ProgressOut:
    row = await progress_service.save_progress(
        session,
        book_id,
        chapter_idx=payload.chapter_idx,
        utterance_idx=payload.utterance_idx,
        seg_id=payload.seg_id,
        mode=payload.mode,
        audio_ms=payload.audio_ms,
    )
    return _to_out(row)


@router.post("/{book_id}/progress/mark", response_model=ProgressOut)
async def mark_progress(
    book_id: int, payload: ProgressIn, session: AsyncSession = Depends(get_session)
) -> ProgressOut:
    """手动标记「读到这儿」：允许把进度调回真实位置（显式操作才允许倒退）。"""
    row = await progress_service.save_progress(
        session,
        book_id,
        chapter_idx=payload.chapter_idx,
        utterance_idx=payload.utterance_idx,
        seg_id=payload.seg_id,
        mode=payload.mode or "manual",
        audio_ms=payload.audio_ms,
        force=True,
    )
    return _to_out(row)
