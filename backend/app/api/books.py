"""书架与章节接口。"""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, File, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Book
from app.db.session import get_session
from app.schemas.books import (
    BookOut,
    ChapterDetail,
    ChapterRename,
    ChapterSummary,
    RebuildIn,
    RebuildOut,
    SegmentOut,
)
from app.services import library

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


@router.delete("/{book_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_book(book_id: int, session: AsyncSession = Depends(get_session)) -> None:
    await library.delete_book(session, book_id)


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
