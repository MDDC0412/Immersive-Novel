"""索引编排：分块与「入队 / 进度」接口。

不联网：摘要与向量化在别的用例里用假实现覆盖，这里只验机制。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app.core.errors import AppError
from app.db.models import (
    Book,
    Chapter,
    ChapterSummary,
    Chunk,
    ChunkVector,
    Provider,
    Segment,
    TaskJob,
)
from app.db.session import SessionLocal, init_db
from app.main import app
from app.services.images import scenes as scene_service
from app.services.indexing import indexer, summary_import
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


async def test_lite_summary_writes_only_summary_and_keeps_scenes(
    monkeypatch,
):
    """轻量摘要：用 lite 提示词、只更新梗概，不擦掉已有的场景/人物增量。"""
    from app.schemas.providers import ProviderIn
    from app.services import providers as provider_service
    from app.services.indexing.summarize import SummaryResult

    await init_db()
    async with SessionLocal() as session:
        await session.execute(delete(Provider).where(Provider.kind == "llm"))
        await provider_service.create_provider(
            session,
            ProviderIn(
                kind="llm",
                name="轻量摘要测试",
                protocol="openai",
                base_url="http://127.0.0.1:1/v1",
                model="fake-llm",
                api_key="x",
                is_default=True,
            ),
        )
        book_id, chapter_ids = await _book_with_chapters(session, "轻量摘要书")
        chapter_id = chapter_ids[0]
        scenes_json = '[{"para_range": [0, 1], "beat": "旧场景", "visual_prompt": "old"}]'
        existing = ChapterSummary(
            chapter_id=chapter_id,
            book_id=book_id,
            summary="旧摘要",
            entities_json='{"new": [{"name": "旧人物"}]}',
            scenes_json=scenes_json,
            prompt_key="chapter_summary",
        )
        session.add(existing)
        await session.commit()

        captured: dict[str, object] = {}

        async def fake_summarize(spec, title, paragraphs, **kwargs):
            del spec, title, paragraphs
            captured["system"] = kwargs.get("system_prompt")
            return SummaryResult(
                summary="轻量后的摘要", tokens_in=100, tokens_out=50, model="fake-llm"
            )

        monkeypatch.setattr(indexer, "summarize_chapter", fake_summarize)
        job = TaskJob(
            kind="summary",
            book_id=book_id,
            ref_id=chapter_id,
            status="running",
            payload_json='{"summary_mode": "lite", "force": true}',
        )
        await indexer.handle_summary(session, job)
        await session.refresh(existing)

        assert existing.summary == "轻量后的摘要"
        assert existing.prompt_key == "chapter_summary_lite"
        # 旧的人物/场景增量不能被空列表覆盖，否则角色卡与场景卡会一起消失
        assert "旧人物" in existing.entities_json
        assert existing.scenes_json == scenes_json
        assert "不要列人物" in str(captured["system"])


def test_summary_mode_of_payload():
    lite = TaskJob(kind="summary", payload_json='{"summary_mode": "lite"}')
    full = TaskJob(kind="summary", payload_json="{}")
    assert indexer._summary_mode_of(lite) == "lite"
    assert indexer._summary_mode_of(full) == "full"


async def test_import_summaries_by_marker_keeps_scenes():
    """带章号导入：按章号落位；覆盖时只换梗概，不擦已有场景/人物增量。"""
    await init_db()
    async with SessionLocal() as session:
        book_id, chapter_ids = await _book_with_chapters(session, "导入梗概书")
        scenes_json = '[{"para_range": [0, 1], "beat": "旧场景"}]'
        existing = ChapterSummary(
            chapter_id=chapter_ids[0],
            book_id=book_id,
            summary="旧梗概",
            entities_json='{"new": [{"name": "旧人物"}]}',
            scenes_json=scenes_json,
        )
        session.add(existing)
        await session.commit()

        result = await summary_import.import_summaries(
            session,
            await session.get(Book, book_id),
            text="第1章：新梗概一\n第2章\n新梗概二第二行\n第3章：新梗概三",
            chapter_from=0,
            chapter_to=2,
            overwrite=True,
        )
        await session.refresh(existing)
        rows = list(
            await session.scalars(
                select(ChapterSummary)
                .where(ChapterSummary.book_id == book_id)
                .order_by(ChapterSummary.chapter_id)
            )
        )

    assert result.parsed == 3
    assert result.imported == 3
    assert existing.summary == "新梗概一"
    assert existing.scenes_json == scenes_json, "导入不该擦掉已有的场景"
    assert "旧人物" in existing.entities_json
    assert {row.summary for row in rows} == {"新梗概一", "新梗概二第二行", "新梗概三"}


async def test_import_summaries_sequential_and_skip_existing():
    """不带章号：按空行分段、从起始章顺序对应；默认不覆盖已有摘要。"""
    await init_db()
    async with SessionLocal() as session:
        book_id, chapter_ids = await _book_with_chapters(session, "顺序导入书")
        session.add(ChapterSummary(chapter_id=chapter_ids[1], book_id=book_id, summary="已有梗概"))
        await session.commit()

        first = await summary_import.import_summaries(
            session,
            await session.get(Book, book_id),
            text="顺序梗概甲\n\n顺序梗概乙",
            chapter_from=1,
            chapter_to=2,
            overwrite=False,
        )
        assert first.imported == 1, "第一章已有摘要，默认跳过"
        assert first.skipped_existing == 1

        second = await summary_import.import_summaries(
            session,
            await session.get(Book, book_id),
            text="顺序梗概甲\n\n顺序梗概乙",
            chapter_from=1,
            chapter_to=2,
            overwrite=True,
        )
        rows = list(
            await session.scalars(select(ChapterSummary).where(ChapterSummary.book_id == book_id))
        )

    assert second.imported == 2
    assert {row.summary for row in rows} == {"顺序梗概甲", "顺序梗概乙"}


async def test_import_summaries_out_of_range_is_counted():
    await init_db()
    async with SessionLocal() as session:
        book_id, _ = await _book_with_chapters(session, "越界导入书")
        result = await summary_import.import_summaries(
            session,
            await session.get(Book, book_id),
            text="第99章：不存在的章",
            chapter_from=0,
            chapter_to=2,
        )
    assert result.imported == 0
    assert result.out_of_range == 1


async def test_import_summaries_rejects_chapter_from_beyond_book():
    """起始章越界必须报错：不能因为「全文」的上界取最后一章就被 sorted 换成末章、静默落位。"""
    await init_db()
    async with SessionLocal() as session:
        book_id, _ = await _book_with_chapters(session, "起始章越界书")
        with pytest.raises(AppError):
            await summary_import.import_summaries(
                session,
                await session.get(Book, book_id),
                text="某章梗概",
                chapter_from=99,
                chapter_to=None,
            )


async def test_import_summaries_all_scope_covers_whole_book():
    """`chapter_to=None` = 「全文」：上界是这本书的最后一章，不是起始章。"""
    await init_db()
    async with SessionLocal() as session:
        book_id, _ = await _book_with_chapters(session, "全文导入书")
        result = await summary_import.import_summaries(
            session,
            await session.get(Book, book_id),
            text="全文甲\n\n全文乙\n\n全文丙",
            chapter_from=0,
            chapter_to=None,
        )
        rows = list(
            await session.scalars(select(ChapterSummary).where(ChapterSummary.book_id == book_id))
        )

    assert result.chapter_to == 2, "全文的上界应该是最后一章的索引"
    assert result.imported == 3, "全文导入必须覆盖整本书，不能只写第 1 章"
    assert result.out_of_range == 0
    assert {row.summary for row in rows} == {"全文甲", "全文乙", "全文丙"}


async def test_import_summaries_duplicate_chapter_in_one_batch_does_not_rollback():
    """同一批里两条指向同一章：暂存行也算「已存在」，不能插两次主键把整批回滚。"""
    await init_db()
    async with SessionLocal() as session:
        book_id, _ = await _book_with_chapters(session, "重复章号书")
        result = await summary_import.import_summaries(
            session,
            await session.get(Book, book_id),
            text="第1章：甲\n第1章：乙\n第2章：丙",
            chapter_from=0,
            chapter_to=2,
        )
        rows = list(
            await session.scalars(select(ChapterSummary).where(ChapterSummary.book_id == book_id))
        )

    assert result.imported == 2
    assert result.skipped_existing == 1, "第二条同章号应当被跳过，而不是撞主键"
    assert {row.summary for row in rows} == {"甲", "丙"}


async def test_import_summaries_unmatched_counts_entries_not_chapters():
    """同章多条 + overwrite：imported 按章算（1），unmatched 按条目算（0），不能互相污染。"""
    await init_db()
    async with SessionLocal() as session:
        book_id, _ = await _book_with_chapters(session, "重复覆盖书")
        result = await summary_import.import_summaries(
            session,
            await session.get(Book, book_id),
            text="第1章：丙\n第1章：丁",
            chapter_from=0,
            chapter_to=2,
            overwrite=True,
        )
        row = await session.scalar(select(ChapterSummary).where(ChapterSummary.book_id == book_id))

    assert result.imported == 1, "只写了一章"
    assert result.unmatched == 0, "两条都有归属，不该算成未匹配"
    assert row is not None and row.summary == "丁", "覆盖时后一条生效"


async def test_bm25_repair_when_previous_job_is_done_or_canceled():
    """分块与向量都齐、只剩倒排是残的：`done` 与 `canceled` 都要能被「开始 / 继续」补建。"""
    await init_db()
    register(indexer.KIND_CHUNK, indexer.handle_chunk)
    register(indexer.KIND_EMBED, indexer.handle_embed)
    register(indexer.KIND_SUMMARY, indexer.handle_summary)
    register(indexer.KIND_BOOK_SUMMARY, indexer.handle_book_summary)
    register(indexer.KIND_BM25, indexer.handle_bm25)

    async with SessionLocal() as session:
        await session.execute(delete(TaskJob))
        await session.commit()
        book_id, chapter_ids = await _book_with_chapters(session, "倒排修补书")

        # 先造出「分块与向量都齐」的状态，后面就不会再排 chunk / embed，只看倒排
        for chapter_id in chapter_ids:
            await indexer.handle_chunk(
                session, TaskJob(kind="chunk", book_id=book_id, ref_id=chapter_id, status="running")
            )
            chunks = list(
                await session.scalars(select(Chunk).where(Chunk.chapter_id == chapter_id))
            )
            for chunk in chunks:
                session.add(ChunkVector(chunk_id=chunk.id, dim=2, vec=b"\x00" * 8, norm=0.0))
            await session.commit()

        queue = JobQueue(SessionLocal)
        first = await indexer.enqueue_book_index(session, queue, book_id, with_summary=False)
        assert [job.kind for job in first] == [indexer.KIND_BM25], "只剩倒排要补"

        # 分块变了（force 重来）时，done 的倒排必须作废重排，否则新块进不了关键词检索
        job = await session.get(TaskJob, first[0].id)
        job.status = "done"
        await session.commit()
        forced = await indexer.enqueue_book_index(
            session, queue, book_id, with_summary=False, force=True
        )
        bm25_forced = [j for j in forced if j.kind == indexer.KIND_BM25]
        assert len(bm25_forced) == 1, "分块重做必须重建倒排"
        assert bm25_forced[0].id != first[0].id, "done 的倒排不能复用"

        # 把这一轮排出来的分块任务收尾，下一轮就只剩「倒排被取消」这一件事
        await session.execute(
            TaskJob.__table__.update().where(TaskJob.id != bm25_forced[0].id).values(status="done")
        )
        await session.commit()

        # 被用户取消的倒排也是残的：没有分块工作可做时，照样要能补
        job = await session.get(TaskJob, bm25_forced[0].id)
        job.status = "canceled"
        await session.commit()
        repaired = await indexer.enqueue_book_index(session, queue, book_id, with_summary=False)
        bm25_repaired = [j for j in repaired if j.kind == indexer.KIND_BM25]
        assert len(bm25_repaired) == 1, "被取消的倒排也要补"
        assert bm25_repaired[0].id not in {first[0].id, bm25_forced[0].id}


async def test_summary_skip_repairs_missing_scenes():
    """摘要行已在、场景行缺失（上次同步失败）：重试只补场景，不再调一次模型。"""
    await init_db()
    async with SessionLocal() as session:
        book_id, chapter_ids = await _book_with_chapters(session, "补场景书")
        chapter_id = chapter_ids[0]
        session.add(
            ChapterSummary(
                chapter_id=chapter_id,
                book_id=book_id,
                summary="已有梗概",
                scenes_json='[{"para_range": [0, 1], "beat": "雾", "visual_prompt": "foggy"}]',
                prompt_key="chapter_summary",
            )
        )
        job = TaskJob(kind="summary", book_id=book_id, ref_id=chapter_id, status="running")
        session.add(job)
        await session.commit()

        # 没有配置 LLM：真要走模型这条路会直接抛 CAPABILITY_MISSING
        await indexer.handle_summary(session, job)
        rows = await scene_service.list_for_chapter(session, chapter_id)

    assert len(rows) == 1, "跳过路径应当把缺失的场景补齐"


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
