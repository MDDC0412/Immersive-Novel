"""书架业务：上传 → 去重 → 落盘 → 解析 → 切章 → 分段 → 入库。

全部在一个事务里完成：解析或入库任一步失败，数据库和磁盘都不留半成品。
解析走 CPU 进程池（AGENTS.md §2.2）。
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from uuid import uuid4

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import paths
from app.core.errors import AppError, ErrorCode
from app.db.models import Book, Chapter, Segment
from app.services.ingest.chapter_split import rebuild_by_ranges, split_chapters
from app.services.ingest.dispatch import SUPPORTED_EXTS, parse_file
from app.services.ingest.segment import chapter_char_count, split_segments
from app.workers.cpu import run_cpu

logger = logging.getLogger("novel.library")

MAX_UPLOAD_BYTES = 50 * 1024 * 1024


def _hint_for(fmt: str) -> str:
    # docx 的标题已被转成 Markdown `#`，按 md 处理才能命中结构信号层
    return "md" if fmt in {"md", "markdown", "docx"} else "txt"


async def create_book(session: AsyncSession, *, filename: str, content: bytes) -> Book:
    if not content:
        raise AppError(ErrorCode.PARSE_FAILED, "文件是空的", status_code=400)
    if len(content) > MAX_UPLOAD_BYTES:
        raise AppError(
            ErrorCode.PARSE_FAILED,
            f"文件超过 {MAX_UPLOAD_BYTES // 1024 // 1024} MB 上限",
            status_code=400,
        )

    ext = Path(filename).suffix.lower()
    if ext not in SUPPORTED_EXTS:
        raise AppError(
            ErrorCode.UNSUPPORTED_FORMAT,
            f"暂不支持 {ext or '无扩展名'} 格式",
            detail=f"目前支持：{', '.join(sorted(SUPPORTED_EXTS))}",
            status_code=400,
        )

    sha = hashlib.sha256(content).hexdigest()
    existing = await session.scalar(select(Book).where(Book.file_sha256 == sha))
    if existing is not None:
        raise AppError(
            ErrorCode.DUPLICATE_BOOK,
            f"这本书已经在书架上了：{existing.title}",
            extra={"book_id": existing.id},
            status_code=409,
        )

    stored_name = f"{uuid4().hex}{ext}"
    target = paths.uploads_dir() / stored_name
    target.write_bytes(content)

    try:
        parsed = await run_cpu(parse_file, target, filename)
        chapters = split_chapters(parsed.text, hint=_hint_for(parsed.format))
        if not chapters:
            raise AppError(ErrorCode.PARSE_FAILED, "解析后没有得到任何正文", status_code=400)

        raw = await run_cpu(_build_rows, parsed.text, chapters, parsed.format)
        book = Book(
            title=parsed.title,
            source_format=parsed.format,
            file_path=f"uploads/{stored_name}",
            file_sha256=sha,
            total_chars=sum(item[4] for item in raw),
            chapter_count=len(raw),
            status="ready",
            warnings_json=json.dumps(parsed.warnings, ensure_ascii=False),
        )
        session.add(book)
        await session.flush()  # 拿到 book.id

        for idx, (title, source, char_start, char_end, char_count, segs) in enumerate(raw):
            chapter = Chapter(
                book_id=book.id,
                idx=idx,
                title=title,
                char_start=char_start,
                char_end=char_end,
                char_count=char_count,
                split_source=source,
            )
            session.add(chapter)
            await session.flush()
            session.add_all(
                [
                    Segment(
                        book_id=book.id,
                        chapter_id=chapter.id,
                        idx=seg.idx,
                        text=seg.text,
                        char_offset=seg.char_offset,
                        kind=seg.kind,
                    )
                    for seg in segs
                ]
            )

        await session.commit()
        await session.refresh(book)
        return book
    except Exception:
        await session.rollback()
        target.unlink(missing_ok=True)  # 失败不留垃圾文件
        raise


def _build_rows(text: str, chapters, fmt: str):
    """纯函数，跑在进程池里：只做切分段，不碰数据库。"""
    rows = []
    for chapter in chapters:
        segs = split_segments(chapter.text)
        rows.append(
            (
                chapter.title,
                chapter.source,
                chapter.char_start,
                chapter.char_end,
                chapter_char_count(segs),
                segs,
            )
        )
    return rows


async def list_books(session: AsyncSession) -> list[Book]:
    result = await session.scalars(select(Book).order_by(Book.created_at.desc()))
    return list(result)


async def get_book(session: AsyncSession, book_id: int) -> Book:
    book = await session.get(Book, book_id)
    if book is None:
        raise AppError(ErrorCode.NOT_FOUND, "这本书不存在", status_code=404)
    return book


async def delete_book(session: AsyncSession, book_id: int) -> None:
    book = await get_book(session, book_id)
    relative = book.file_path
    await session.delete(book)  # 外键 CASCADE 会带走 chapters / segments
    await session.commit()

    target = paths.data_dir() / relative
    try:
        target.unlink(missing_ok=True)
    except OSError:
        logger.warning("原文件删除失败（不影响数据库）：%s", relative)


async def list_chapters(session: AsyncSession, book_id: int) -> list[Chapter]:
    await get_book(session, book_id)
    result = await session.scalars(
        select(Chapter).where(Chapter.book_id == book_id).order_by(Chapter.idx)
    )
    return list(result)


async def get_chapter(session: AsyncSession, book_id: int, idx: int) -> Chapter:
    chapter = await session.scalar(
        select(Chapter).where(Chapter.book_id == book_id, Chapter.idx == idx)
    )
    if chapter is None:
        raise AppError(ErrorCode.NOT_FOUND, f"第 {idx} 章不存在", status_code=404)
    return chapter


async def get_segments(session: AsyncSession, chapter_id: int) -> list[Segment]:
    result = await session.scalars(
        select(Segment).where(Segment.chapter_id == chapter_id).order_by(Segment.idx)
    )
    return list(result)


async def rename_chapter(session: AsyncSession, book_id: int, idx: int, title: str) -> Chapter:
    chapter = await get_chapter(session, book_id, idx)
    chapter.title = title.strip()[:200] or chapter.title
    chapter.split_source = "manual"
    await session.commit()
    await session.refresh(chapter)
    return chapter


async def rebuild_chapters(
    session: AsyncSession, book_id: int, ranges: list[tuple[str, int, int]]
) -> int:
    """按用户修正的区间重建全部章节与段落（合并/拆分）。返回新章节数。"""
    book = await get_book(session, book_id)
    source_file = paths.data_dir() / book.file_path
    if not source_file.exists():
        raise AppError(ErrorCode.NOT_FOUND, "原文件已丢失，无法重建章节", status_code=409)

    parsed = await run_cpu(parse_file, source_file, Path(book.file_path).name)
    chapters = rebuild_by_ranges(parsed.text, ranges)
    if not chapters:
        raise AppError(ErrorCode.BAD_REQUEST, "修正后的区间为空", status_code=400)

    await session.execute(delete(Segment).where(Segment.book_id == book_id))
    await session.execute(delete(Chapter).where(Chapter.book_id == book_id))
    await session.flush()

    rows = await run_cpu(_build_rows, parsed.text, chapters, parsed.format)
    total = 0
    for idx, (title, _source, char_start, char_end, char_count, segs) in enumerate(rows):
        chapter = Chapter(
            book_id=book_id,
            idx=idx,
            title=title,
            char_start=char_start,
            char_end=char_end,
            char_count=char_count,
            split_source="manual",
        )
        session.add(chapter)
        await session.flush()
        session.add_all(
            [
                Segment(
                    book_id=book_id,
                    chapter_id=chapter.id,
                    idx=seg.idx,
                    text=seg.text,
                    char_offset=seg.char_offset,
                    kind=seg.kind,
                )
                for seg in segs
            ]
        )
        total += char_count

    book.chapter_count = len(rows)
    book.total_chars = total
    await session.commit()
    return len(rows)


async def counts(session: AsyncSession) -> dict[str, int]:
    books = await session.scalar(select(func.count()).select_from(Book))
    chapters = await session.scalar(select(func.count()).select_from(Chapter))
    return {"books": books or 0, "chapters": chapters or 0}
