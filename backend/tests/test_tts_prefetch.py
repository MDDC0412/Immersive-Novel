"""TTS 预生成范围、强确认、音频保留与清理。"""

from __future__ import annotations

import asyncio
import os
import time
import uuid

import pytest
from sqlalchemy import delete, select

from app.core import paths
from app.core.errors import AppError, ErrorCode
from app.db.models import (
    AppSetting,
    Book,
    Budget,
    Chapter,
    Provider,
    ReadingProgress,
    Segment,
    TaskJob,
    UsageEvent,
    Utterance,
    VoiceProfile,
)
from app.db.session import SessionLocal, init_db
from app.services import library
from app.services import settings as setting_service
from app.services.tts import edge, prefetch, retention, voices
from app.services.tts import service as tts_service
from app.workers.queue import JobQueue


@pytest.fixture(autouse=True)
async def _clean():
    await init_db()
    async with SessionLocal() as session:
        for model in (
            TaskJob,
            Utterance,
            ReadingProgress,
            VoiceProfile,
            UsageEvent,
            Budget,
            Provider,
            AppSetting,
            Segment,
            Chapter,
            Book,
        ):
            await session.execute(delete(model))
        await session.commit()
    yield


async def _book_with_chapters(session, count: int = 3, chars: int = 1000) -> list[Chapter]:
    book = Book(
        title="预生成测试",
        source_format="txt",
        file_path=f"uploads/{uuid.uuid4().hex}.txt",
        file_sha256=uuid.uuid4().hex,
        chapter_count=count,
    )
    session.add(book)
    await session.commit()
    await session.refresh(book)

    chapters = []
    for idx in range(count):
        chapter = Chapter(
            book_id=book.id,
            idx=idx,
            title=f"第 {idx} 章",
            char_count=chars,
        )
        session.add(chapter)
        await session.commit()
        await session.refresh(chapter)
        session.add(Segment(book_id=book.id, chapter_id=chapter.id, idx=0, text="第一句。第二句。"))
        chapters.append(chapter)
    await session.commit()
    return chapters


# --------------------------------------------------------------------------- #
# 范围解析
# --------------------------------------------------------------------------- #
async def test_scope_current_and_next_n():
    async with SessionLocal() as session:
        chapters = await _book_with_chapters(session, count=6)
        book_id = chapters[0].book_id
        session.add(ReadingProgress(book_id=book_id, chapter_id=chapters[2].id, chapter_idx=2))
        await session.commit()

        current = await prefetch.resolve_plan(session, book_id, scope="current")
        following = await prefetch.resolve_plan(session, book_id, scope="next_n", next_n=2)

    assert [item.idx for item in current.chapters] == [2]
    assert [item.idx for item in following.chapters] == [2, 3, 4]


async def test_scope_range_and_all():
    async with SessionLocal() as session:
        chapters = await _book_with_chapters(session, count=4)
        book_id = chapters[0].book_id
        ranged = await prefetch.resolve_plan(
            session, book_id, scope="range", chapter_from=1, chapter_to=3
        )
        everything = await prefetch.resolve_plan(session, book_id, scope="all")

    assert [item.idx for item in ranged.chapters] == [1, 2, 3]
    assert len(everything.chapters) == 4


async def test_more_than_five_chapters_requires_risk_ack():
    async with SessionLocal() as session:
        chapters = await _book_with_chapters(session, count=6)
        book_id = chapters[0].book_id
        plan = await prefetch.resolve_plan(session, book_id, scope="all")

        with pytest.raises(AppError) as exc:
            prefetch.check_risk(plan, "")
        assert exc.value.code == ErrorCode.PREFETCH_RISK_UNCONFIRMED

        prefetch.check_risk(plan, "我已知晓风险")  # 不抛就是通过


async def test_prefetch_enqueues_jobs_with_priority():
    prefetch.install()
    async with SessionLocal() as session:
        chapters = await _book_with_chapters(session, count=3)
        book_id = chapters[0].book_id
        session.add(ReadingProgress(book_id=book_id, chapter_id=chapters[0].id, chapter_idx=0))
        await session.commit()

        queue = JobQueue(SessionLocal)
        result = await prefetch.prefetch(session, queue, book_id, scope="next_n", next_n=1)
        jobs = list(await session.scalars(select(TaskJob).order_by(TaskJob.priority)))

    assert result["chapters"] == 2
    assert [job.priority for job in jobs] == [0, 1]
    assert all(job.kind == "tts" for job in jobs)


# --------------------------------------------------------------------------- #
# 清理
# --------------------------------------------------------------------------- #
async def _utterance_with_audio(session, chapter: Chapter, idx: int, size: int, age_days: int):
    target_dir = paths.audio_dir() / str(chapter.book_id) / str(chapter.id)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{idx}.mp3"
    target.write_bytes(b"x" * size)
    old = time.time() - age_days * 86400
    os.utime(target, (old, old))

    utterance = Utterance(
        book_id=chapter.book_id,
        chapter_id=chapter.id,
        seg_idx=0,
        idx=idx,
        text="一句话。",
        audio_path=paths.rel_to_data(target),
        audio_format="mp3",
        audio_bytes=size,
        duration_ms=1000,
        status="ready",
    )
    session.add(utterance)
    await session.commit()
    await session.refresh(utterance)
    return utterance, target


