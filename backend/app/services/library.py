"""书架业务：上传 → 去重 → 落盘 → 解析 → 切章 → 分段 → 入库。

全部在一个事务里完成：解析或入库任一步失败，数据库和磁盘都不留半成品。
解析走 CPU 进程池（AGENTS.md §2.2）。
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
from pathlib import Path
from uuid import uuid4

from sqlalchemy import delete, func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import paths
from app.core.errors import AppError, ErrorCode
from app.db.models import Book, Chapter, Segment
from app.services.indexing import bm25
from app.services.indexing.vector_store import vector_store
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
        # 切章也是 CPU 活（13M 字的书要几秒），必须进进程池，不能堵事件循环（AGENTS.md §2.2）
        chapters = await run_cpu(_split_chapters_cpu, parsed.text, _hint_for(parsed.format))
        if not chapters:
            raise AppError(ErrorCode.PARSE_FAILED, "解析后没有得到任何正文", status_code=400)

        raw = await run_cpu(_build_rows, chapters)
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

        await _insert_chapters_and_segments(session, book.id, raw)
        await session.commit()
        await session.refresh(book)
        return book
    except Exception:
        await session.rollback()
        target.unlink(missing_ok=True)  # 失败不留垃圾文件
        raise


def _split_chapters_cpu(text: str, hint: str):
    """进程池入口：`split_chapters` 是关键字参数，包一层才能被 run_cpu 调用。"""
    return split_chapters(text, hint=hint)


# 段落实在太多（1300 万人的书约 30 万段），逐条 ORM add 慢到不可接受，
# 改成 executemany 批量插入，每 5000 行提交一次。
_SEGMENT_BATCH = 5000


def _build_rows(chapters):
    """纯函数，跑在进程池里：只做切分段，不碰数据库。

    返回**纯元组**而不是 Segment 对象：30 万个 dataclass 跨进程 pickle 的开销
    比切分本身还大（实测剑来 37.8MB 上传 64s，大头就在这里）。
    """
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
                [(seg.idx, seg.text, seg.char_offset, seg.kind) for seg in segs],
            )
        )
    return rows


async def _insert_chapters_and_segments(session: AsyncSession, book_id: int, raw) -> None:
    """批量写入章节与段落。一次 commit 由调用方做。"""
    buffer: list[dict] = []
    for idx, (title, source, char_start, char_end, char_count, segs) in enumerate(raw):
        chapter = Chapter(
            book_id=book_id,
            idx=idx,
            title=title,
            char_start=char_start,
            char_end=char_end,
            char_count=char_count,
            split_source=source,
        )
        session.add(chapter)
        await session.flush()  # 拿到 chapter.id

        buffer.extend(
            {
                "book_id": book_id,
                "chapter_id": chapter.id,
                "idx": seg_idx,
                "text": seg_text,
                "char_offset": seg_offset,
                "kind": seg_kind,
            }
            for seg_idx, seg_text, seg_offset, seg_kind in segs
        )
        if len(buffer) >= _SEGMENT_BATCH:
            await session.execute(insert(Segment), buffer)
            buffer.clear()
    if buffer:
        await session.execute(insert(Segment), buffer)


async def list_books(session: AsyncSession) -> list[Book]:
    result = await session.scalars(select(Book).order_by(Book.created_at.desc()))
    return list(result)


async def get_book(session: AsyncSession, book_id: int) -> Book:
    book = await session.get(Book, book_id)
    if book is None:
        raise AppError(ErrorCode.NOT_FOUND, "这本书不存在", status_code=404)
    return book


async def delete_book(session: AsyncSession, book_id: int, *, on_step=None) -> None:
    """删书：**一个动作清干净**，不要求用户分别删索引。

    数据库里的 chunks / chunk_vectors / bm25_terms / bm25_stats / chapter_summaries /
    entities / entity_aliases / task_jobs / reading_progress / utterances 全部靠外键
    `ON DELETE CASCADE` 自动带走（前提是 `PRAGMA foreign_keys=ON`，见 db/session.py）。

    但有三样东西数据库管不到，必须在这里显式收尾（AGENTS.md §4.3「一处不许漏」）：
    1. **进程内向量缓存**：`VectorStore` 按 book_id 缓存了整本矩阵，不清就是白占内存；
    2. **BM25 的 df 统计**：倒排行会被级联删掉，但 `bm25_dict.df` 是派生统计，
       不重算就会留下「幽灵文档」，让全库检索的 IDF 偏小；
    3. **磁盘缓存**：音频（`data/audio/<book_id>/`）与插图（`data/images/<book_id>/`）。

    `on_step(progress, text)` 用于后台删除任务上报进度；同步调用时不传即可。
    """

    async def _step(progress: int, text: str) -> None:
        if on_step is not None:
            await on_step(progress, text)

    book = await get_book(session, book_id)
    relative = book.file_path
    await _step(5, f"读取《{book.title}》")
    await session.delete(book)
    # 只 flush 不 commit。注意：`_step` 内部会 report() → commit()，
    # 所以在 df 重算完成之前不能再上报进度，否则删书会被提前提交。
    try:
        await session.flush()

        # ① 进程内向量缓存
        vector_store.invalidate(book_id)

        # ② BM25 的 df：倒排已被级联删除，统计必须重算。
        #    重算与删书同属一个事务：重算失败就整笔回滚，不留半成品；
        #    成功则在这里显式提交（提交责任留在本函数，不依赖 bm25 内部的 commit）。
        await bm25.rebuild_doc_freq(session)
        await session.commit()
    except Exception:
        # 失败必须回滚：书得还在，否则调用方的 _restore_status 找不到行，
        # 状态会永远停在 deleting。
        await session.rollback()
        raise
    await _step(65, "数据库记录已删除、关键词统计已重算（删除音频/插图…）")

    # ③ 磁盘缓存（音频 / 插图）
    for directory in (paths.audio_dir() / str(book_id), paths.images_dir() / str(book_id)):
        shutil.rmtree(directory, ignore_errors=True)
    await _step(80, "音频与插图已删除（删除上传原文件…）")

    # ④ 上传原文件
    target = paths.data_dir() / relative
    try:
        target.unlink(missing_ok=True)
    except OSError:
        logger.warning("原文件删除失败（不影响数据库）：%s", relative)
    await _step(90, "上传原文件已删除")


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

    rows = await run_cpu(_build_rows, chapters)
    await _insert_chapters_and_segments(session, book_id, rows)
    total = sum(item[4] for item in rows)

    book.chapter_count = len(rows)
    book.total_chars = total
    await session.commit()
    return len(rows)


async def counts(session: AsyncSession) -> dict[str, int]:
    books = await session.scalar(select(func.count()).select_from(Book))
    chapters = await session.scalar(select(func.count()).select_from(Chapter))
    return {"books": books or 0, "chapters": chapters or 0}
