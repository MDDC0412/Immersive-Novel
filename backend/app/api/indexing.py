"""索引接口：入队与进度。

只做「校验 → 调 service → 返回 schema」（AGENTS.md §4.1）。
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import asdict

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session
from app.schemas.indexing import (
    IndexEnqueued,
    IndexRequest,
    IndexStatusOut,
    SummaryImportIn,
    SummaryImportOut,
)
from app.schemas.jobs import JobProgress
from app.services import library
from app.services.indexing import indexer, summary_import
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
        summary_mode=payload.summary_mode,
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


@router.post("/{book_id}/summaries/import", response_model=SummaryImportOut)
async def import_summaries(
    book_id: int,
    payload: SummaryImportIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> SummaryImportOut:
    """导入外部生成好的章节梗概（不调模型、不计费）。

    `text` 里每段以「第12章」开头最稳；不带章号时按空行分段、从起始章顺序对应。
    默认只补缺失，`overwrite=True` 才替换已有梗概（人物/场景增量保留）。
    """
    book = await library.get_book(session, book_id)
    result = await summary_import.import_summaries(
        session,
        book,
        text=payload.text,
        chapter_from=payload.chapter_from,
        chapter_to=payload.chapter_to,
        overwrite=payload.overwrite,
    )

    job_id: int | None = None
    if payload.refresh_book_summary and result.imported:
        queue = get_queue(request)
        job = await queue.enqueue(
            session,
            indexer.KIND_BOOK_SUMMARY,
            book_id=book_id,
            ref_id=book_id,
            payload_json=json.dumps({"force": True}, ensure_ascii=False),
        )
        if job.status not in ("queued", "running"):
            job = await queue.enqueue(
                session,
                indexer.KIND_BOOK_SUMMARY,
                book_id=book_id,
                ref_id=book_id,
                payload_json=json.dumps({"force": True}, ensure_ascii=False),
                force=True,
            )
        job_id = job.id

    return SummaryImportOut(**asdict(result), book_summary_job_id=job_id)
