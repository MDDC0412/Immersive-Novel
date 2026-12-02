"""阅读进度：落库、只进不退、陪读边界的来源。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete

from app.core.errors import AppError
from app.db.models import ReadingProgress
from app.db.session import SessionLocal, init_db
from app.main import app
from app.services import progress as progress_service

NOVEL = (
    "第一章 山雨\n\n山道走到尽头，雾就浓了。\n\n"
    "第二章 夜灯\n\n两盏灯笼浮在半空。\n\n第三章 山门\n\n「来者何人。」\n"
)


async def _make_book(session, title: str) -> int:
    """建一本只有三章的书（走真实切章，别另造假数据）。"""
    from app.db.models import Book, Chapter
    from app.services.ingest.chapter_split import split_chapters

    book = Book(
        title=title,
        source_format="txt",
        file_path=f"uploads/{title}.txt",
        file_sha256=f"sha-progress-{title}",
        chapter_count=0,
    )
    session.add(book)
    await session.flush()
    for idx, raw in enumerate(split_chapters(NOVEL)):
        session.add(
            Chapter(
                book_id=book.id,
                idx=idx,
                title=raw.title,
                char_start=raw.char_start,
                char_end=raw.char_end,
            )
        )
    await session.commit()
    return book.id


async def test_save_and_read_progress():
    await init_db()
    async with SessionLocal() as session:
        book_id = await _make_book(session, "进度书A")
        assert await progress_service.get_progress(session, book_id) is None

        row = await progress_service.save_progress(
            session, book_id, chapter_idx=1, utterance_idx=7, mode="audio", audio_ms=1234
        )
        assert row.chapter_idx == 1
        assert row.utterance_idx == 7
        assert row.mode == "audio"

        again = await progress_service.get_progress(session, book_id)
        assert again is not None and again.chapter_idx == 1


async def test_progress_never_goes_backwards():
    """只进不退：切章/后退/误触都不能把进度改小，否则剧透防线会失效。"""
    await init_db()
    async with SessionLocal() as session:
        book_id = await _make_book(session, "进度书B")
        await progress_service.save_progress(session, book_id, chapter_idx=2, utterance_idx=3)

        row = await progress_service.save_progress(session, book_id, chapter_idx=0, utterance_idx=0)
        assert row.chapter_idx == 2, "回退写入应当被忽略"
        assert row.utterance_idx == 3

        # 同章内句号可以前进
        row = await progress_service.save_progress(session, book_id, chapter_idx=2, utterance_idx=9)
        assert row.utterance_idx == 9


async def test_progress_rejects_unknown_chapter():
    await init_db()
    async with SessionLocal() as session:
        book_id = await _make_book(session, "进度书C")
        with pytest.raises(AppError) as exc:
            await progress_service.save_progress(session, book_id, chapter_idx=99)
        assert "章节不存在" in exc.value.message


def test_progress_endpoints():
    with TestClient(app) as client:
        created = client.post(
            "/api/books",
            files={"file": ("进度接口.txt", (NOVEL + "接口专用进度").encode(), "text/plain")},
        )
        assert created.status_code == 201, created.text
        book_id = created.json()["id"]

        empty = client.get(f"/api/books/{book_id}/progress").json()
        assert empty["exists"] is False
        assert empty["chapter_idx"] == 0

        put = client.put(
            f"/api/books/{book_id}/progress",
            json={"chapter_idx": 1, "utterance_idx": 4, "mode": "text"},
        )
        assert put.status_code == 200, put.text
        body = put.json()
        assert body["exists"] is True
        assert body["chapter_idx"] == 1
        assert body["utterance_idx"] == 4
        assert body["updated_at"] is not None

        fetched = client.get(f"/api/books/{book_id}/progress").json()
        assert fetched["chapter_idx"] == 1


async def test_manual_mark_can_go_backwards():
    """手动「读到这儿」允许把进度调回去；普通写入仍然只进不退。"""
    await init_db()
    async with SessionLocal() as session:
        book_id = await _make_book(session, "进度书手动")
        await progress_service.save_progress(session, book_id, chapter_idx=2)
        row = await progress_service.save_progress(
            session, book_id, chapter_idx=0, seg_id=3, mode="manual", force=True
        )
        assert row.chapter_idx == 0
        assert row.seg_id == 3

        # 没有 force 的普通写入不能倒退：先正常前进到 1，再写 0 应被忽略
        row = await progress_service.save_progress(session, book_id, chapter_idx=1)
        assert row.chapter_idx == 1
        row = await progress_service.save_progress(session, book_id, chapter_idx=0)
        assert row.chapter_idx == 1
        await session.execute(delete(ReadingProgress).where(ReadingProgress.book_id == book_id))
        await session.commit()


async def test_progress_cascades_on_book_delete(wait_job):
    """删书时进度必须一起走（AGENTS.md §4.3：删书级联一处不许漏）。"""
    await init_db()
    async with SessionLocal() as session:
        book_id = await _make_book(session, "进度书D")
        await progress_service.save_progress(session, book_id, chapter_idx=1)

    with TestClient(app) as client:
        response = client.delete(f"/api/books/{book_id}")
        assert response.status_code == 202
        assert wait_job(client, response.json()["job_id"])["status"] == "done"

    async with SessionLocal() as session:
        left = await session.get(ReadingProgress, book_id)
        assert left is None
        await session.execute(delete(ReadingProgress).where(ReadingProgress.book_id == book_id))
        await session.commit()