async def test_cleanup_respects_days_and_current_chapter():
    async with SessionLocal() as session:
        chapters = await _book_with_chapters(session, count=2)
        # 当前章是第 1 章：它的音频再旧也不能删
        session.add(
            ReadingProgress(book_id=chapters[0].book_id, chapter_id=chapters[1].id, chapter_idx=1)
        )
        await session.commit()
        await setting_service.set(session, "audio_keep_days", "30")

        current, current_file = await _utterance_with_audio(session, chapters[1], 0, 100, 90)
        old, old_file = await _utterance_with_audio(session, chapters[0], 0, 100, 90)
        fresh, fresh_file = await _utterance_with_audio(session, chapters[1], 1, 100, 1)

        result = await retention.cleanup(session)
        await session.refresh(current)
        await session.refresh(old)

    assert result["deleted_files"] == 1
    assert old.audio_path is None
    assert not old_file.exists()
    assert current.audio_path is not None and current_file.exists()
    assert fresh.audio_path is not None and fresh_file.exists()
    assert result["skipped_current"] == 2


async def test_cleanup_dry_run_does_not_delete():
    async with SessionLocal() as session:
        chapters = await _book_with_chapters(session, count=1)
        await setting_service.set(session, "audio_keep_days", "1")
        utterance, target = await _utterance_with_audio(session, chapters[0], 0, 100, 10)

        result = await retention.cleanup(session, dry_run=True)
        await session.refresh(utterance)

    assert result["deleted_files"] == 1
    assert utterance.audio_path is not None
    assert target.exists()


async def test_cleanup_disk_cap_evicts_oldest():
    async with SessionLocal() as session:
        chapters = await _book_with_chapters(session, count=1)
        await setting_service.set(session, "audio_keep_days", "3650")
        await setting_service.set(session, "audio_disk_cap_mb", "1")
        # 1 MB 上限，两个 0.7 MB：必须删掉更旧的那个
        first, first_file = await _utterance_with_audio(session, chapters[0], 0, 700_000, 10)
        second, second_file = await _utterance_with_audio(session, chapters[0], 1, 700_000, 1)
        await setting_service.set(session, "audio_keep_current_chapter", "0")

        result = await retention.cleanup(session)
        await session.refresh(first)
        await session.refresh(second)

    assert result["deleted_files"] == 1
    assert first.audio_path is None
    assert not first_file.exists()
    assert second.audio_path is not None and second_file.exists()


async def test_handle_tts_synthesizes_all_sentences(monkeypatch):
    async with SessionLocal() as session:
        chapters = await _book_with_chapters(session, count=1)
        chapter = chapters[0]
        seen: list[int] = []

        async def fake_ensure(session, utterance, **kwargs):
            seen.append(utterance.idx)
            utterance.audio_path = (
                f"audio/{utterance.book_id}/{utterance.chapter_id}/{utterance.idx}.mp3"
            )
            utterance.status = "ready"
            await session.commit()
            return paths.data_dir() / utterance.audio_path

        monkeypatch.setattr(tts_service, "ensure_audio", fake_ensure)
        job = TaskJob(kind="tts", book_id=chapter.book_id, ref_id=chapter.id, status="running")
        await prefetch.handle_tts(session, job)

    assert seen == [0, 1]


async def test_prefetch_requeues_finished_chapter_when_audio_missing():
    """已完成的任务不能挡住「音色换了要重合成」：必须再排一个新任务。"""
    prefetch.install()
    async with SessionLocal() as session:
        chapters = await _book_with_chapters(session, count=1)
        chapter = chapters[0]
        session.add(TaskJob(kind="tts", book_id=chapter.book_id, ref_id=chapter.id, status="done"))
        await session.commit()

        queue = JobQueue(SessionLocal)
        result = await prefetch.prefetch(session, queue, chapter.book_id, scope="current")
        jobs = list(
            await session.scalars(select(TaskJob).where(TaskJob.kind == "tts").order_by(TaskJob.id))
        )

    assert result["enqueued"] == 1
    assert result["skipped"] == 0
    assert len(jobs) == 2
    assert jobs[-1].status == "queued"


async def test_prefetch_skips_chapter_already_ready(monkeypatch):
    prefetch.install()

    async def fake_needs(session, chapter):
        return False

    monkeypatch.setattr(tts_service, "chapter_needs_audio", fake_needs)
    async with SessionLocal() as session:
        chapters = await _book_with_chapters(session, count=1)
        chapter = chapters[0]
        session.add(TaskJob(kind="tts", book_id=chapter.book_id, ref_id=chapter.id, status="done"))
        await session.commit()

        queue = JobQueue(SessionLocal)
        result = await prefetch.prefetch(session, queue, chapter.book_id, scope="current")

    assert result["enqueued"] == 0
    assert result["skipped"] == 1


