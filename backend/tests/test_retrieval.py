"""三路召回与融合：RRF 数学、降级、范围过滤。

不联网：把 embed / rerank 都留空，验证「没有模型也能靠 BM25 出结果」这条降级路径。
"""

from __future__ import annotations

import pytest
from sqlalchemy import delete

from app.db.models import Book, Chapter, Chunk
from app.db.session import SessionLocal, init_db
from app.services.indexing import bm25
from app.services.retrieval import service
from app.services.retrieval.fusion import merge_rankings, reciprocal_rank_fusion

CHUNKS = [
    "韩立站在山门前，风雪扑面，他握紧手中木剑。",
    "张铁笑道：今日掌门要考校剑法，你可有把握？",
    "叶文洁按下发射键，红岸天线把信号送向宇宙深处。",
]


# --------------------------------------------------------------------------- #
# RRF
# --------------------------------------------------------------------------- #
def test_rrf_scores_by_rank_not_by_magnitude():
    """只看名次：第 1 名的分恒为 1/(k+1)，与原始分数无关。"""
    scores = reciprocal_rank_fusion([[10, 20, 30]], k=60)
    assert scores[10] == pytest.approx(1 / 61)
    assert scores[20] == pytest.approx(1 / 62)
    assert scores[30] == pytest.approx(1 / 63)


def test_rrf_rewards_documents_found_by_multiple_paths():
    """在两条路都出现的文档，应当赢过只在一条路排第一的文档。"""
    fused = merge_rankings([[1, 2, 3], [4, 2, 5]], k=60)
    ranking = [chunk_id for chunk_id, _ in fused]
    assert ranking[0] == 2, f"两路都命中的 2 应当排第一，实际 {ranking}"


def test_rrf_ignores_missing_documents():
    fused = merge_rankings([[1], [2]], k=60)
    assert {chunk_id for chunk_id, _ in fused} == {1, 2}


def test_rrf_empty_input():
    assert reciprocal_rank_fusion([]) == {}
    assert merge_rankings([[], []]) == []


def test_rrf_limit():
    fused = merge_rankings([[1, 2, 3, 4, 5]], k=60, limit=2)
    assert len(fused) == 2


# --------------------------------------------------------------------------- #
# 检索链路（BM25 可用、Embedding / 重排故意留空）
# --------------------------------------------------------------------------- #
async def _book(session, chunks: list[str], title: str = "检索书") -> tuple[int, list[int]]:
    book = Book(
        title=title,
        source_format="txt",
        file_path=f"uploads/{title}.txt",
        file_sha256=f"sha-retrieval-{title}",
        chapter_count=1,
    )
    session.add(book)
    await session.flush()
    chapter = Chapter(book_id=book.id, idx=0, title="第一章")
    session.add(chapter)
    await session.flush()

    ids: list[int] = []
    for index, content in enumerate(chunks):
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
        ids.append(chunk.id)
    await session.commit()
    await bm25.index_book(session, book.id)
    return book.id, ids


@pytest.fixture(autouse=True)
async def _clean_bm25():
    await init_db()
    async with SessionLocal() as session:
        await session.execute(delete(bm25.Bm25Term))
        await session.execute(delete(bm25.Bm25Stat))
        await session.execute(delete(bm25.Bm25Dict))
        await session.commit()
    yield


async def test_search_returns_bm25_results_and_reports_degradation():
    async with SessionLocal() as session:
        book_id, chunk_ids = await _book(session, CHUNKS)
        result = await service.search(session, "叶文洁 红岸", book_ids=[book_id], k=3)

    assert result.chunks, "没配 Embedding 时关键词那两路也必须能出结果"
    assert result.chunks[0].chunk_id == chunk_ids[2]
    # 没配 Embedding / 重排时，UI 要知道现在是降级状态。
    # 重排那一路：没配是 `rerank`，配了但连不上是 `rerank_failed`——两种都算「没排成」
    assert "embed" in result.degraded
    assert {"rerank", "rerank_failed"} & set(result.degraded)
    assert result.reranked is False
    assert result.chunks[0].sources


