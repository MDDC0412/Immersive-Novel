"""M5.1 回归：摘要 JSON 容错、无摘要时的规则场景、召回强度、任务进度。"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import delete, select

from app.db.models import Book, Chapter, ChapterSummary, Scene, Segment, TaskJob
from app.db.session import SessionLocal, init_db
from app.services.images import scenes as scene_service
from app.services.images import service as image_service
from app.services.indexing.summarize import _loads_json, parse_summary
from app.workers.queue import JobQueue, report


@pytest.fixture(autouse=True)
async def _clean():
    await init_db()
    async with SessionLocal() as session:
        for model in (TaskJob, Scene, Segment, Chapter, Book):
            await session.execute(delete(model))
        await session.commit()
    yield


async def _book_chapter(session, *, chars: int = 1000, segments: int = 10) -> tuple[Book, Chapter]:
    book = Book(
        title="规则场景测试",
        source_format="txt",
        file_path=f"uploads/{uuid.uuid4().hex}.txt",
        file_sha256=uuid.uuid4().hex,
    )
    session.add(book)
    await session.commit()
    await session.refresh(book)
    chapter = Chapter(book_id=book.id, idx=0, title="第一章", char_count=chars)
    session.add(chapter)
    await session.commit()
    await session.refresh(chapter)
    text = "山风掠过剑鞘。"
    session.add_all(
        [Segment(book_id=book.id, chapter_id=chapter.id, idx=i, text=text) for i in range(segments)]
    )
    await session.commit()
    return book, chapter


# --------------------------------------------------------------------------- #
# 摘要 JSON 容错
# --------------------------------------------------------------------------- #
def test_json_salvage_handles_fence_chatter_and_truncation():
    assert _loads_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert _loads_json('好的，下面是结果：{"summary": "x"} 希望有帮助') == {"summary": "x"}
    assert _loads_json('{"a": 1,}') == {"a": 1}
    assert _loads_json('{"a": {"b": 1}') == {"a": {"b": 1}}
    assert _loads_json("完全不是 JSON") is None


def test_parse_summary_accepts_repaired_output():
    result = parse_summary(
        '{"summary": "汪淼来了", "entities": {"new": []}, "scenes": []}',
        seg_min=0,
        seg_max=10,
    )
    assert result.summary == "汪淼来了"


# --------------------------------------------------------------------------- #
# 无摘要时的规则场景
# --------------------------------------------------------------------------- #
async def test_no_summary_falls_back_to_rule_scenes():
    async with SessionLocal() as session:
        book, chapter = await _book_chapter(session)
        added = await scene_service.sync_chapter(session, chapter.id)
        rows = list(await session.scalars(select(Scene).where(Scene.book_id == book.id)))

    assert added >= 2
    assert len(rows) == added
    assert all(row.style == "rule" for row in rows)
    assert all(row.prompt for row in rows)


async def test_short_chapter_has_no_fallback_scenes():
    async with SessionLocal() as session:
        book, chapter = await _book_chapter(session, chars=120, segments=2)
        added = await scene_service.sync_chapter(session, chapter.id)
        rows = list(await session.scalars(select(Scene).where(Scene.book_id == book.id)))

    assert added == 0
    assert rows == []


async def test_scene_api_explains_rule_source():
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    async with SessionLocal() as session:
        book, _chapter = await _book_chapter(session)
        book_id = book.id

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://unit") as client:
        response = await client.get(f"/api/books/{book_id}/chapters/0/scenes")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["has_summary"] is False
    assert body["scene_source"] == "rule"
    assert body["char_count"] == 1000
    assert len(body["scenes"]) >= 2


async def test_prefetch_without_summary_uses_rule_scenes():
    """没做摘要的长章也能入队出图，而不是被「场景不足」挡掉。"""
    await init_db()
    image_service.install()
    async with SessionLocal() as session:
        book, chapter = await _book_chapter(session)
        queue = JobQueue(SessionLocal)
        stats: dict[str, int] = {}
        jobs, _skipped = await image_service.prefetch_chapters(
            session,
            queue,
            book.id,
            [chapter.idx],
            per_chapter_max=1,
            stats=stats,
        )
        scenes = list(await session.scalars(select(Scene).where(Scene.book_id == book.id)))

    assert len(jobs) == 1
    assert stats["enqueued"] == 1
    assert scenes and scenes[0].style == "rule"
    assert scenes[0].image_status == "queued"


async def test_short_chapter_with_model_scenes_can_generate():
    """开篇那种 94 字的章，只要模型给了场景，就不该被字数门槛拦掉。"""
    await init_db()
    image_service.install()
    async with SessionLocal() as session:
        book, chapter = await _book_chapter(session, chars=94, segments=2)
        session.add(
            ChapterSummary(
                chapter_id=chapter.id,
                book_id=book.id,
                summary="开篇",
                scenes_json='[{"para_range": [0, 0], "beat": "题名", "visual_prompt": "title card"}]',
            )
        )
        await session.commit()

        queue = JobQueue(SessionLocal)
        stats: dict[str, int] = {}
        jobs, _skipped = await image_service.prefetch_chapters(
            session,
            queue,
            book.id,
            [chapter.idx],
            per_chapter_max=1,
            stats=stats,
        )

    assert len(jobs) == 1
    assert stats["enqueued"] == 1


# --------------------------------------------------------------------------- #
# 召回强度（按会话保存）
# --------------------------------------------------------------------------- #
async def test_chat_retrieval_roundtrip():
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://unit") as client:
        created = await client.post(
            "/api/chats",
            json={
                "book_id": None,
                "mode": "global",
                "retrieval": {"vector_k": 11, "bm25_k": 12, "rerank_n": 7},
            },
        )
        assert created.status_code == 201, created.text
        chat = created.json()
        assert chat["retrieval"] == {"vector_k": 11, "bm25_k": 12, "rerank_n": 7}

        patched = await client.patch(
            f"/api/chats/{chat['id']}",
            json={"retrieval": {"vector_k": 40, "bm25_k": 45, "rerank_n": 30}},
        )
        assert patched.status_code == 200
        assert patched.json()["retrieval"]["vector_k"] == 40

        fetched = await client.get(f"/api/chats/{chat['id']}")
        assert fetched.json()["retrieval"]["rerank_n"] == 30


# --------------------------------------------------------------------------- #
# 任务进度
# --------------------------------------------------------------------------- #
async def test_report_updates_progress_and_finish_sets_100():
    await init_db()
    async with SessionLocal() as session:
        job = TaskJob(kind="unit-progress", status="running", progress=0)
        session.add(job)
        await session.commit()
        await session.refresh(job)

        await report(session, job, progress=42, stage="embed", detail="12/30 块")
        await session.refresh(job)
        assert job.progress == 42
        assert job.stage == "embed"
        assert job.detail == "12/30 块"

    async def handler(session, row):
        del session, row

    from app.workers.queue import register

    register("unit-progress", handler)
    queue = JobQueue(SessionLocal, concurrency=1)
    async with SessionLocal() as session:
        queued = await queue.enqueue(session, "unit-progress", ref_id=990001)
    await queue.start()
    try:
        for _ in range(200):
            async with SessionLocal() as session:
                row = await session.get(TaskJob, queued.id)
                if row is not None and row.status == "done":
                    assert row.progress == 100
                    return
            await asyncio.sleep(0.02)
        raise AssertionError("任务没有在预期时间内完成")
    finally:
        await queue.stop()
