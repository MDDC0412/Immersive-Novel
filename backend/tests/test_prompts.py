"""提示词模板：种子、版本、占位符校验、恢复默认、试跑计费。"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import delete, select

from app.core.errors import AppError
from app.db.models import (
    Book,
    Budget,
    Chapter,
    PromptTemplate,
    Provider,
    Segment,
    UsageEvent,
)
from app.db.session import SessionLocal, init_db
from app.services import prompts
from app.services.indexing.summarize import SummaryResult


@pytest.fixture(autouse=True)
async def _clean():
    await init_db()
    async with SessionLocal() as session:
        for model in (
            UsageEvent,
            Budget,
            Provider,
            PromptTemplate,
            Segment,
            Chapter,
            Book,
        ):
            await session.execute(delete(model))
        await session.commit()
    yield


async def _book_chapter(session) -> tuple[Book, Chapter]:
    book = Book(
        title="提示词测试",
        source_format="txt",
        file_path=f"uploads/{uuid.uuid4().hex}.txt",
        file_sha256=uuid.uuid4().hex,
    )
    session.add(book)
    await session.commit()
    await session.refresh(book)
    chapter = Chapter(book_id=book.id, idx=0, title="第一章")
    session.add(chapter)
    await session.commit()
    await session.refresh(chapter)
    session.add(Segment(book_id=book.id, chapter_id=chapter.id, idx=0, text="汪淼走进大楼。"))
    await session.commit()
    return book, chapter


async def _llm(session, *, pricing: dict | None = None) -> Provider:
    provider = Provider(
        kind="llm",
        name="unit-llm",
        protocol="openai",
        base_url="https://unit.example/v1",
        model="unit-model",
        pricing_json='{"input_per_1m": 1.0, "output_per_1m": 2.0}' if pricing is None else "{}",
        cost_class="paid",
    )
    session.add(provider)
    await session.commit()
    await session.refresh(provider)
    return provider


# --------------------------------------------------------------------------- #
# 服务层
# --------------------------------------------------------------------------- #
async def test_seed_is_idempotent_and_keeps_user_edits():
    async with SessionLocal() as session:
        await prompts.ensure_seeded(session)
        await prompts.save(session, "chat_answer", prompts.builtin("chat_answer") + "\n（改过）")
        await prompts.ensure_seeded(session)
        rows = list(await session.scalars(select(PromptTemplate)))

    assert len(rows) == len(prompts.BUILTINS)
    edited = next(row for row in rows if row.key == "chat_answer")
    assert edited.is_builtin is False
    assert "（改过）" in edited.content


async def test_save_bumps_version_and_reset_restores():
    async with SessionLocal() as session:
        await prompts.ensure_seeded(session)
        saved = await prompts.save(session, "chapter_summary", "只输出摘要")
        assert saved.version == 2
        assert saved.is_builtin is False
        assert saved.content == "只输出摘要"

        reset = await prompts.reset(session, "chapter_summary")
        assert reset.is_builtin is True
        assert reset.content == prompts.builtin("chapter_summary")
        assert reset.version == 3


async def test_save_rejects_missing_placeholder():
    async with SessionLocal() as session:
        await prompts.ensure_seeded(session)
        with pytest.raises(AppError) as exc:
            await prompts.save(session, "chat_answer", "这里没有占位符")
        assert "{context}" in exc.value.message
        with pytest.raises(AppError):
            await prompts.save(session, "query_rewrite", "只有 {history}")


async def test_unknown_key_rejected():
    async with SessionLocal() as session:
        with pytest.raises(AppError):
            await prompts.save(session, "not_exists", "x")
        with pytest.raises(AppError):
            await prompts.reset(session, "not_exists")


async def test_list_all_reports_modified_flag():
    async with SessionLocal() as session:
        await prompts.ensure_seeded(session)
        await prompts.save(session, "book_summary", "新的全书梗概提示词")
        items = {item["key"]: item for item in await prompts.list_all(session)}

    assert items["book_summary"]["is_builtin"] is False
    assert items["book_summary"]["content"] == "新的全书梗概提示词"
    assert items["chapter_summary"]["is_builtin"] is True


# --------------------------------------------------------------------------- #
# 接口
# --------------------------------------------------------------------------- #
async def test_prompts_api_roundtrip():
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    async with SessionLocal() as session:
        await prompts.ensure_seeded(session)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://unit") as client:
        listing = await client.get("/api/prompts")
        assert listing.status_code == 200
        assert len(listing.json()) == len(prompts.BUILTINS)

        saved = await client.put("/api/prompts/chapter_summary", json={"content": "新的摘要提示词"})
        assert saved.status_code == 200
        assert saved.json()["version"] == 2
        assert saved.json()["is_builtin"] is False

        invalid = await client.put("/api/prompts/chat_answer", json={"content": "没有占位符"})
        assert invalid.status_code == 400

        reset = await client.post("/api/prompts/chapter_summary/reset")
        assert reset.status_code == 200
        assert reset.json()["is_builtin"] is True


async def test_prompt_test_endpoint_records_usage(monkeypatch):
    from httpx import ASGITransport, AsyncClient

    from app.api import prompts as prompts_api
    from app.main import app

    async def fake_summarize(spec, title, paragraphs, **kwargs):
        return SummaryResult(
            summary="一句话梗概",
            entities=[{"name": "汪淼"}],
            scenes=[{"seg_start": 0, "seg_end": 0}],
            tokens_in=120,
            tokens_out=30,
            model="unit-model",
        )

    monkeypatch.setattr(prompts_api, "summarize_chapter", fake_summarize)

    async with SessionLocal() as session:
        book, chapter = await _book_chapter(session)
        await _llm(session)
        await prompts.ensure_seeded(session)
        book_id, chapter_idx = book.id, chapter.idx

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://unit") as client:
        response = await client.post(
            "/api/prompts/chapter_summary/test",
            json={"book_id": book_id, "chapter_idx": chapter_idx},
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["summary"] == "一句话梗概"
    assert body["tokens_in"] == 120

    async with SessionLocal() as session:
        event = await session.scalar(select(UsageEvent).where(UsageEvent.action == "prompt_test"))
    assert event is not None and event.kind == "llm"
    assert event.cost == pytest.approx(120 / 1e6 * 1.0 + 30 / 1e6 * 2.0)