async def test_search_respects_chapter_limit():
    """剧透边界：给了 chapter_idx_max 就只能召回不超过这个章号的块。"""
    async with SessionLocal() as session:
        book_id, chunk_ids = await _book(session, CHUNKS, title="限章书")
        # 所有块都在第 0 章；把上限压到 -1 应当什么也搜不到
        result = await service.search(session, "叶文洁", book_ids=[book_id], chapter_idx_max=-1)
        assert result.chunks == []

        ok = await service.search(session, "叶文洁", book_ids=[book_id], chapter_idx_max=0)
        assert ok.chunks and ok.chunks[0].chunk_id == chunk_ids[2]


async def test_search_with_empty_query_returns_nothing():
    async with SessionLocal() as session:
        book_id, _ = await _book(session, CHUNKS, title="空查询书")
        result = await service.search(session, "   ", book_ids=[book_id])
    assert result.chunks == []
    assert "empty_query" in result.degraded


async def test_search_returns_metadata_for_citations():
    async with SessionLocal() as session:
        book_id, _ = await _book(session, CHUNKS, title="引用书")
        result = await service.search(session, "掌门 剑法", book_ids=[book_id], k=2)

    top = result.chunks[0]
    # 引用角标要能跳到具体段落：书、章、段落区间都得带上
    assert top.book_id == book_id
    assert top.chapter_idx == 0
    assert 0 <= top.seg_start <= top.seg_end
    assert top.text


# --------------------------------------------------------------------------- #
# 过程轨迹（将来问答页右侧面板逐条点亮）
# --------------------------------------------------------------------------- #
async def test_search_emits_steps_for_every_stage():
    async with SessionLocal() as session:
        book_id, _ = await _book(session, CHUNKS, title="轨迹书")
        result = await service.search(session, "叶文洁 红岸", book_ids=[book_id])

    names = [step.name for step in result.steps]
    for expected in (
        "chapter_layer",
        "recall_vector",
        "recall_bm25_word",
        "recall_bm25_bigram",
        "fuse",
    ):
        assert expected in names, f"缺少轨迹 {expected}，实际：{names}"

    # 每条轨迹都要有状态与耗时，前端才好逐条点亮
    for step in result.steps:
        assert step.status in {"running", "done", "skipped", "failed"}
        assert step.label
        assert step.elapsed_ms >= 0

    # 没配 Embedding 时，向量那条轨迹应当是「跳过」而不是「完成」
    vector_step = next(step for step in result.steps if step.name == "recall_vector")
    assert vector_step.status == "skipped"


async def test_chapter_layer_skipped_when_summaries_are_sparse():
    """摘要只覆盖零星几章时不启用章节层：按摘要过滤会把正确答案挡在门外。"""
    async with SessionLocal() as session:
        book_id, _ = await _book(session, CHUNKS, title="摘要稀疏书")
        result = await service.search(session, "叶文洁", book_ids=[book_id])

    assert result.chapter_layer is False
    assert "chapter_layer" in result.degraded
    chapter_step = next(step for step in result.steps if step.name == "chapter_layer")
    assert chapter_step.status == "skipped"


async def test_global_mode_routes_to_candidate_books():
    """不指定书时先路由：关键词那一路足以把对的书挑出来。"""
    async with SessionLocal() as session:
        target, target_chunks = await _book(session, CHUNKS, title="路由目标书")
        await _book(session, ["完全无关的一本讲股票和基金的书。"], title="无关书")

        result = await service.search(session, "叶文洁 红岸", k=3)

    assert result.routed_books, "全局模式应当先挑出候选书"
    assert target in result.routed_books
    assert any(step.name == "route" for step in result.steps)
    if result.chunks:
        assert result.chunks[0].book_id == target
        assert result.chunks[0].chunk_id in target_chunks
