"""阅读 / 收听进度。

为什么必须落库：陪读模式的「不剧透」边界就是它——后端要知道你读到第几章，
才能把召回范围限制在 `chapter_idx <= 进度`。M2 时进度只存在浏览器 localStorage，
后端看不见，也就无从过滤。
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.db.models import Chapter, ReadingProgress


async def get_progress(session: AsyncSession, book_id: int) -> ReadingProgress | None:
    return await session.get(ReadingProgress, book_id)


async def save_progress(
    session: AsyncSession,
    book_id: int,
    *,
    chapter_idx: int,
    utterance_idx: int = 0,
    seg_id: int | None = None,
    mode: str = "text",
    audio_ms: int = 0,
    force: bool = False,
) -> ReadingProgress:
    """写入进度。默认**只进不退**；`force=True` 用于用户手动「读到这儿」。

    为什么默认只进不退：阅读器切章、朗读跳句、浏览器后退都会触发写入，
    如果允许回退，一次误触就能把「我已经读到 30 章」改成 3 章，剧透防线跟着失效。
    用户真要回看，重读不影响进度，只是不往回记。

    但「只是翻目录看一眼第 511 章」也会把进度推到 511，这正是用户搞不清的地方。
    所以提供一个显式按钮：`force=True` 时允许把进度调回真实读到的位置。
    """
    chapter_id = await session.scalar(
        select(Chapter.id).where(Chapter.book_id == book_id, Chapter.idx == chapter_idx)
    )
    if chapter_id is None:
        raise AppError(ErrorCode.NOT_FOUND, "要记录进度的章节不存在。", status_code=404)

    row = await session.get(ReadingProgress, book_id)
    if row is None:
        row = ReadingProgress(
            book_id=book_id,
            chapter_id=int(chapter_id),
            chapter_idx=chapter_idx,
            seg_id=seg_id,
            utterance_idx=utterance_idx,
            mode=mode,
            audio_ms=audio_ms,
        )
        session.add(row)
    else:
        if chapter_idx < row.chapter_idx and not force:
            return row  # 只进不退（手动标记除外）
        row.chapter_id = int(chapter_id)
        row.chapter_idx = chapter_idx
        # 同一章内句号单调前进；跨章后从新章的句号开始；手动标记允许回退到本段
        row.utterance_idx = utterance_idx
        row.seg_id = seg_id
        row.mode = mode
        row.audio_ms = audio_ms
        row.updated_at = datetime.now(UTC)

    await session.commit()
    await session.refresh(row)
    return row
