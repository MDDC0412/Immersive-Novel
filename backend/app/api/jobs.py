"""任务队列接口：列表 / 单任务 / 取消 / 重试。

只做「校验 → 调队列 → 返回 schema」，不写业务逻辑（AGENTS.md §4.1）。
队列实例挂在 `app.state.jobs` 上，由 lifespan 创建与关闭。

任务中心需要人话：`ref_label` 把 `ref_id` 翻译成「第 512 章 剑来」，
`payload` 里的标题让删书任务在书已经删掉之后仍然看得懂。
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.db.models import Book, Chapter, Scene, TaskJob
from app.db.session import get_session
from app.schemas.jobs import (
    JobCleanupIn,
    JobCleanupOut,
    JobListOut,
    JobOut,
    JobProgress,
)
from app.workers.queue import JobQueue

router = APIRouter(prefix="/api/jobs", tags=["jobs"])

CHAPTER_KINDS = {"chunk", "embed", "summary", "tts"}


def get_queue(request: Request) -> JobQueue:
    queue = getattr(request.app.state, "jobs", None)
    if queue is None:  # pragma: no cover - 只有在没走 lifespan 时才会发生
        raise RuntimeError("任务队列尚未启动")
    return queue


def _loads(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


async def _context(
    session: AsyncSession, jobs: list[TaskJob]
) -> tuple[dict[int, str], dict[int, tuple[int, str]], dict[int, int]]:
    book_ids = {job.book_id for job in jobs if job.book_id is not None}
    chapter_ids = {
        job.ref_id for job in jobs if job.kind in CHAPTER_KINDS and job.ref_id is not None
    }
    scene_ids = {job.ref_id for job in jobs if job.kind == "image" and job.ref_id is not None}

    books: dict[int, str] = {}
    if book_ids:
        books = {
            int(row[0]): str(row[1])
            for row in await session.execute(
                select(Book.id, Book.title).where(Book.id.in_(book_ids))
            )
        }
    chapters: dict[int, tuple[int, str]] = {}
    if chapter_ids:
        chapters = {
            int(row[0]): (int(row[1]), str(row[2]))
            for row in await session.execute(
                select(Chapter.id, Chapter.idx, Chapter.title).where(Chapter.id.in_(chapter_ids))
            )
        }
    scenes: dict[int, int] = {}
    if scene_ids:
        scenes = {
            int(row[0]): int(row[1])
            for row in await session.execute(
                select(Scene.id, Chapter.idx)
                .join(Chapter, Chapter.id == Scene.chapter_id)
                .where(Scene.id.in_(scene_ids))
            )
        }
    return books, chapters, scenes


def _to_out(
    job: TaskJob,
    books: dict[int, str],
    chapters: dict[int, tuple[int, str]],
    scenes: dict[int, int],
) -> JobOut:
    payload = _loads(job.payload_json)
    ref_label = ""
    if job.kind in CHAPTER_KINDS and job.ref_id in chapters:
        idx, title = chapters[job.ref_id]  # type: ignore[index]
        ref_label = f"第 {idx + 1} 章 {title}".strip()
    elif job.kind == "image" and job.ref_id in scenes:
        ref_label = f"第 {scenes[job.ref_id] + 1} 章的场景"
    elif job.kind == "book_delete":
        title = str(payload.get("title") or "")
        ref_label = f"删除《{title}》" if title else "删除图书"
    elif job.kind in ("bm25", "book_summary"):
        ref_label = "全书索引"
    elif job.kind in ("vacuum", "cleanup"):
        ref_label = "数据库 / 磁盘维护"

    return JobOut(
        id=job.id,
        kind=job.kind,
        book_id=job.book_id,
        ref_id=job.ref_id,
        priority=job.priority,
        status=job.status,
        paused=bool(job.paused),
        paused_reason=job.paused_reason or "",
        progress=int(job.progress or 0),
        stage=job.stage or "",
        detail=job.detail or "",
        payload=payload,
        book_title=books.get(job.book_id or -1, ""),
        ref_label=ref_label,
        attempts=job.attempts,
        max_attempts=job.max_attempts,
        error=job.error or "",
        retryable=bool(job.retryable),
        created_at=job.created_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
    )


@router.get("", response_model=JobListOut)
async def list_jobs(
    book_id: int | None = Query(default=None, description="只看这本书的任务"),
    kind: str | None = Query(
        default=None, description="chunk / embed / summary / tts / image / book_delete …"
    ),
    ref_id: int | None = Query(default=None, description="只看某个对象的任务"),
    status: str | None = Query(
        default=None, description="queued / running / done / failed / canceled"
    ),
    limit: int = Query(default=100, ge=1, le=500),
    session: AsyncSession = Depends(get_session),
) -> JobListOut:
    statement = select(TaskJob).order_by(TaskJob.id.desc()).limit(limit)
    if book_id is not None:
        statement = statement.where(TaskJob.book_id == book_id)
    if kind:
        statement = statement.where(TaskJob.kind == kind)
    if ref_id is not None:
        statement = statement.where(TaskJob.ref_id == ref_id)
    if status:
        statement = statement.where(TaskJob.status == status)
    rows = list(await session.scalars(statement))
    books, chapters, scenes = await _context(session, rows)

    progress = JobProgress()
    counts = (
        await session.execute(select(TaskJob.status, func.count()).group_by(TaskJob.status))
    ).all()
    for name, count in counts:
        if hasattr(progress, name):
            setattr(progress, name, int(count))

    paused = int(
        await session.scalar(
            select(func.count(TaskJob.id)).where(
                TaskJob.paused.is_(True), TaskJob.status == "queued"
            )
        )
        or 0
    )

    return JobListOut(
        items=[_to_out(row, books, chapters, scenes) for row in rows],
        progress=progress,
        paused=paused,
    )


@router.post("/{job_id}/cancel", response_model=JobOut)
async def cancel_job(
    job_id: int,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> JobOut:
    queue = get_queue(request)
    job = await queue.cancel(job_id)
    del session  # 取消走队列自己的会话，避免两处同时写
    books, chapters, scenes = await _context_again(job)
    return _to_out(job, books, chapters, scenes)


@router.post("/{job_id}/retry", response_model=JobOut)
async def retry_job(
    job_id: int,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> JobOut:
    queue = get_queue(request)
    job = await queue.retry(job_id)
    del session
    books, chapters, scenes = await _context_again(job)
    return _to_out(job, books, chapters, scenes)


async def _context_again(
    job: TaskJob,
) -> tuple[dict[int, str], dict[int, tuple[int, str]], dict[int, int]]:
    """取消/重试只返回单个任务；用独立的短会话补齐人话字段。"""
    from app.db.session import SessionLocal

    async with SessionLocal() as session:
        return await _context(session, [job])


@router.post("/cleanup", response_model=JobCleanupOut)
async def cleanup_jobs(
    payload: JobCleanupIn,
    session: AsyncSession = Depends(get_session),
) -> JobCleanupOut:
    """批量删除已完成 / 失败 / 取消的任务记录。

    运行中的任务绝不在这里删：先取消、等它落终态，再清。传 `ids` 时按 id 删，
    传 `statuses` 时按状态删；两种都只认终态。
    """
    terminal = {"done", "failed", "canceled"}
    statuses = [status for status in payload.statuses if status in terminal]
    if not payload.ids and not statuses:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "至少要指定任务 id 或终态状态。",
            status_code=400,
        )

    statement = delete(TaskJob)
    if payload.ids:
        statement = statement.where(TaskJob.id.in_(payload.ids), TaskJob.status.in_(terminal))
    else:
        statement = statement.where(TaskJob.status.in_(statuses))
    if payload.book_id is not None:
        statement = statement.where(TaskJob.book_id == payload.book_id)

    result = await session.execute(statement)
    await session.commit()
    deleted = int(result.rowcount or 0)
    kept = max(0, len(payload.ids) - deleted) if payload.ids else 0
    return JobCleanupOut(deleted=deleted, kept=kept)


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


@router.get("/{job_id}", response_model=JobOut)
async def get_job(job_id: int, session: AsyncSession = Depends(get_session)) -> JobOut:
    """单任务详情：书架等删除进度、任务中心刷新都用它。"""
    job = await session.get(TaskJob, job_id)
    if job is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个任务。", status_code=404)
    books, chapters, scenes = await _context(session, [job])
    return _to_out(job, books, chapters, scenes)
