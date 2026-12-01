"""任务队列接口：列表 / 取消 / 重试。

只做「校验 → 调队列 → 返回 schema」，不写业务逻辑（AGENTS.md §4.1）。
队列实例挂在 `app.state.jobs` 上，由 lifespan 创建与关闭。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Book, TaskJob
from app.db.session import get_session
from app.schemas.jobs import JobListOut, JobOut, JobProgress
from app.workers.queue import JobQueue

router = APIRouter(prefix="/api/jobs", tags=["jobs"])


def _to_out(job: TaskJob) -> JobOut:
    return JobOut.model_validate(job, from_attributes=True)


def get_queue(request: Request) -> JobQueue:
    queue = getattr(request.app.state, "jobs", None)
    if queue is None:  # pragma: no cover - 只有在没走 lifespan 时才会发生
        raise RuntimeError("任务队列尚未启动")
    return queue


@router.get("", response_model=JobListOut)
async def list_jobs(
    book_id: int | None = Query(default=None, description="只看这本书的任务"),
    status: str | None = Query(
        default=None, description="queued / running / done / failed / canceled"
    ),
    limit: int = Query(default=100, ge=1, le=500),
    session: AsyncSession = Depends(get_session),
) -> JobListOut:
    statement = select(TaskJob).order_by(TaskJob.id.desc()).limit(limit)
    if book_id is not None:
        statement = statement.where(TaskJob.book_id == book_id)
    if status:
        statement = statement.where(TaskJob.status == status)
    rows = list(await session.scalars(statement))

    progress = JobProgress()
    counts = (
        await session.execute(select(TaskJob.status, func.count()).group_by(TaskJob.status))
    ).all()
    for name, count in counts:
        if hasattr(progress, name):
            setattr(progress, name, int(count))

    return JobListOut(items=[_to_out(row) for row in rows], progress=progress)


@router.post("/{job_id}/cancel", response_model=JobOut)
async def cancel_job(
    job_id: int,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> JobOut:
    queue = get_queue(request)
    job = await queue.cancel(job_id)
    del session  # 取消走队列自己的会话，避免两处同时写
    return _to_out(job)


@router.post("/{job_id}/retry", response_model=JobOut)
async def retry_job(
    job_id: int,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> JobOut:
    queue = get_queue(request)
    job = await queue.retry(job_id)
    del session
    return _to_out(job)


@router.get("/kinds", response_model=list[str])
async def list_kinds() -> list[str]:
    """当前进程注册了哪些任务类型，前端据此知道能排队什么。"""
    from app.workers.queue import registered_kinds

    return registered_kinds()


@router.get("/books/{book_id}/summary", response_model=JobProgress)
async def book_progress(book_id: int, session: AsyncSession = Depends(get_session)) -> JobProgress:
    """某本书的任务进度，给「入库进度可见」用。"""
    await session.scalar(select(Book.id).where(Book.id == book_id))
    progress = JobProgress()
    counts = (
        await session.execute(
            select(TaskJob.status, func.count())
            .where(TaskJob.book_id == book_id)
            .group_by(TaskJob.status)
        )
    ).all()
    for name, count in counts:
        if hasattr(progress, name):
            setattr(progress, name, int(count))
    return progress
