"""成本预估：开关变化要能反映到金额上，未计入项必须列出来。

AGENTS.md §7 必测清单里的一条：「成本预估（开关组合变化后的金额变化 + 未计入项）」。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete

from app.db.models import Book, Chapter, Chunk, Provider
from app.db.session import SessionLocal, init_db
from app.main import app
from app.schemas.providers import ProviderIn
from app.services import cost as cost_service
from app.services import providers as provider_service


@pytest.fixture(autouse=True)
async def _clean_providers():
    """用例里造的假供应商必须清掉。

    踩过：留着假 rerank 供应商会让后面的检索用例真的去连 127.0.0.1:1，
    「降级」断言就从 `rerank` 变成了 `rerank_failed`——测试之间互相污染。
    """
    yield
    await init_db()
    async with SessionLocal() as session:
        await session.execute(delete(Provider))
        await session.commit()


async def _book(session, title: str, chapters: int, chunks_per_chapter: int) -> int:
    book = Book(
        title=title,
        source_format="txt",
        file_path=f"uploads/{title}.txt",
        file_sha256=f"sha-cost-{title}",
        chapter_count=chapters,
    )
    session.add(book)
    await session.flush()
    for chapter_idx in range(chapters):
        chapter = Chapter(book_id=book.id, idx=chapter_idx, title=f"第{chapter_idx + 1}章")
        session.add(chapter)
        await session.flush()
        for index in range(chunks_per_chapter):
            session.add(
                Chunk(
                    book_id=book.id,
                    chapter_id=chapter.id,
                    idx=index,
                    text="正文" * 50,
                    seg_start=index,
                    seg_end=index,
                    char_count=100,
                )
            )
    await session.commit()
    return book.id


async def test_estimate_without_pricing_reports_unknown():
    """没填单价时必须明说「不知道」，而不是显示 0 元让人以为免费。"""
    await init_db()
    async with SessionLocal() as session:
        book_id = await _book(session, "估价书A", chapters=20, chunks_per_chapter=5)
        result = await cost_service.estimate(session, book_id=book_id, questions=10)

    assert result.total == 0.0
    joined = " ".join(result.unknown)
    assert "单价" in joined or "未配置" in joined
    # 摘要默认只算前 10 章（省钱口径），整本 20 章要被点名
    assert any("10 章" in line for line in result.assumptions)


async def test_estimate_scales_with_toggles_and_volume():
    await init_db()
    async with SessionLocal() as session:
        book_id = await _book(session, "估价书B", chapters=20, chunks_per_chapter=5)

        with_all = await cost_service.estimate(session, book_id=book_id, questions=10)
        no_rerank = await cost_service.estimate(
            session, book_id=book_id, questions=10, with_rerank=False
        )
        no_summary = await cost_service.estimate(
            session, book_id=book_id, questions=10, with_summary=False
        )
        more_questions = await cost_service.estimate(session, book_id=book_id, questions=100)

    names = {item.name for item in with_all.items}
    assert "向量化" in names and "章节摘要" in names and "问答" in names and "重排" in names
    assert "重排" not in {item.name for item in no_rerank.items}
    assert "章节摘要" not in {item.name for item in no_summary.items}
    # 问题数从 10 涨到 100，问答那一项的 token 必须跟着涨
    q10 = next(item for item in with_all.items if item.name == "问答")
    q100 = next(item for item in more_questions.items if item.name == "问答")
    assert q100.tokens_in == q10.tokens_in * 10


async def test_estimate_uses_configured_prices():
    """填了单价就该算出真金额。"""
    await init_db()
    async with SessionLocal() as session:
        await provider_service.create_provider(
            session,
            ProviderIn(
                kind="llm",
                name="估价 LLM",
                protocol="openai",
                base_url="http://127.0.0.1:1/v1",
                model="fake",
                api_key="sk-fake",
                pricing={"input_per_1m": 1.0, "output_per_1m": 2.0},
                is_default=True,
            ),
        )
        book_id = await _book(session, "估价书C", chapters=5, chunks_per_chapter=2)
        result = await cost_service.estimate(
            session, book_id=book_id, questions=10, with_rerank=False
        )

    assert result.total > 0, "填了单价还算出 0 元，说明价格没被用上"
    summary = next(item for item in result.items if item.name == "章节摘要")
    expected = summary.tokens_in / 1e6 * 1.0 + summary.tokens_out / 1e6 * 2.0
    assert abs(summary.cost - expected) < 1e-9


async def test_rerank_is_priced_per_thousand_requests():
    """需求 §3.10：重排按 `per_1k_requests`（元 / 千次请求）计，不是按 token。"""
    await init_db()
    async with SessionLocal() as session:
        await provider_service.create_provider(
            session,
            ProviderIn(
                kind="rerank",
                name="估价重排",
                protocol="openai",
                base_url="http://127.0.0.1:1/v1",
                model="fake",
                api_key="sk-fake",
                pricing={"per_1k_requests": 2.0},
                is_default=True,
            ),
        )
        result = await cost_service.estimate(session, questions=500, with_summary=False)

    rerank = next(item for item in result.items if item.name == "重排")
    assert rerank.calls == 500
    # 500 次 = 0.5 千次 × 2.0 元 = 1.0 元
    assert abs(rerank.cost - 1.0) < 1e-9


def test_cost_endpoint_shape():
    with TestClient(app) as client:
        resp = client.post("/api/cost/estimate", json={"questions": 5, "with_rerank": False})
        assert resp.status_code == 200, resp.text
        body = resp.json()

    assert body["currency"] == "CNY"
    assert isinstance(body["items"], list)
    assert isinstance(body["unknown"], list)
    assert isinstance(body["assumptions"], list)
    assert all("name" in item and "cost" in item for item in body["items"])
