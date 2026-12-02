"""索引接口：入队与进度。

只做「校验 → 调 service → 返回 schema」（AGENTS.md §4.1）。
"""

from __future__ import annotations

from collections import Counter

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session
from app.schemas.indexing import IndexEnqueued, IndexRequest, IndexStatusOut
from app.schemas.jobs import JobProgress
from app.services.indexing import indexer
from app.workers.queue import JobQueue

router = APIRouter(prefix="/api/books", tags=["indexing"])


def get_queue(request: Request) -> JobQueue:
    queue = getattr(request.app.state, "jobs", None)
    if queue is None:  # pragma: no cover - 没走 lifespan 才会发生
        raise RuntimeError("任务队列尚未启动")
    return queue


@router.post(
    "/{book_id}/index",
    response_model=IndexEnqueued,
    status_code=status.HTTP_202_ACCEPTED,
)
async def enqueue_index(
    book_id: int,
    payload: IndexRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> IndexEnqueued:
    """把这本书（或指定章节范围）排进索引队列。

    幂等：同一章的分块 / 向量化 / 摘要任务已经在排队或完成时不会重复入队，
    所以连点两次不会把额度烧两倍。
    """
    queue = get_queue(request)
    stats: dict[str, int] = {}
    jobs = await indexer.enqueue_book_index(
        session,
        queue,
        book_id,
        chapter_from=payload.chapter_from,
        chapter_to=payload.chapter_to,
        with_summary=payload.with_summary,
        reasoning=payload.reasoning,
        force=payload.force,
        stats=stats,
    )
    counts = Counter(job.kind for job in jobs)
    return IndexEnqueued(
        enqueued=len(jobs),
        by_kind=dict(counts),
        skipped=stats.get("skipped_chapters", 0),
    )


@router.get("/{book_id}/index/status", response_model=IndexStatusOut)
async def get_index_status(
    book_id: int, session: AsyncSession = Depends(get_session)
) -> IndexStatusOut:
    data = await indexer.index_status(session, book_id)
    jobs = JobProgress(**data.pop("jobs"))
    return IndexStatusOut(**data, jobs=jobs)
