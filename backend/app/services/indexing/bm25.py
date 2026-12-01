"""BM25 双路倒排：jieba 词级 + 字符 bigram。

为什么两路（docs/00-requirements.md §3.4）：
- **词级**擅长普通词汇，但对未登录词（人名、门派、法宝名）无能为力；
- **字符 bigram** 根本不需要词典，`韩立` `青元剑` 这类名字天然能匹配上。
两路一起召回再融合，中文小说的专有名词才不会被漏掉。

为什么自管倒排而不用 `bm25s`（AGENTS.md §3.1 的例外说明）：
`bm25s` 是「一个语料库一份稀疏矩阵」，做不到按书增量更新，也做不到**全库共享倒排**——
而跨书关键词检索正是全局模式的需求。所以这里按 `docs/01-design.md §3.1` 的三张表自己实现，
打分公式就是标准的 Okapi BM25，没有魔改。
"""

from __future__ import annotations

import logging
import math
from collections import Counter
from dataclasses import dataclass

from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Bm25Dict, Bm25Stat, Bm25Term, Chunk
from app.workers.cpu import run_cpu

logger = logging.getLogger("novel.bm25")

KIND_WORD = "word"
KIND_BIGRAM = "bigram"
KINDS: tuple[str, ...] = (KIND_WORD, KIND_BIGRAM)

# Okapi BM25 的标准参数；文学文本没有公认更优的取值，就不折腾了
K1 = 1.5
B = 0.75


# 字符 bigram 保留的字符：汉字、字母、数字。标点与空白都不参与（「，」的组合没有区分度）
def _keep(char: str) -> bool:
    return char.isalnum()


@dataclass(slots=True)
class Bm25Hit:
    chunk_id: int
    score: float


# --------------------------------------------------------------------------- #
# 分词
# --------------------------------------------------------------------------- #
def tokenize_words(raw: str) -> list[str]:
    """jieba 词级切分。小写化只影响英文模型名/人名。"""
    import jieba

    tokens: list[str] = []
    for piece in jieba.lcut(raw, cut_all=False):
        token = piece.strip().lower()
        if len(token) < 2 and not token.isdigit():
            # 单字基本是「的/了/是」，进倒排只是浪费空间
            continue
        if token and any(_keep(char) for char in token):
            tokens.append(token)
    return tokens


def tokenize_bigrams(raw: str) -> list[str]:
    """字符 bigram：先把标点空白剔掉，再取相邻两字。"""
    cleaned = "".join(char.lower() for char in raw if _keep(char))
    if len(cleaned) < 2:
        return [cleaned] if cleaned else []
    return [cleaned[index : index + 2] for index in range(len(cleaned) - 1)]


def tokenize(raw: str, kind: str) -> list[str]:
    if kind == KIND_WORD:
        return tokenize_words(raw)
    if kind == KIND_BIGRAM:
        return tokenize_bigrams(raw)
    raise ValueError(f"未知的倒排类型：{kind}")


# --------------------------------------------------------------------------- #
# 打分（纯函数，方便单测）
# --------------------------------------------------------------------------- #
def bm25_score(
    query_tokens: list[str],
    *,
    postings: dict[str, dict[int, int]],  # token -> {chunk_id: tf}
    doc_freq: dict[str, int],  # token -> df
    doc_len: dict[int, int],  # chunk_id -> 该块 token 数
    total_docs: int,
    avg_len: float,
) -> dict[int, float]:
    """标准 Okapi BM25。返回 chunk_id → 分数。"""
    if total_docs <= 0 or avg_len <= 0:
        return {}

    scores: dict[int, float] = {}
    for token in dict.fromkeys(query_tokens):  # 查询里重复的词只算一次
        tf_map = postings.get(token)
        df = doc_freq.get(token, 0)
        if not tf_map or df <= 0:
            continue
        # 加 1 的变体：df=0 时不会出现负分，长尾词也不会把分数拉成负数
        idf = math.log(1 + (total_docs - df + 0.5) / (df + 0.5))
        for chunk_id, tf in tf_map.items():
            length = doc_len.get(chunk_id, 0)
            if length <= 0:
                continue
            denom = tf + K1 * (1 - B + B * length / avg_len)
            scores[chunk_id] = scores.get(chunk_id, 0.0) + idf * (tf * (K1 + 1)) / denom
    return scores


