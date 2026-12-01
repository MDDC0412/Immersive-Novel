"""检索链路：三路召回 → RRF → 重排（可降级）→ 低分扩召回一次。

设计依据 docs/00-requirements.md §3.4 与 docs/01-design.md §四：

1. **三路召回**：向量（语义）+ jieba 词级 BM25 + 字符 bigram BM25。
   少任何一路都能跑：没配 Embedding 就少向量那一路，只靠关键词。
2. **RRF 融合**：只看名次，免疫三路打分尺度不同的问题（见 fusion.py）。
3. **重排**：只对 RRF 前 N 条发一次请求，省流也省时；失败/未配置就保持 RRF 顺序。
4. **低分扩召回**：重排分最高也低于阈值时，把候选放大三倍再试一次。
   这条只在有重排时才生效——RRF 分数没有绝对意义，拿它当阈值等于瞎猜。
5. **范围过滤**：`book_ids` 限书（全局模式给出候选书），`chapter_idx_max` 限章（剧透边界）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Chapter, Chunk
from app.providers import embed as embed_provider
from app.providers import rerank as rerank_provider
from app.providers.base import ProviderSpec
from app.services import providers as provider_service
from app.services.indexing import bm25
from app.services.indexing.vector_store import vector_store
from app.services.retrieval.fusion import DEFAULT_RRF_K, merge_rankings

logger = logging.getLogger("novel.retrieval")

# 每路先召回多少条候选；RRF 之后只留前 RERANK_TOP 条去重排
PER_PATH = 30
RERANK_TOP = 20

# 重排分（0~1）低于这个值就认为「没找到像样的东西」，扩召回再试一次
EXPAND_THRESHOLD = 0.35
EXPAND_FACTOR = 3


@dataclass(slots=True)
class RetrievedChunk:
    chunk_id: int
    book_id: int
    chapter_idx: int
    seg_start: int
    seg_end: int
    text: str
    score: float
    rrf: float
    sources: list[str] = field(default_factory=list)


@dataclass(slots=True)
class RetrievalResult:
    chunks: list[RetrievedChunk] = field(default_factory=list)
    expanded: bool = False
    reranked: bool = False
    # 被跳过或降级的能力，UI 要如实展示（AGENTS.md §5：降级必须可见）
    degraded: list[str] = field(default_factory=list)

    @property
    def top_score(self) -> float:
        return self.chunks[0].score if self.chunks else 0.0


async def _allowed_chunk_ids(
    session: AsyncSession,
    *,
    book_ids: list[int] | None,
    chapter_idx_max: int | None,
) -> list[int] | None:
    """把「书 + 章号上限」翻译成块 id 白名单。None 表示不限制。"""
    if book_ids is None and chapter_idx_max is None:
        return None

    statement = select(Chunk.id).join(Chapter, Chapter.id == Chunk.chapter_id)
    if book_ids is not None:
        statement = statement.where(Chunk.book_id.in_(book_ids))
    if chapter_idx_max is not None:
        statement = statement.where(Chapter.idx <= chapter_idx_max)
    return list(await session.scalars(statement))


async def _vector_recall(
    session: AsyncSession,
    query: str,
    *,
    book_ids: list[int] | None,
    allowed: list[int] | None,
    limit: int,
) -> tuple[list[int], ProviderSpec | None]:
    """向量一路。没配 Embedding 就返回空列表（调用方记进 degraded）。"""
    spec = await provider_service.default_spec(session, "embed")
    if spec is None:
        return [], None

    embedded = await embed_provider.embed(spec, [query])
    query_vec = embedded.vectors[0]

    if book_ids is None:
        # 没指定书就无法只加载「相关那几本」；单用户场景下这里通常由调用方给出范围
        return [], spec

    hits: list[tuple[int, float]] = []
    for book_id in book_ids:
        for hit in await vector_store.search(session, book_id, query_vec, k=limit):
            hits.append((hit.chunk_id, hit.score))
    hits.sort(key=lambda item: item[1], reverse=True)
    ranked = [chunk_id for chunk_id, _ in hits]
    if allowed is not None:
        allowed_set = set(allowed)
        ranked = [chunk_id for chunk_id in ranked if chunk_id in allowed_set]
    return ranked[:limit], spec


async def _bm25_recall(
    session: AsyncSession,
    query: str,
    *,
    kind: str,
    book_ids: list[int] | None,
    allowed: list[int] | None,
    limit: int,
) -> list[int]:
    hits = await bm25.search(
        session, query, kind=kind, k=limit, book_ids=book_ids, chunk_ids=allowed
    )
    return [hit.chunk_id for hit in hits]


async def _load_chunks(session: AsyncSession, chunk_ids: list[int]) -> dict[int, Chunk]:
    if not chunk_ids:
        return {}
    rows = await session.scalars(select(Chunk).where(Chunk.id.in_(chunk_ids)))
    return {chunk.id: chunk for chunk in rows}


async def _chapter_indices(session: AsyncSession, chapter_ids: set[int]) -> dict[int, int]:
    if not chapter_ids:
        return {}
    rows = await session.execute(select(Chapter.id, Chapter.idx).where(Chapter.id.in_(chapter_ids)))
    return {int(chapter_id): int(idx) for chapter_id, idx in rows}


async def _rerank(
    session: AsyncSession,
    query: str,
    candidates: list[tuple[int, float, str]],
) -> tuple[list[tuple[int, float]], ProviderSpec | None]:
    """对候选做一次重排。返回 [(chunk_id, score)]（按重排分降序）与用到的 spec。

    失败时抛 AppError，由调用方决定降级。
    """
    spec = await provider_service.default_spec(session, "rerank")
    if spec is None:
        return [], None

    documents = [text for _, _, text in candidates]
    result = await rerank_provider.rerank(spec, query, documents, top_n=len(documents))
    ranked = [
        (candidates[hit.index][0], hit.score)
        for hit in result.hits
        if 0 <= hit.index < len(candidates)
    ]
    return ranked, spec


async def _recall_once(
    session: AsyncSession,
    query: str,
    *,
    book_ids: list[int] | None,
    chapter_idx_max: int | None,
    depth: int,
) -> tuple[dict[int, float], list[str], list[str], ProviderSpec | None]:
    """跑一轮三路召回 + RRF。返回 (id→rrf, 每路命中列表名, degraded, embed_spec)。"""
    allowed = await _allowed_chunk_ids(session, book_ids=book_ids, chapter_idx_max=chapter_idx_max)
    if allowed is not None and not allowed:
        return {}, [], [], None

    degraded: list[str] = []
    ranked_lists: list[list[int]] = []
    used: list[str] = []

    vector_ranked, embed_spec = await _vector_recall(
        session, query, book_ids=book_ids, allowed=allowed, limit=depth
    )
    if embed_spec is None:
        degraded.append("embed")
    elif vector_ranked:
        ranked_lists.append(vector_ranked)
        used.append("vector")

    for kind, label in ((bm25.KIND_WORD, "bm25_word"), (bm25.KIND_BIGRAM, "bm25_bigram")):
        hits = await _bm25_recall(
            session, query, kind=kind, book_ids=book_ids, allowed=allowed, limit=depth
        )
        if hits:
            ranked_lists.append(hits)
            used.append(label)

    if not ranked_lists:
        return {}, used, degraded, embed_spec

    fused = dict(merge_rankings(ranked_lists, k=DEFAULT_RRF_K))
    return fused, used, degraded, embed_spec


async def search(
    session: AsyncSession,
    query: str,
    *,
    book_ids: list[int] | None = None,
    chapter_idx_max: int | None = None,
    k: int = 8,
) -> RetrievalResult:
    """检索入口。`k` 是最终返回几条。"""
    query = query.strip()
    if not query:
        return RetrievalResult(degraded=["empty_query"])

    result = RetrievalResult()

    fused, used, degraded, _ = await _recall_once(
        session, query, book_ids=book_ids, chapter_idx_max=chapter_idx_max, depth=PER_PATH
    )
    result.degraded.extend(degraded)
    if not fused:
        return result

    ordered = sorted(fused.items(), key=lambda item: item[1], reverse=True)
    top_ids = [chunk_id for chunk_id, _ in ordered[:RERANK_TOP]]
    chunks = await _load_chunks(session, top_ids)

    # 先按 RRF 顺序铺一层，重排失败时直接用它
    base = [(chunk_id, fused[chunk_id]) for chunk_id in top_ids if chunk_id in chunks]
    final = base
    reranked = False

    candidates = [(chunk_id, score, chunks[chunk_id].text) for chunk_id, score in base]
    try:
        reranked_hits, rerank_spec = await _rerank(session, query, candidates)
        if rerank_spec is None:
            result.degraded.append("rerank")
        elif reranked_hits:
            final = reranked_hits
            reranked = True
    except Exception as exc:
        logger.warning("重排失败，降级回 RRF 顺序：%s", exc)
        result.degraded.append("rerank_failed")

    # 低分扩召回：只在有重排分（有绝对量纲）时才判断
    if reranked and final and final[0][1] < EXPAND_THRESHOLD:
        wider, used_wide, degraded_wide, _ = await _recall_once(
            session,
            query,
            book_ids=book_ids,
            chapter_idx_max=chapter_idx_max,
            depth=PER_PATH * EXPAND_FACTOR,
        )
        if wider:
            wide_top = sorted(wider.items(), key=lambda item: item[1], reverse=True)[
                : RERANK_TOP * EXPAND_FACTOR
            ]
            wide_chunks = await _load_chunks(session, [chunk_id for chunk_id, _ in wide_top])
            wide_candidates = [
                (chunk_id, score, wide_chunks[chunk_id].text)
                for chunk_id, score in wide_top
                if chunk_id in wide_chunks
            ]
            try:
                wide_hits, _ = await _rerank(session, query, wide_candidates)
            except Exception:
                wide_hits = []
            if wide_hits and wide_hits[0][1] > final[0][1]:
                final = wide_hits
                chunks = wide_chunks
                fused = wider
                result.expanded = True
                result.degraded.extend(degraded_wide)
                del used_wide

    result.reranked = reranked
    result.chunks = await _build_rows(
        session,
        [(chunk_id, score) for chunk_id, score in final[:k]],
        chunks,
        fused,
        used,
    )
    return result


async def _build_rows(
    session: AsyncSession,
    hits: list[tuple[int, float]],
    chunks: dict[int, Chunk],
    fused: dict[int, float],
    used: list[str],
) -> list[RetrievedChunk]:
    chapter_map = await _chapter_indices(session, {chunk.chapter_id for chunk in chunks.values()})
    rows: list[RetrievedChunk] = []
    for chunk_id, score in hits:
        chunk = chunks.get(chunk_id)
        if chunk is None:
            continue
        rows.append(
            RetrievedChunk(
                chunk_id=chunk.id,
                book_id=chunk.book_id,
                chapter_idx=chapter_map.get(chunk.chapter_id, 0),
                seg_start=chunk.seg_start,
                seg_end=chunk.seg_end,
                text=chunk.text,
                score=score,
                rrf=fused.get(chunk_id, 0.0),
                sources=list(used),
            )
        )
    return rows
