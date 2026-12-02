"""书架与章节接口。"""

from __future__ import annotations

import json
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, File, Request, UploadFile, status
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.db.models import Book, TaskJob
from app.db.session import get_session
from app.schemas.books import (
    BookDeleteOut,
    BookOut,
    ChapterDetail,
    ChapterRename,
    ChapterSummary,
    RebuildIn,
    RebuildOut,
    SegmentOut,
)
from app.services import deletion, library

router = APIRouter(prefix="/api/books", tags=["books"])


def _to_book_out(book: Book) -> BookOut:
    try:
        warnings = json.loads(book.warnings_json or "[]")
    except json.JSONDecodeError:
        warnings = []
    return BookOut(
        id=book.id,
        title=book.title,
        author=book.author,
        source_format=book.source_format,
        total_chars=book.total_chars,
        chapter_count=book.chapter_count,
        status=book.status,
        warnings=warnings,
        created_at=book.created_at,
    )


def _to_chapter_summary(chapter) -> ChapterSummary:
    return ChapterSummary(
        id=chapter.id,
        idx=chapter.idx,
        title=chapter.title,
        char_count=chapter.char_count,
        split_source=chapter.split_source,
    )


@router.post("", response_model=BookOut, status_code=status.HTTP_201_CREATED)
async def upload_book(
    file: UploadFile = File(..., description="txt / md / docx / epub"),
    session: AsyncSession = Depends(get_session),
) -> BookOut:
    content = await file.read()
    book = await library.create_book(
        session, filename=file.filename or "unnamed.txt", content=content
    )
    return _to_book_out(book)


@router.get("", response_model=list[BookOut])
async def list_books(session: AsyncSession = Depends(get_session)) -> list[BookOut]:
    return [_to_book_out(book) for book in await library.list_books(session)]


@router.get("/{book_id}", response_model=BookOut)
async def get_book(book_id: int, session: AsyncSession = Depends(get_session)) -> BookOut:
    return _to_book_out(await library.get_book(session, book_id))


@router.delete("/{book_id}", status_code=status.HTTP_202_ACCEPTED, response_model=BookDeleteOut)
async def delete_book(
    book_id: int,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> BookDeleteOut:
    """删书改为后台任务：立刻返回任务 id，书架按它显示进度条。

    真正的删除（数据库级联、BM25 df 重算、音视频与插图目录、上传原文件、VACUUM）
    在 `services/deletion.py` 里跑，任务中心也能看到。
    """
    book = await library.get_book(session, book_id)

    existing = await session.scalar(
        select(TaskJob)
        .where(
            TaskJob.kind == deletion.KIND_BOOK_DELETE,
            TaskJob.ref_id == book_id,
            TaskJob.status.in_(("queued", "running")),
        )
        .order_by(TaskJob.id.desc())
        .limit(1)
    )
    if existing is not None:
        return BookDeleteOut(book_id=book_id, job_id=existing.id)

    queue = getattr(request.app.state, "jobs", None)
    if queue is None:
        raise AppError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            "任务队列还没启动，稍后再试。",
            status_code=503,
        )

    # 这本书排队中的旧任务（摘要 / 向量化…）先取消，避免删到一半还有任务往里写
    await session.execute(
        update(TaskJob)
        .where(TaskJob.book_id == book_id, TaskJob.status == "queued")
        .values(status="canceled", stage="canceled", finished_at=datetime.now(UTC))
    )
    book.status = "deleting"
    await session.commit()

    job = await queue.enqueue(
        session,
        deletion.KIND_BOOK_DELETE,
        book_id=None,  # 挂在 book_id 上会被级联删掉；用 ref_id 指向书
        ref_id=book_id,
        priority=0,
        payload_json=json.dumps({"title": book.title}, ensure_ascii=False),
        force=True,
    )
    return BookDeleteOut(book_id=book_id, job_id=job.id)


@router.get("/{book_id}/chapters", response_model=list[ChapterSummary])
async def list_chapters(
    book_id: int, session: AsyncSession = Depends(get_session)
) -> list[ChapterSummary]:
    return [_to_chapter_summary(c) for c in await library.list_chapters(session, book_id)]


@router.get("/{book_id}/chapters/{idx}", response_model=ChapterDetail)
async def get_chapter(
    book_id: int, idx: int, session: AsyncSession = Depends(get_session)
) -> ChapterDetail:
    chapter = await library.get_chapter(session, book_id, idx)
    segments = await library.get_segments(session, chapter.id)
    return ChapterDetail(
        id=chapter.id,
        idx=chapter.idx,
        title=chapter.title,
        char_count=chapter.char_count,
        split_source=chapter.split_source,
        segments=[
            SegmentOut(idx=s.idx, text=s.text, kind=s.kind, char_offset=s.char_offset)
            for s in segments
        ],
    )


@router.patch("/{book_id}/chapters/{idx}", response_model=ChapterSummary)
async def rename_chapter(
    book_id: int,
    idx: int,
    payload: ChapterRename,
    session: AsyncSession = Depends(get_session),
) -> ChapterSummary:
    chapter = await library.rename_chapter(session, book_id, idx, payload.title)
    return _to_chapter_summary(chapter)


@router.put("/{book_id}/chapters", response_model=RebuildOut)
async def rebuild_chapters(
    book_id: int, payload: RebuildIn, session: AsyncSession = Depends(get_session)
) -> RebuildOut:
    ranges = [(item.title, item.start, item.end) for item in payload.ranges]
    count = await library.rebuild_chapters(session, book_id, ranges)
    return RebuildOut(chapter_count=count)