def top_k(scores: dict[int, float], k: int) -> list[Bm25Hit]:
    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)[: max(0, k)]
    return [Bm25Hit(chunk_id=chunk_id, score=score) for chunk_id, score in ranked]


# --------------------------------------------------------------------------- #
# 建索引
# --------------------------------------------------------------------------- #
async def _existing_chunk_ids(session: AsyncSession, book_id: int) -> list[int]:
    return list(await session.scalars(select(Chunk.id).where(Chunk.book_id == book_id)))


def _tokenize_cpu(
    rows: list[tuple[int, str]], kind: str
) -> tuple[list[tuple[str, int, int]], list[tuple[int, int]]]:
    """跑在进程池里：切词 + 数 tf。返回纯元组，别跨进程传 dataclass。

    jieba 对 90 万字要几秒，属于硬约束 §2.2 里的「CPU 密集任务」，不能在事件循环里跑。
    """
    terms: list[tuple[str, int, int]] = []
    stats: list[tuple[int, int]] = []
    for chunk_id, content in rows:
        tokens = tokenize(content, kind)
        if not tokens:
            continue
        stats.append((int(chunk_id), len(tokens)))
        terms.extend((token, int(chunk_id), tf) for token, tf in Counter(tokens).items())
    return terms, stats


async def index_book(session: AsyncSession, book_id: int, *, kinds: tuple[str, ...] = KINDS) -> int:
    """重建一本书的倒排。幂等：先删这本书的旧行再写。

    只写 `bm25_terms` 与 `bm25_stats`；`bm25_dict`（df）在建完后统一重算——
    因为一次建库会新增几十万条 term，逐条维护 df 既慢又容易错。
    """
    chunk_rows = [
        (int(chunk_id), text)
        for chunk_id, text in await session.execute(
            select(Chunk.id, Chunk.text).where(Chunk.book_id == book_id)
        )
    ]
    if not chunk_rows:
        return 0

    chunk_ids = [chunk_id for chunk_id, _ in chunk_rows]

    # 先清掉这本书的旧行（重跑索引不该叠加）
    await session.execute(delete(Bm25Term).where(Bm25Term.chunk_id.in_(chunk_ids)))
    await session.execute(delete(Bm25Stat).where(Bm25Stat.book_id == book_id))
    await session.commit()

    total_rows = 0
    for kind in kinds:
        terms, stats = await run_cpu(_tokenize_cpu, chunk_rows, kind)
        if terms:
            await session.execute(
                Bm25Term.__table__.insert(),
                [
                    {"token": token, "kind": kind, "chunk_id": chunk_id, "tf": tf}
                    for token, chunk_id, tf in terms
                ],
            )
        if stats:
            await session.execute(
                Bm25Stat.__table__.insert(),
                [
                    {"book_id": book_id, "kind": kind, "chunk_id": chunk_id, "length": length}
                    for chunk_id, length in stats
                ],
            )
        await session.commit()
        total_rows += len(terms) + len(stats)
        logger.info("书 %s 的 %s 倒排：%d 块 / %d 条", book_id, kind, len(stats), len(terms))

    await rebuild_doc_freq(session, kinds=kinds)
    return total_rows


async def rebuild_doc_freq(session: AsyncSession, *, kinds: tuple[str, ...] = KINDS) -> int:
    """重算 df（每个 token 出现在多少个块里）。全表 GROUP BY，只在建库后跑。"""
    await session.execute(delete(Bm25Dict))
    total = 0
    for kind in kinds:
        result = await session.execute(
            text(
                "INSERT INTO bm25_dict (token, kind, df) "
                "SELECT token, :kind, COUNT(DISTINCT chunk_id) FROM bm25_terms "
                "WHERE kind = :kind GROUP BY token"
            ),
            {"kind": kind},
        )
        total += result.rowcount or 0
    await session.commit()
    logger.info("df 重算完成：%d 个 token", total)
    return total


