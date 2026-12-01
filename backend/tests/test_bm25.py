"""BM25 双路：分词、打分、建库、检索。

AGENTS.md §7 必测清单里的「jieba 与 bigram 的 BM25 打分」就在这里。
全部本地计算，不联网。
"""

from __future__ import annotations

import pytest
from sqlalchemy import delete, func, select

from app.db.models import Bm25Dict, Bm25Stat, Bm25Term, Book, Chapter, Chunk
from app.db.session import SessionLocal, init_db
from app.services.indexing import bm25

NOVEL_CHUNKS = [
    "韩立站在山门前，风雪扑面。他握紧手中木剑，低声道：我只想活着下山。",
    "张铁笑道：今日掌门要考校剑法，你可有把握？远处钟声响起，惊起一片寒鸦。",
    "叶文洁按下发射键，红岸天线把信号送向宇宙深处。",
]


# --------------------------------------------------------------------------- #
# 分词
# --------------------------------------------------------------------------- #
def test_word_tokenizer_splits_chinese():
    tokens = bm25.tokenize_words("韩立站在山门前，风雪扑面。")
    assert "韩立" in tokens
    assert "风雪" in tokens
    # 单字（的/了）与标点不该进倒排
    assert "，" not in tokens
    assert all(len(token) >= 2 or token.isdigit() for token in tokens)

    # jieba 把「山门前」切成了「门前」，把「山门」这个地名丢掉了 ——
    # 这就是词级的固有短板：词典里没有的组合切不出来。也正因如此才要加 bigram 一路。
    assert "山门" not in tokens
    assert "山门" in bm25.tokenize_bigrams("山门前")


def test_bigram_tokenizer_is_dictionary_free():
    tokens = bm25.tokenize_bigrams("韩立站在山门前")
    assert "韩立" in tokens  # 未登录人名也能被切出来
    assert "山门" in tokens
    # 相邻两字，数量 = 字符数 - 1
    assert len(tokens) == len("韩立站在山门前") - 1


def test_bigram_drops_punctuation_and_space():
    tokens = bm25.tokenize_bigrams("韩立，站在 山前。")
    assert all("，" not in token and "。" not in token and " " not in token for token in tokens)
    assert "韩立" in tokens


def test_unknown_kind_raises():
    with pytest.raises(ValueError):
        bm25.tokenize("随便", "nope")


# --------------------------------------------------------------------------- #
# 打分
# --------------------------------------------------------------------------- #
def test_bm25_exact_match_beats_partial():
    postings = {"韩立": {1: 3, 2: 1}, "山门": {1: 1}}
    scores = bm25.bm25_score(
        ["韩立", "山门"],
        postings=postings,
        doc_freq={"韩立": 2, "山门": 1},
        doc_len={1: 20, 2: 20},
        total_docs=10,
        avg_len=20.0,
    )
    assert scores[1] > scores[2]


def test_bm25_rare_token_outweighs_common_one():
    """IDF：稀有词（只出现在 1 个块）应当比高频词贡献更大。"""
    postings = {"的红岸": {1: 1, 2: 1, 3: 1}, "叶文洁": {1: 1}}
    scores = bm25.bm25_score(
        ["的红岸", "叶文洁"],
        postings=postings,
        doc_freq={"的红岸": 3, "叶文洁": 1},
        doc_len={1: 10, 2: 10, 3: 10},
        total_docs=3,
        avg_len=10.0,
    )
    assert scores[1] > scores[2] == scores[3]


def test_query_token_repeated_counts_once():
    postings = {"韩立": {1: 2}}
    once = bm25.bm25_score(
        ["韩立"], postings=postings, doc_freq={"韩立": 1}, doc_len={1: 5}, total_docs=5, avg_len=5.0
    )
    twice = bm25.bm25_score(
        ["韩立", "韩立"],
        postings=postings,
        doc_freq={"韩立": 1},
        doc_len={1: 5},
        total_docs=5,
        avg_len=5.0,
    )
    assert once == twice


def test_bm25_handles_empty_corpus():
    assert (
        bm25.bm25_score(["韩立"], postings={}, doc_freq={}, doc_len={}, total_docs=0, avg_len=0)
        == {}
    )


# --------------------------------------------------------------------------- #
# 建库与检索（真实 SQLite）
# --------------------------------------------------------------------------- #
async def _make_book(session, title: str, chunks: list[str]) -> tuple[int, list[int]]:
    book = Book(
        title=title,
        source_format="txt",
        file_path=f"uploads/{title}.txt",
        file_sha256=f"sha-bm25-{title}",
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
    return book.id, ids


@pytest.fixture(autouse=True)
async def _clean_index():
    """每个用例从空倒排开始：df 是全局统计，脏数据会让分数失去可比性。"""
    await init_db()
    async with SessionLocal() as session:
        await session.execute(delete(Bm25Term))
        await session.execute(delete(Bm25Stat))
        await session.execute(delete(Bm25Dict))
        await session.commit()
    yield


async def test_index_and_search_finds_the_right_chunk():
    async with SessionLocal() as session:
        book_id, chunk_ids = await _make_book(session, "倒排书", NOVEL_CHUNKS)
        rows = await bm25.index_book(session, book_id)
        assert rows > 0

        hits = await bm25.search(session, "叶文洁 红岸", kind=bm25.KIND_WORD, k=2)
        assert hits, "词级倒排没召回任何块"
        assert hits[0].chunk_id == chunk_ids[2]

        bigram_hits = await bm25.search(session, "叶文洁", kind=bm25.KIND_BIGRAM, k=2)
        assert bigram_hits and bigram_hits[0].chunk_id == chunk_ids[2]


async def test_reindex_is_idempotent():
    async with SessionLocal() as session:
        book_id, _ = await _make_book(session, "重复建库书", NOVEL_CHUNKS)
        await bm25.index_book(session, book_id)
        first = await session.scalar(select(func.count()).select_from(Bm25Term))
        await bm25.index_book(session, book_id)
        second = await session.scalar(select(func.count()).select_from(Bm25Term))
        assert first == second, "重跑建库不该让倒排翻倍"


async def test_search_can_be_limited_to_one_book():
    async with SessionLocal() as session:
        book_a, _ = await _make_book(session, "书A", ["韩立在山门前练剑。"])
        book_b, _ = await _make_book(session, "书B", ["韩立在山门前练剑。"])
        await bm25.index_book(session, book_a)
        await bm25.index_book(session, book_b)

        hits = await bm25.search(session, "韩立", kind=bm25.KIND_WORD, k=10, book_ids=[book_a])
        assert hits, "限定书内检索应当有结果"
        book_of_hits = set(
            await session.scalars(
                select(Chunk.book_id).where(Chunk.id.in_([h.chunk_id for h in hits]))
            )
        )
        assert book_of_hits == {book_a}


async def test_search_with_no_match_returns_empty():
    async with SessionLocal() as session:
        book_id, _ = await _make_book(session, "无关书", NOVEL_CHUNKS)
        await bm25.index_book(session, book_id)
        assert await bm25.search(session, "股票 基金", kind=bm25.KIND_WORD) == []


async def test_doc_freq_is_rebuilt_globally():
    async with SessionLocal() as session:
        book_id, _ = await _make_book(session, "df书", NOVEL_CHUNKS[:2])
        await bm25.index_book(session, book_id)
        df = await session.scalar(
            select(Bm25Dict.df).where(Bm25Dict.kind == bm25.KIND_WORD, Bm25Dict.token == "韩立")
        )
        assert df is not None and df >= 1
