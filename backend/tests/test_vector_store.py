"""VectorStore：打包、精确检索、LRU 缓存、书目层路由。

全部是本地计算，不联网——真实的 Embedding 调用单独在验收脚本里跑，
免得把 CI 变成花钱的测试。
"""

from __future__ import annotations

import numpy as np
import pytest
from sqlalchemy import text

from app.core.errors import AppError
from app.db.models import Book, Chapter, Chunk
from app.db.session import SessionLocal, init_db
from app.services.indexing.vector_store import SUPPORTED_QUANT, VectorStore


async def _make_book(
    session, title: str, chunks: list[str], *, vectors=None
) -> tuple[int, list[int]]:
    """建一本只有块的空壳书，返回 (book_id, chunk_ids)。"""
    book = Book(
        title=title,
        source_format="txt",
        file_path=f"uploads/{title}.txt",
        file_sha256=f"sha-{title}-{np.random.rand():.8f}",
        total_chars=sum(len(text) for text in chunks),
        chapter_count=1,
    )
    session.add(book)
    await session.flush()

    chapter = Chapter(book_id=book.id, idx=0, title="第一章", char_count=0)
    session.add(chapter)
    await session.flush()

    chunk_ids: list[int] = []
    for index, body in enumerate(chunks):
        chunk = Chunk(
            book_id=book.id,
            chapter_id=chapter.id,
            idx=index,
            text=body,
            seg_start=index,
            seg_end=index,
            char_count=len(body),
        )
        session.add(chunk)
        await session.flush()
        chunk_ids.append(chunk.id)
    del vectors
    return book.id, chunk_ids


def test_pack_roundtrip_and_norm():
    blob, norm = VectorStore.pack([3.0, 4.0])
    assert norm == pytest.approx(5.0)
    restored = VectorStore.unpack(blob, 2)
    assert restored.tolist() == [3.0, 4.0]


def test_unpack_rejects_wrong_dim():
    blob, _ = VectorStore.pack([1.0, 2.0, 3.0])
    with pytest.raises(AppError):
        VectorStore.unpack(blob, 4)


def test_pack_rejects_empty_vector():
    with pytest.raises(AppError):
        VectorStore.pack([])


async def test_upsert_then_search_finds_nearest():
    await init_db()
    store = VectorStore()
    async with SessionLocal() as session:
        book_id, chunk_ids = await _make_book(session, "向量书", ["甲", "乙", "丙"])
        await session.commit()

        await store.upsert(
            session,
            [
                (chunk_ids[0], [1.0, 0.0]),
                (chunk_ids[1], [0.0, 1.0]),
                (chunk_ids[2], [0.9, 0.1]),
            ],
            model="fake",
        )

        hits = await store.search(session, book_id, [1.0, 0.0], k=2)
        assert next(hit.chunk_id for hit in hits) == chunk_ids[0]
        assert hits[0].score == pytest.approx(1.0, abs=1e-6)
        assert hits[1].chunk_id == chunk_ids[2]
        assert hits[0].score >= hits[1].score


async def test_search_returns_empty_for_unindexed_book():
    await init_db()
    store = VectorStore()
    async with SessionLocal() as session:
        book_id, _ = await _make_book(session, "没索引的书", ["甲"])
        await session.commit()
        assert await store.search(session, book_id, [1.0, 0.0]) == []


async def test_upsert_overwrites_same_chunk():
    await init_db()
    store = VectorStore()
    async with SessionLocal() as session:
        book_id, chunk_ids = await _make_book(session, "覆盖书", ["甲"])
        await session.commit()

        await store.upsert(session, [(chunk_ids[0], [1.0, 0.0])])
        await store.upsert(session, [(chunk_ids[0], [0.0, 1.0])])

        # 只统计这个块的向量条数：同一个 chunk 重复写必须覆盖，不能越写越多
        count = (
            await session.execute(
                text("SELECT COUNT(*) FROM chunk_vectors WHERE chunk_id = :cid"),
                {"cid": chunk_ids[0]},
            )
        ).scalar_one()
        assert count == 1

        hits = await store.search(session, book_id, [0.0, 1.0], k=1)
        assert hits[0].score == pytest.approx(1.0, abs=1e-6)


async def test_cache_keeps_at_most_limit_books():
    await init_db()
    store = VectorStore(cache_limit=2)
    async with SessionLocal() as session:
        created: list[int] = []
        for index in range(3):
            book_id, chunk_ids = await _make_book(session, f"缓存书{index}", ["甲"])
            await session.commit()
            await store.upsert(session, [(chunk_ids[0], [1.0, 0.0])])
            created.append(book_id)

        for book_id in created:
            await store.search(session, book_id, [1.0, 0.0])

        assert len(store.cached_books()) == 2
        # 最近用过的两本留着，最早那本被淘汰
        assert created[0] not in store.cached_books()


async def test_upsert_invalidates_cache():
    await init_db()
    store = VectorStore()
    async with SessionLocal() as session:
        book_id, chunk_ids = await _make_book(session, "失效书", ["甲"])
        await session.commit()
        await store.upsert(session, [(chunk_ids[0], [1.0, 0.0])])
        await store.search(session, book_id, [1.0, 0.0])
        assert store.cached_books() == [book_id]

        await store.upsert(session, [(chunk_ids[0], [0.0, 1.0])])
        assert store.cached_books() == []


async def test_search_rejects_dim_mismatch():
    await init_db()
    store = VectorStore()
    async with SessionLocal() as session:
        book_id, chunk_ids = await _make_book(session, "维度书", ["甲"])
        await session.commit()
        await store.upsert(session, [(chunk_ids[0], [1.0, 0.0])])

        with pytest.raises(AppError) as exc:
            await store.search(session, book_id, [1.0, 0.0, 0.0])
        assert "维度" in exc.value.message


async def test_quant_value_is_f32():
    await init_db()
    store = VectorStore()
    async with SessionLocal() as session:
        _, chunk_ids = await _make_book(session, "量化书", ["甲"])
        await session.commit()
        await store.upsert(session, [(chunk_ids[0], [1.0, 0.0])])
        quant = (
            await session.execute(
                text("SELECT quant FROM chunk_vectors WHERE chunk_id = :cid"),
                {"cid": chunk_ids[0]},
            )
        ).scalar_one()
        assert quant == SUPPORTED_QUANT


async def test_search_books_routes_to_closest_summary():
    await init_db()
    store = VectorStore()
    async with SessionLocal() as session:
        near = Book(
            title="讲剑的书",
            source_format="txt",
            file_path="uploads/a.txt",
            file_sha256="sha-near-books",
            book_summary="少年练剑",
        )
        far = Book(
            title="讲股票的书",
            source_format="txt",
            file_path="uploads/b.txt",
            file_sha256="sha-far-books",
            book_summary="基金净值",
        )
        session.add_all([near, far])
        await session.flush()

        blob, _ = store.pack([1.0, 0.0])
        near.book_summary_vec, near.book_summary_dim = blob, 2
        blob2, _ = store.pack([0.0, 1.0])
        far.book_summary_vec, far.book_summary_dim = blob2, 2
        await session.commit()

        hits = await store.search_books(session, [1.0, 0.0], k=1)
        assert hits[0][0] == near.id
        assert hits[0][1] == pytest.approx(1.0, abs=1e-6)
