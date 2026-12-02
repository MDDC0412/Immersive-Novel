"""索引编排：分块与「入队 / 进度」接口。

不联网：摘要与向量化在别的用例里用假实现覆盖，这里只验机制。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app.db.models import (
    Book,
    Chapter,
    ChapterSummary,
    Chunk,
    ChunkVector,
    Segment,
    TaskJob,
)
from app.db.session import SessionLocal, init_db
from app.main import app
from app.services.indexing import indexer
from app.workers.queue import JobQueue, register

NOVEL = (
    "第一章 山雨\n\n山道走到尽头，雾就浓了。韩立把包袱换到左肩。\n\n"
    "第二章 夜灯\n\n两盏灯笼浮在半空。\n\n第三章 山门\n\n「来者何人。」\n"
)


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


async def _book_with_chapters(session, title: str) -> tuple[int, list[int]]:
    """建一本有章节和段落的书（直接走 ingest 的切章/分段，别另造一套假数据）。"""
    from app.services.ingest.chapter_split import split_chapters
    from app.services.ingest.segment import split_segments

    book = Book(
        title=title,
        source_format="txt",
        file_path=f"uploads/{title}.txt",
        file_sha256=f"sha-index-{title}",
        chapter_count=0,
    )
    session.add(book)
    await session.flush()

    chapter_ids: list[int] = []
    for idx, raw in enumerate(split_chapters(NOVEL)):
        chapter = Chapter(
            book_id=book.id,
            idx=idx,
            title=raw.title,
            char_start=raw.char_start,
            char_end=raw.char_end,
        )
        session.add(chapter)
        await session.flush()
        for segment in split_segments(raw.text):
            session.add(
                Segment(
                    book_id=book.id,
                    chapter_id=chapter.id,
                    idx=segment.idx,
                    text=segment.text,
                    char_offset=segment.char_offset,
                    kind=segment.kind,
                )
            )
        chapter_ids.append(chapter.id)
    await session.commit()
    return book.id, chapter_ids


async def test_chunk_handler_creates_chunks():
    await init_db()
    async with SessionLocal() as session:
        await session.execute(delete(TaskJob))
        await session.commit()

        book_id, chapter_ids = await _book_with_chapters(session, "分块书")
        job = TaskJob(kind="chunk", book_id=book_id, ref_id=chapter_ids[0], status="running")
        await indexer.handle_chunk(session, job)

        count = len(
            list(await session.scalars(select(Chunk).where(Chunk.chapter_id == chapter_ids[0])))
        )
        assert count >= 1
        first = await session.scalar(
            select(Chunk).where(Chunk.chapter_id == chapter_ids[0]).order_by(Chunk.idx)
        )
        assert first is not None
        assert first.seg_start <= first.seg_end
        assert first.char_count > 0


async def test_chunk_handler_is_idempotent():
    await init_db()
    async with SessionLocal() as session:
        book_id, chapter_ids = await _book_with_chapters(session, "重复分块书")
        job = TaskJob(kind="chunk", book_id=book_id, ref_id=chapter_ids[0], status="running")

        await indexer.handle_chunk(session, job)
        first_count = len(
            list(await session.scalars(select(Chunk).where(Chunk.chapter_id == chapter_ids[0])))
        )
        await indexer.handle_chunk(session, job)
        second_count = len(
            list(await session.scalars(select(Chunk).where(Chunk.chapter_id == chapter_ids[0])))
        )
        assert first_count == second_count, "重跑分块不该让块数翻倍"


async def test_index_status_counts():
    await init_db()
    async with SessionLocal() as session:
        book_id, _ = await _book_with_chapters(session, "进度书")
        data = await indexer.index_status(session, book_id)
        assert data["book_id"] == book_id
        assert data["chapter_count"] == 3
        assert data["chunk_count"] == 0
        assert set(data["jobs"]) == {"queued", "running", "done", "failed", "canceled"}


async def test_enqueue_book_index_respects_with_summary_false():
    await init_db()
    register(indexer.KIND_CHUNK, indexer.handle_chunk)
    register(indexer.KIND_EMBED, indexer.handle_embed)
    register(indexer.KIND_SUMMARY, indexer.handle_summary)
    register(indexer.KIND_BOOK_SUMMARY, indexer.handle_book_summary)
    register(indexer.KIND_BM25, indexer.handle_bm25)

    async with SessionLocal() as session:
        await session.execute(delete(TaskJob))
        await session.commit()
        book_id, _ = await _book_with_chapters(session, "入队书")

        queue = JobQueue(SessionLocal)
        jobs = await indexer.enqueue_book_index(session, queue, book_id, with_summary=False)
        kinds = {job.kind for job in jobs}
        assert indexer.KIND_CHUNK in kinds
        assert indexer.KIND_EMBED in kinds
        assert indexer.KIND_SUMMARY not in kinds, "关掉摘要就不该排 LLM 任务"

        again = await indexer.enqueue_book_index(session, queue, book_id, with_summary=False)
        assert all(item.id in {job.id for job in jobs} for item in again), "重复入队应幂等"


async def test_reindex_skips_existing_chunks_and_summary(monkeypatch):
    """默认只补缺失：已有块 / 摘要的章不再排任务，避免重复向量化与重复 LLM 调用。"""
    await init_db()
    register(indexer.KIND_CHUNK, indexer.handle_chunk)
    register(indexer.KIND_EMBED, indexer.handle_embed)
    register(indexer.KIND_SUMMARY, indexer.handle_summary)
    register(indexer.KIND_BOOK_SUMMARY, indexer.handle_book_summary)
    register(indexer.KIND_BM25, indexer.handle_bm25)

    async with SessionLocal() as session:
        await session.execute(delete(TaskJob))
        await session.commit()
        book_id, chapter_ids = await _book_with_chapters(session, "跳过书")
        chapter_id = chapter_ids[0]

        await indexer.handle_chunk(
            session,
            TaskJob(kind="chunk", book_id=book_id, ref_id=chapter_id, status="running"),
        )
        session.add(
            ChapterSummary(chapter_id=chapter_id, book_id=book_id, summary="已经写过的摘要")
        )
        await session.commit()

        queue = JobQueue(SessionLocal)
        stats: dict[str, int] = {}
        jobs = await indexer.enqueue_book_index(
            session,
            queue,
            book_id,
            chapter_from=0,
            chapter_to=0,
            with_summary=True,
            stats=stats,
        )
        kinds = {job.kind for job in jobs}
        assert indexer.KIND_CHUNK not in kinds, "已有块就不该重新分块（会级联删向量）"
        assert indexer.KIND_SUMMARY not in kinds, "已有摘要就不该再调 LLM"
        assert indexer.KIND_EMBED in kinds, "有块没向量时仍要补向量"

        # 向量补齐以后，这一章就彻底没事可做了
        chunks = list(await session.scalars(select(Chunk).where(Chunk.chapter_id == chapter_id)))
        for chunk in chunks:
            session.add(ChunkVector(chunk_id=chunk.id, dim=2, vec=b"\x00" * 8, norm=0.0))
        await session.commit()

        stats = {}
        jobs = await indexer.enqueue_book_index(
            session,
            queue,
            book_id,
            chapter_from=0,
            chapter_to=0,
            with_summary=False,
            stats=stats,
        )
        assert jobs == []
        assert stats["skipped_chapters"] == 1


async def test_summary_handler_skips_existing(monkeypatch):
    """已有摘要时不调模型：任务详情里明确写「跳过」，记账里不该多一条。"""
    await init_db()
    async with SessionLocal() as session:
        book_id, chapter_ids = await _book_with_chapters(session, "摘要跳过书")
        chapter_id = chapter_ids[0]
        session.add(ChapterSummary(chapter_id=chapter_id, book_id=book_id, summary="老摘要"))
        await session.commit()

        job = TaskJob(kind="summary", book_id=book_id, ref_id=chapter_id, status="running")
        await indexer.handle_summary(session, job)
        assert job.stage == "skip"
        assert "跳过" in job.detail


def test_index_endpoints(client):
    created = client.post(
        "/api/books",
        files={"file": ("索引接口.txt", (NOVEL + "接口专用").encode(), "text/plain")},
    )
    assert created.status_code == 201, created.text
    book_id = created.json()["id"]

    resp = client.post(f"/api/books/{book_id}/index", json={"with_summary": False})
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["enqueued"] >= 2
    assert body["by_kind"].get(indexer.KIND_CHUNK, 0) >= 2

    status_resp = client.get(f"/api/books/{book_id}/index/status")
    assert status_resp.status_code == 200
    status_body = status_resp.json()
    assert status_body["chapter_count"] >= 2
    assert "jobs" in status_body and "queued" in status_body["jobs"]