async def test_handle_tts_runs_sentences_in_parallel(monkeypatch):
    """任务里带 concurrency 时，一批句子要真的同时在跑（每句仍是独立会话/独立音频）。"""
    async with SessionLocal() as session:
        chapters = await _book_with_chapters(session, count=1)
        chapter = chapters[0]
        job = TaskJob(
            kind="tts",
            book_id=chapter.book_id,
            ref_id=chapter.id,
            status="running",
            payload_json='{"concurrency": 2}',
        )
        session.add(job)
        await session.commit()
        await session.refresh(job)

        active = 0
        peak = 0
        seen: list[int] = []

        async def fake_ensure(worker, utterance, **kwargs):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            seen.append(utterance.idx)
            await asyncio.sleep(0.05)
            utterance.status = "ready"
            await worker.commit()
            active -= 1

        monkeypatch.setattr(tts_service, "ensure_audio", fake_ensure)
        await prefetch.handle_tts(session, job)

    assert peak >= 2, "两句应该同时在合成，而不是一句等一句"
    assert sorted(seen) == [0, 1]


async def test_handle_tts_stops_after_cancel(monkeypatch):
    """取消正在跑的朗读任务要真的停下来：否则用户以为不花钱了，实际还在合成。"""
    async with SessionLocal() as session:
        chapters = await _book_with_chapters(session, count=1)
        chapter = chapters[0]
        job = TaskJob(kind="tts", book_id=chapter.book_id, ref_id=chapter.id, status="running")
        session.add(job)
        await session.commit()
        await session.refresh(job)

        seen: list[int] = []

        async def fake_ensure(session, utterance, **kwargs):
            seen.append(utterance.idx)
            job.status = "canceled"
            await session.commit()
            return paths.data_dir() / "audio" / "stub.mp3"

        monkeypatch.setattr(tts_service, "ensure_audio", fake_ensure)
        await prefetch.handle_tts(session, job)

    assert seen == [0], "取消后不应继续合成后面的句子"


async def test_ensure_audio_replaces_audio_from_another_voice(monkeypatch):
    """换音色后旧音频必须作废：文件名带音色指纹，旧命名的文件一律视为失配。"""
    async with SessionLocal() as session:
        chapters = await _book_with_chapters(session, count=1)
        chapter = chapters[0]
        segments = await library.get_segments(session, chapter.id)
        items = await tts_service.prepare_chapter(session, chapter, segments)
        item = items[0]

        # 模拟旧实现留下的音频：文件名只有 idx，不知道是哪个音色合成的
        directory = paths.audio_dir() / str(chapter.book_id) / str(chapter.id)
        directory.mkdir(parents=True, exist_ok=True)
        old = directory / f"{item.idx}.mp3"
        old.write_bytes(b"old")
        item.audio_path = paths.rel_to_data(old)
        item.audio_format = "mp3"
        item.status = "ready"
        item.voice = edge.DEFAULT_VOICE
        await session.commit()

        calls: list[str] = []

        async def fake_synth(text: str, voice: str = "", rate: str = "+0%"):
            calls.append(voice)
            return b"new", 1000

        monkeypatch.setattr(edge, "available", lambda: True)
        monkeypatch.setattr(edge, "synthesize", fake_synth)

        target = await tts_service.ensure_audio(session, item)
        assert calls == [edge.DEFAULT_VOICE], "旧音色的缓存必须重合成"
        assert not old.exists(), "旧文件应被清掉，不能留两份"
        assert target.exists()

        # 同音色再取一次：命中缓存，不再合成
        again = await tts_service.ensure_audio(session, item)
        assert again == target
        assert len(calls) == 1

        # 换旁白音色 → 再取一次必须重新合成
        narrator = (await voices.ensure_defaults(session, chapter.book_id))[0]
        narrator.voice_id = "zh-CN-XiaoxiaoNeural"
        await session.commit()
        await tts_service.ensure_audio(session, item)
        assert calls == [edge.DEFAULT_VOICE, "zh-CN-XiaoxiaoNeural"]


# --------------------------------------------------------------------------- #
# 设置接口
# --------------------------------------------------------------------------- #
async def test_settings_api_roundtrip():
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://unit") as client:
        initial = await client.get("/api/settings")
        assert initial.status_code == 200, initial.text
        assert initial.json()["audio_keep_days"] == 30

        updated = await client.put(
            "/api/settings", json={"audio_keep_days": 7, "prefetch_scope": "next_n"}
        )
        assert updated.status_code == 200
        assert updated.json()["audio_keep_days"] == 7
        assert updated.json()["prefetch_scope"] == "next_n"

        preview = await client.post("/api/settings/cleanup?dry_run=true")
        assert preview.status_code == 200
        assert preview.json()["dry_run"] is True
