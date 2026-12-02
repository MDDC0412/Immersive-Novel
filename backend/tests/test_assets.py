"""产出物管理：列表、删除（文件 + 数据库）、孤儿扫描。

测试数据直接落在 conftest 指定的临时 data/ 下。
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import delete, select

from app.core import paths
from app.db.models import (
    Book,
    Chapter,
    Entity,
    ImageAsset,
    Scene,
    Segment,
    Utterance,
    VoiceProfile,
)
from app.db.session import SessionLocal, init_db
from app.services import assets
from app.services.tts import voices as voice_service


@pytest.fixture(autouse=True)
async def _clean():
    await init_db()
    async with SessionLocal() as session:
        for model in (ImageAsset, Scene, Utterance, VoiceProfile, Entity, Segment, Chapter, Book):
            await session.execute(delete(model))
        await session.commit()
    yield


async def _book(session) -> Book:
    book = Book(
        title="产出物测试",
        source_format="txt",
        file_path=f"uploads/{uuid.uuid4().hex}.txt",
        file_sha256=uuid.uuid4().hex,
    )
    session.add(book)
    await session.commit()
    await session.refresh(book)
    return book


def _write(relative: str, content: bytes = b"x" * 32) -> str:
    target = paths.data_dir() / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    return paths.rel_to_data(target)


async def test_delete_image_removes_file_and_clears_scene():
    async with SessionLocal() as session:
        book = await _book(session)
        chapter = Chapter(book_id=book.id, idx=0, title="第一章")
        session.add(chapter)
        await session.commit()
        await session.refresh(chapter)

        relative = _write(f"images/{book.id}/ch0000_s00.png")
        scene = Scene(
            book_id=book.id,
            chapter_id=chapter.id,
            idx=0,
            image_path=relative,
            image_status="ready",
        )
        session.add(scene)
        await session.commit()
        await session.refresh(scene)
        asset = ImageAsset(scene_id=scene.id, book_id=book.id, path=relative, is_current=True)
        session.add(asset)
        await session.commit()
        await session.refresh(asset)

        result = await assets.delete_images(session, [asset.id])
        await session.refresh(scene)

        assert result["deleted"] == 1
        assert result["freed_bytes"] >= 32
        assert not (paths.data_dir() / relative).exists()
        assert scene.image_path == ""
        assert scene.image_status == "pending"
        assert await session.scalar(select(ImageAsset).where(ImageAsset.id == asset.id)) is None


async def test_delete_audio_clears_utterance():
    async with SessionLocal() as session:
        book = await _book(session)
        chapter = Chapter(book_id=book.id, idx=0)
        session.add(chapter)
        await session.commit()
        await session.refresh(chapter)

        relative = _write(f"audio/{book.id}/{chapter.id}/0.mp3")
        utterance = Utterance(
            book_id=book.id,
            chapter_id=chapter.id,
            seg_idx=0,
            idx=0,
            text="一句话。",
            audio_path=relative,
            status="ready",
            duration_ms=1000,
        )
        session.add(utterance)
        await session.commit()
        await session.refresh(utterance)

        result = await assets.delete_audio(session, [utterance.id])
        await session.refresh(utterance)

        assert result["deleted"] == 1
        assert not (paths.data_dir() / relative).exists()
        assert utterance.audio_path is None
        assert utterance.status == "pending"
        assert utterance.duration_ms is None


async def test_scan_orphans_separates_garbage_and_missing():
    async with SessionLocal() as session:
        book = await _book(session)
        chapter = Chapter(book_id=book.id, idx=0)
        session.add(chapter)
        await session.commit()
        await session.refresh(chapter)

        referenced = _write(f"audio/{book.id}/{chapter.id}/0.mp3")
        session.add(
            Utterance(
                book_id=book.id,
                chapter_id=chapter.id,
                seg_idx=0,
                idx=0,
                text="有引用。",
                audio_path=referenced,
            )
        )
        # 数据库引用了一个不存在的文件
        missing_path = f"audio/{book.id}/{chapter.id}/9.mp3"
        session.add(
            Utterance(
                book_id=book.id,
                chapter_id=chapter.id,
                seg_idx=0,
                idx=9,
                text="文件丢了。",
                audio_path=missing_path,
            )
        )
        await session.commit()

        garbage = _write(f"audio/{book.id}/{chapter.id}/99.mp3")
        image_garbage = _write(f"images/{book.id}/ch9999_s00.png")

        result = await assets.scan_orphans(session)

    orphan_paths = {item["path"] for item in result["orphans"]}
    missing_paths = {item["path"] for item in result["missing"]}
    assert garbage in orphan_paths
    assert image_garbage in orphan_paths
    assert referenced not in orphan_paths
    assert missing_path in missing_paths


async def test_delete_orphans_never_removes_referenced_files():
    async with SessionLocal() as session:
        book = await _book(session)
        chapter = Chapter(book_id=book.id, idx=0)
        session.add(chapter)
        await session.commit()
        await session.refresh(chapter)

        referenced = _write(f"audio/{book.id}/{chapter.id}/0.mp3")
        garbage = _write(f"audio/{book.id}/{chapter.id}/1.mp3")
        session.add(
            Utterance(
                book_id=book.id,
                chapter_id=chapter.id,
                seg_idx=0,
                idx=0,
                text="有引用。",
                audio_path=referenced,
            )
        )
        await session.commit()

        result = await assets.delete_orphans(session, [referenced, garbage])

    assert result["deleted"] == 1
    assert (paths.data_dir() / referenced).exists()
    assert not (paths.data_dir() / garbage).exists()


async def test_overview_counts_referenced_assets():
    """统计必须和列表对得上：只算数据库引用的产物，不把试听/参考图混进来。"""
    async with SessionLocal() as session:
        book = await _book(session)
        chapter = Chapter(book_id=book.id, idx=0)
        session.add(chapter)
        await session.commit()
        await session.refresh(chapter)

        image_path = _write(f"images/{book.id}/a.png", b"x" * 100)
        scene = Scene(book_id=book.id, chapter_id=chapter.id, idx=0)
        session.add(scene)
        await session.commit()
        await session.refresh(scene)
        session.add(
            ImageAsset(scene_id=scene.id, book_id=book.id, path=image_path, is_current=True)
        )

        audio_path = _write(f"audio/{book.id}/{chapter.id}/0.mp3", b"y" * 200)
        session.add(
            Utterance(
                book_id=book.id,
                chapter_id=chapter.id,
                seg_idx=0,
                idx=0,
                text="一句话。",
                audio_path=audio_path,
                audio_bytes=200,
            )
        )
        await session.commit()

        body = await assets.overview(session)

    assert body["images"]["files"] == 1
    assert body["images"]["bytes"] >= 100
    assert body["audio"]["files"] == 1
    assert body["audio"]["bytes"] >= 200
    row = next(item for item in body["books"] if item["book_id"] == book.id)
    assert row["images"] == 1
    assert row["audio"] == 1


async def test_audio_summary_and_list_mark_current_voice():
    """产出物按章分组；`current_voice` 要按音色指纹判断，不能只看有没有文件。"""
    async with SessionLocal() as session:
        book = await _book(session)
        chapter = Chapter(book_id=book.id, idx=0, title="第一章")
        session.add(chapter)
        await session.commit()
        await session.refresh(chapter)

        narrator = (await voice_service.ensure_defaults(session, book.id))[0]
        signature = voice_service.profile_signature(narrator, None)
        current = _write(f"audio/{book.id}/{chapter.id}/0-{signature}.wav", b"a" * 100)
        stale = _write(f"audio/{book.id}/{chapter.id}/1.mp3", b"b" * 50)
        session.add(
            Utterance(
                book_id=book.id,
                chapter_id=chapter.id,
                seg_idx=0,
                idx=0,
                text="新音色。",
                audio_path=current,
                audio_format="wav",
                duration_ms=1000,
            )
        )
        session.add(
            Utterance(
                book_id=book.id,
                chapter_id=chapter.id,
                seg_idx=0,
                idx=1,
                text="旧音色。",
                audio_path=stale,
                audio_format="mp3",
                duration_ms=900,
            )
        )
        await session.commit()

        summary = await assets.audio_summary(session)
        grouped = await assets.list_audio(session, chapter_id=chapter.id)
        stale_only = await assets.list_audio(session, chapter_id=chapter.id, only_stale=True)
        removed = await assets.delete_chapter_audio(session, chapter.id)
        left = await assets.list_audio(session, chapter_id=chapter.id)

    row = next(item for item in summary if item["chapter_id"] == chapter.id)
    assert row["audio"] == 2
    assert row["ready"] == 1
    assert row["sentences"] == 2
    assert grouped["total"] == 2
    assert {item["idx"]: item["current_voice"] for item in grouped["items"]} == {
        0: True,
        1: False,
    }
    assert stale_only["total"] == 1
    assert stale_only["items"][0]["idx"] == 1
    assert removed["deleted"] == 2
    assert left["total"] == 0


async def test_assets_api_roundtrip():
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    async with SessionLocal() as session:
        book = await _book(session)
        relative = _write(f"images/{book.id}/orphan.png", b"x" * 64)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://unit") as client:
        overview = await client.get("/api/assets/overview")
        assert overview.status_code == 200, overview.text
        # 没被数据库引用的文件不算「产出物」，只会在孤儿扫描里出现
        assert overview.json()["images"]["files"] == 0

        scan = await client.get("/api/assets/orphans")
        assert scan.status_code == 200
        paths_in_scan = {item["path"] for item in scan.json()["orphans"]}
        assert relative in paths_in_scan

        removed = await client.post("/api/assets/orphans/delete", json={"paths": [relative]})
        assert removed.status_code == 200
        assert removed.json()["deleted"] == 1