async def delete_book(session: AsyncSession, book_id: int) -> None:
    """删书时调用；外键会级联删 term/stat，这里补一次 df 重算。"""
    await session.execute(delete(Bm25Stat).where(Bm25Stat.book_id == book_id))
    await session.commit()
    await rebuild_doc_freq(session)


# --------------------------------------------------------------------------- #
# 检索
# --------------------------------------------------------------------------- #
@dataclass(slots=True)
class _Stats:
    total_docs: int
    avg_len: float


async def _global_stats(session: AsyncSession, kind: str) -> _Stats:
    """全局统计（跨所有已索引的书）。倒排全库共享，IDF 也用全库口径。"""
    row = (
        await session.execute(
            text("SELECT COUNT(*), COALESCE(AVG(length), 0) FROM bm25_stats WHERE kind = :kind"),
            {"kind": kind},
        )
    ).one()
    return _Stats(total_docs=int(row[0] or 0), avg_len=float(row[1] or 0.0))


async def search(
    session: AsyncSession,
    query: str,
    *,
    kind: str = KIND_WORD,
    k: int = 20,
    book_ids: list[int] | None = None,
    chunk_ids: list[int] | None = None,
) -> list[Bm25Hit]:
    """在一路倒排里检索。

    `book_ids` 用于书内检索与跨书路由；`chunk_ids` 用于「已经缩到某几章，只在这些块里排」。
    """
    tokens = tokenize(query, kind)
    if not tokens or k <= 0:
        return []

    # 1) df
    df_rows = (
        await session.execute(
            select(Bm25Dict.token, Bm25Dict.df).where(
                Bm25Dict.kind == kind, Bm25Dict.token.in_(list(dict.fromkeys(tokens)))
            )
        )
    ).all()
    doc_freq = {str(token): int(df) for token, df in df_rows}
    if not doc_freq:
        return []

    # 2) 倒排：一次取回所有命中
    term_stmt = select(Bm25Term.token, Bm25Term.chunk_id, Bm25Term.tf).where(
        Bm25Term.kind == kind, Bm25Term.token.in_(list(doc_freq))
    )
    if chunk_ids is not None:
        term_stmt = term_stmt.where(Bm25Term.chunk_id.in_(chunk_ids))
    postings: dict[str, dict[int, int]] = {}
    for token, chunk_id, tf in (await session.execute(term_stmt)).all():
        postings.setdefault(str(token), {})[int(chunk_id)] = int(tf)

    candidate_ids = {chunk_id for tf_map in postings.values() for chunk_id in tf_map}
    if book_ids is not None and candidate_ids:
        allowed = set(
            await session.scalars(
                select(Chunk.id).where(Chunk.id.in_(candidate_ids), Chunk.book_id.in_(book_ids))
            )
        )
        candidate_ids &= allowed
        postings = {
            token: {cid: tf for cid, tf in tf_map.items() if cid in candidate_ids}
            for token, tf_map in postings.items()
        }
    if not candidate_ids:
        return []

    # 3) 块长度与全局统计
    len_rows = (
        await session.execute(
            select(Bm25Stat.chunk_id, Bm25Stat.length).where(
                Bm25Stat.kind == kind, Bm25Stat.chunk_id.in_(candidate_ids)
            )
        )
    ).all()
    doc_len = {int(chunk_id): int(length) for chunk_id, length in len_rows}

    stats = await _global_stats(session, kind)
    scores = bm25_score(
        tokens,
        postings=postings,
        doc_freq=doc_freq,
        doc_len=doc_len,
        total_docs=stats.total_docs,
        avg_len=stats.avg_len,
    )
    return top_k(scores, k)


async def _global_stats(session: AsyncSession, kind: str) -> _Stats:
    """全局统计（跨所有已索引的书）。全库共享倒排，IDF 也用全库口径。"""
    row = (
        await session.execute(
            text("SELECT COUNT(*), COALESCE(AVG(length), 0) FROM bm25_stats WHERE kind = :kind"),
            {"kind": kind},
        )
    ).one()
    return _Stats(total_docs=int(row[0] or 0), avg_len=float(row[1] or 0.0))
