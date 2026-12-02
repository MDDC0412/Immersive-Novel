"""删书必须「一处不漏」：数据库行、向量缓存、BM25 统计、磁盘文件。

AGENTS.md §4.3 明确要求删书级联，§2.5 要求向量缓存不能留脏数据。
这里的用例就是给那条要求上锁——之前确实漏了三样（缓存 / df / 音频）。
"""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from app.core import paths
from app.db.models import (
    Bm25Dict,
    Bm25Stat,
    Book,
    Chapter,
    Chunk,
    ChunkVector,
    Entity,
    ReadingProgress,
    Segment,
    TaskJob,
)
from app.db.session import SessionLocal, init_db
from app.main import app
from app.services.indexing import bm25
from app.services.indexing.vector_store import vector_store

NOVEL = (
    "第一章 山雨\n\n山道走到尽头，雾就浓了。韩立把包袱换到左肩。\n\n"
    "第二章 夜灯\n\n两盏灯笼浮在半空。\n"
)


async def _indexed_book(session, title: str) -> int:
    """建一本带块、向量、倒排、人物、进度的书，模拟「索引做完了」的完整状态。"""
    book = Book(
        title=title,
        source_format="txt",
        file_path=f"uploads/{title}.txt",
        file_sha256=f"sha-delete-{title}",
        chapter_count=1,
    )
    session.add(book)
    await session.flush()

    chapter = Chapter(book_id=book.id, idx=0, title="第一章")
    session.add(chapter)
    await session.flush()

    # 用一个只可能出现在这个用例里的词，才能可靠断言「df 里没有幽灵残留」
    for index, content in enumerate(("韩立站在孤峰山门前，风雪扑面。", "两盏灯笼浮在半空。")):
        chunk = Chunk(
            book_id=book.id,
            chapter_id=chapter.id,
            idx=index,
            text=content,
            seg_start=index,
            seg_end=index,
            char_count=len(content),
        )
        session.add(chunk)
        await session.flush()
        session.add(
            ChunkVector(
                chunk_id=chunk.id,
                dim=2,
                vec=vector_store.pack([1.0, 0.0])[0],
                norm=1.0,
                model="fake",
            )
        )

    session.add(Segment(book_id=book.id, chapter_id=chapter.id, idx=0, text="正文", kind="para"))
    session.add(Entity(book_id=book.id, canonical_name="韩立", source="llm"))
    session.add(ReadingProgress(book_id=book.id, chapter_id=chapter.id, chapter_idx=0))
    session.add(TaskJob(kind="summary", book_id=book.id, ref_id=chapter.id, status="done"))
    await session.commit()

    await bm25.index_book(session, book.id)
    return book.id


async def test_delete_book_clears_everything(wait_job):
    await init_db()
    async with SessionLocal() as session:
        book_id = await _indexed_book(session, "级联书")

        # 先在磁盘上造出音频 / 插图缓存，删书后它们必须消失
        audio_dir = paths.audio_dir() / str(book_id)
        image_dir = paths.images_dir() / str(book_id)
        audio_dir.mkdir(parents=True, exist_ok=True)
        image_dir.mkdir(parents=True, exist_ok=True)
        (audio_dir / "1.mp3").write_bytes(b"fake")
        (image_dir / "1.png").write_bytes(b"fake")

        # 让这个块的向量进进程内缓存
        await vector_store.search(session, book_id, [1.0, 0.0], k=1)
        assert book_id in vector_store.cached_books()

    with TestClient(app) as client:
        response = client.delete(f"/api/books/{book_id}")
        assert response.status_code == 202
        assert wait_job(client, response.json()["job_id"])["status"] == "done"

    async with SessionLocal() as session:
        # ① 数据库行全清
        assert await session.get(Book, book_id) is None
        for model, column in (
            (Chunk, Chunk.book_id),
            (Chapter, Chapter.book_id),
            (Segment, Segment.book_id),
            (Entity, Entity.book_id),
            (ReadingProgress, ReadingProgress.book_id),
            (TaskJob, TaskJob.book_id),
            (Bm25Stat, Bm25Stat.book_id),
        ):
            left = await session.scalar(
                select(func.count()).select_from(model).where(column == book_id)
            )
            assert left == 0, f"{model.__tablename__} 残留 {left} 行"

        assert (
            await session.scalar(
                text(
                    "SELECT COUNT(*) FROM chunk_vectors WHERE chunk_id NOT IN (SELECT id FROM chunks)"
                )
            )
            == 0
        )
        assert (
            await session.scalar(
                text(
                    "SELECT COUNT(*) FROM bm25_terms WHERE chunk_id NOT IN (SELECT id FROM chunks)"
                )
            )
            == 0
        )

        # ② BM25 的 df 里不该再有这本书独有的词（否则全库 IDF 被幽灵文档拉偏）
        assert (
            await session.scalar(
                select(func.count()).select_from(Bm25Dict).where(Bm25Dict.token == "孤峰")
            )
            == 0
        )

    # ③ 进程内向量缓存
    assert book_id not in vector_store.cached_books()

    # ④ 磁盘缓存
    assert not (paths.audio_dir() / str(book_id)).exists()
    assert not (paths.images_dir() / str(book_id)).exists()


async def test_delete_book_is_one_action_not_two(wait_job):
    """删书只需要一次调用：索引与原文都跟着走，不要求用户「先删索引再删书」。"""
    await init_db()
    async with SessionLocal() as session:
        book_id = await _indexed_book(session, "一次删书")
        before = await session.scalar(
            select(func.count()).select_from(Chunk).where(Chunk.book_id == book_id)
        )
        assert before and before > 0

    with TestClient(app) as client:
        response = client.delete(f"/api/books/{book_id}")
        assert response.status_code == 202
        assert wait_job(client, response.json()["job_id"])["status"] == "done"
        assert client.get(f"/api/books/{book_id}/index/status").status_code == 404

    async with SessionLocal() as session:
        assert (
            await session.scalar(
                select(func.count()).select_from(Chunk).where(Chunk.book_id == book_id)
            )
            == 0
        )
