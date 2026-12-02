"""检索链路：范围路由 → 双层召回 → RRF → 重排（可降级）→ 低分扩召回。

设计依据 docs/00-requirements.md §3.3 / §3.4 与 docs/01-design.md §三：

1. **范围路由（全局模式）**：不指定书时，先用书级向量 + 全库关键词挑出候选书。
2. **双层检索**：先用章节摘要层挑出相关章，再在这些章里做块检索。
   摘要覆盖率不足一半时**不启用**——只有零星几章有摘要时按摘要过滤，会把正确答案挡在门外。
3. **三路召回 + RRF + 重排 + 扩召回**：见 docs/01-design.md §3.1.6。
4. **过程轨迹**：每一环产出一条 `Step`，将来问答页右侧面板逐条点亮（对齐 RAG 项目的 SSE `step` 事件）。

每一步都能降级：没 Embedding 少一条召回路、没重排退回 RRF、摘要不够就单层检索，
降级原因写进 `degraded`，UI 必须能看见（AGENTS.md §5）。
"""

from __future__ import annotations

import contextlib
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Chapter, ChapterSummary, Chunk
from app.providers import embed as embed_provider
from app.providers import rerank as rerank_provider
from app.providers.base import ProviderSpec
from app.services import providers as provider_service
from app.services import usage
from app.services.indexing import bm25
from app.services.indexing.vector_store import vector_store
from app.services.retrieval.fusion import DEFAULT_RRF_K, merge_rankings

logger = logging.getLogger("novel.retrieval")

PER_PATH = 30  # 每路召回候选数
RERANK_TOP = 20  # 送去重排的条数
CHAPTER_TOP = 3  # 双层检索时保留几个「相关章」
BOOK_TOP = 5  # 全局模式保留几本候选书

EXPAND_THRESHOLD = 0.35  # 重排分低于它认为「没找到像样的东西」
EXPAND_FACTOR = 3

# 摘要覆盖率低于这个比例就不启用章节层（零星几章有摘要时过滤会挡掉正确答案）
CHAPTER_LAYER_MIN_COVERAGE = 0.5


@dataclass(slots=True)
class Step:
    """一条过程轨迹，字段与 RAG 项目的 SSE `step` 事件对齐。"""

    name: str
    label: str
    status: str = "running"  # running | done | skipped | failed
    detail: str = ""
    elapsed_ms: int = 0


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
    steps: list[Step] = field(default_factory=list)
    routed_books: list[int] = field(default_factory=list)
    expanded: bool = False
    reranked: bool = False
    chapter_layer: bool = False
    degraded: list[str] = field(default_factory=list)

    @property
    def top_score(self) -> float:
        return self.chunks[0].score if self.chunks else 0.0


@contextlib.asynccontextmanager
async def _stage(steps: list[Step], name: str, label: str) -> AsyncIterator[Step]:
    """给一段逻辑计时并记一条轨迹。"""
    record = Step(name=name, label=label)
    steps.append(record)
    started = time.perf_counter()
    try:
        yield record
    except Exception:
        record.status = "failed"
        record.elapsed_ms = int((time.perf_counter() - started) * 1000)
        raise
    else:
        if record.status == "running":
            record.status = "done"
        record.elapsed_ms = int((time.perf_counter() - started) * 1000)


# --------------------------------------------------------------------------- #
# 范围解析：书 → 章 → 块
# --------------------------------------------------------------------------- #
async def _allowed_chunk_ids(
    session: AsyncSession,
    *,
    book_ids: list[int] | None,
    chapter_ids: list[int] | None = None,
    chapter_idx_max: int | None = None,
) -> list[int] | None:
    """把「书 + 章 + 章号上限」翻译成块 id 白名单。None 表示不限制。"""
    if book_ids is None and chapter_ids is None and chapter_idx_max is None:
        return None

    statement = select(Chunk.id).join(Chapter, Chapter.id == Chunk.chapter_id)
    if book_ids is not None:
        statement = statement.where(Chunk.book_id.in_(book_ids))
    if chapter_ids is not None:
        statement = statement.where(Chunk.chapter_id.in_(chapter_ids))
    if chapter_idx_max is not None:
        statement = statement.where(Chapter.idx <= chapter_idx_max)
    return list(await session.scalars(statement))


async def _chapter_layer(
    session: AsyncSession,
    query: str,
    *,
    book_ids: list[int],
    chapter_idx_max: int | None,
) -> tuple[list[int] | None, str]:
    """章节摘要层：在摘要里找相关章。返回 (章节 id 列表, 说明)。

    没有摘要、或摘要覆盖不到一半时返回 None —— 让调用方退回单层检索，
    因为「只在一半的章里过滤」会把正确答案挡在门外。
    """
    chapters = list(
        await session.execute(
            select(Chapter.id).where(Chapter.book_id.in_(book_ids)).order_by(Chapter.idx)
        )
    )
    if chapter_idx_max is not None:
        return None, "带章号上限时不走摘要层（过滤条件已经够窄了）"

    summaries = list(
        await session.execute(
            select(ChapterSummary.chapter_id, ChapterSummary.summary).where(
                ChapterSummary.book_id.in_(book_ids)
            )
        )
    )
    if not summaries or not chapters:
        return None, "没有章节摘要"

    coverage = len(summaries) / len(chapters)
    if coverage < CHAPTER_LAYER_MIN_COVERAGE:
        return None, f"摘要只覆盖 {len(summaries)}/{len(chapters)} 章，按摘要过滤会漏，改用单层检索"

    # 在摘要文本上做关键词匹配：够用、零成本，且不依赖 Embedding
    query_tokens = set(bm25.tokenize_words(query)) | set(bm25.tokenize_bigrams(query))
    scored: list[tuple[int, float]] = []
    for chapter_id, summary in summaries:
        tokens = set(bm25.tokenize_words(summary)) | set(bm25.tokenize_bigrams(summary))
        if not tokens:
            continue
        overlap = len(query_tokens & tokens)
        if overlap:
            scored.append((int(chapter_id), overlap / (len(query_tokens) or 1)))
    if not scored:
        return None, "摘要里没有命中任何关键词"

    scored.sort(key=lambda item: item[1], reverse=True)
    picked = [chapter_id for chapter_id, _ in scored[:CHAPTER_TOP]]
    return picked, f"摘要层选出 {len(picked)} 章"


async def _route_books(
    session: AsyncSession,
    query: str,
    *,
    embed_spec: ProviderSpec | None,
    limit: int = BOOK_TOP,
) -> tuple[list[int], str]:
    """全局模式：先用书级向量 + 全库关键词挑候选书。两路合并用 RRF。"""
    ranked_lists: list[list[int]] = []
    notes: list[str] = []

    if embed_spec is not None:
        try:
            embedded = await embed_provider.embed(embed_spec, [query])
            await usage.record_embed(
                session,
                await provider_service.default_provider(session, "embed"),
                tokens=embedded.tokens,
                action="query_route",
                ref_type="query",
            )
            book_hits = await vector_store.search_books(session, embedded.vectors[0], k=limit)
            if book_hits:
                ranked_lists.append([book_id for book_id, _ in book_hits])
                notes.append(f"书级向量 {len(book_hits)} 本")
        except Exception as exc:
            logger.warning("书级向量路由失败：%s", exc)
            notes.append("书级向量失败")

    keyword_hits = await bm25.search(session, query, kind=bm25.KIND_WORD, k=PER_PATH)
    if keyword_hits:
        chunk_ids = [hit.chunk_id for hit in keyword_hits]
        books = list(
            dict.fromkeys(
                await session.scalars(select(Chunk.book_id).where(Chunk.id.in_(chunk_ids)))
            )
        )
        if books:
            ranked_lists.append([int(book_id) for book_id in books])
            notes.append(f"关键词 {len(books)} 本")

    if not ranked_lists:
        return [], "没有可用的书级信号"

    merged = merge_rankings(ranked_lists, k=DEFAULT_RRF_K, limit=limit)
    return [book_id for book_id, _ in merged], "，".join(notes)


# --------------------------------------------------------------------------- #
# 三路召回
# --------------------------------------------------------------------------- #
async def _vector_recall(
    session: AsyncSession,
    query: str,
    *,
    embed_spec: ProviderSpec | None,
    book_ids: list[int],
    allowed: list[int] | None,
    limit: int,
) -> list[int]:
    if embed_spec is None:
        return []
    embedded = await embed_provider.embed(embed_spec, [query])
    await usage.record_embed(
        session,
        await provider_service.default_provider(session, "embed"),
        tokens=embedded.tokens,
        action="query",
        ref_type="query",
    )
    query_vec = embedded.vectors[0]

    hits: list[tuple[int, float]] = []
    for book_id in book_ids:
        for hit in await vector_store.search(session, book_id, query_vec, k=limit):
            hits.append((hit.chunk_id, hit.score))
    hits.sort(key=lambda item: item[1], reverse=True)

    ranked = [chunk_id for chunk_id, _ in hits]
    if allowed is not None:
        allowed_set = set(allowed)
        ranked = [chunk_id for chunk_id in ranked if chunk_id in allowed_set]
    return ranked[:limit]


async def _bm25_recall(
    session: AsyncSession,
    query: str,
    *,
    kind: str,
    book_ids: list[int],
    allowed: list[int] | None,
    limit: int,
) -> list[int]:
    hits = await bm25.search(
        session, query, kind=kind, k=limit, book_ids=book_ids, chunk_ids=allowed
    )
    return [hit.chunk_id for hit in hits]


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #
async def search(
    session: AsyncSession,
    query: str,
    *,
    book_ids: list[int] | None = None,
    chapter_idx_max: int | None = None,
    k: int = 8,
    use_chapter_layer: bool = True,
    vector_k: int = PER_PATH,
    bm25_k: int = PER_PATH,
    rerank_n: int = RERANK_TOP,
) -> RetrievalResult:
    """检索入口。`book_ids=None` 表示全局模式（先路由选书）。"""
    result = RetrievalResult()
    query = query.strip()
    if not query:
        result.degraded.append("empty_query")
        return result

    embed_spec = await provider_service.default_spec(session, "embed")
    if embed_spec is None:
        result.degraded.append("embed")

    # ① 全局模式：先挑书
    if book_ids is None:
        async with _stage(result.steps, "route", "挑选相关书籍") as step:
            routed, note = await _route_books(session, query, embed_spec=embed_spec)
            step.detail = note
            if not routed:
                step.status = "skipped"
                result.degraded.append("book_route")
        if not routed:
            return result
        result.routed_books = routed
        book_ids = routed

    # ② 双层检索：先挑章
    chapter_ids: list[int] | None = None
    if use_chapter_layer:
        async with _stage(result.steps, "chapter_layer", "在章节摘要里定位相关章") as step:
            picked, note = await _chapter_layer(
                session, query, book_ids=book_ids, chapter_idx_max=chapter_idx_max
            )
            step.detail = note
            if picked is None:
                step.status = "skipped"
                result.degraded.append("chapter_layer")
            else:
                chapter_ids = picked
                result.chapter_layer = True

    allowed = await _allowed_chunk_ids(
        session,
        book_ids=book_ids,
        chapter_ids=chapter_ids,
        chapter_idx_max=chapter_idx_max,
    )
    if allowed is not None and not allowed:
        result.degraded.append("no_candidate")
        return result

    # ③ 三路召回 + RRF
    fused, sources = await _recall(
        session,
        query,
        result=result,
        embed_spec=embed_spec,
        book_ids=book_ids,
        allowed=allowed,
        vector_k=max(1, min(200, vector_k)),
        bm25_k=max(1, min(200, bm25_k)),
    )
    if not fused:
        return result

    ordered = sorted(fused.items(), key=lambda item: item[1], reverse=True)
    top_ids = [chunk_id for chunk_id, _ in ordered[: max(1, min(100, rerank_n))]]
    chunks = await _load_chunks(session, top_ids)
    final: list[tuple[int, float]] = [
        (chunk_id, fused[chunk_id]) for chunk_id in top_ids if chunk_id in chunks
    ]

    # ④ 重排（可降级）
    reranked_hits, reranked = await _try_rerank(session, query, final, chunks, result)
    if reranked_hits:
        final = reranked_hits
    result.reranked = reranked

    # ⑤ 低分扩召回（只在有重排分时才判定）
    if reranked and final and final[0][1] < EXPAND_THRESHOLD:
        wider = await _expand(
            session,
            query,
            result=result,
            embed_spec=embed_spec,
            book_ids=book_ids,
            allowed=allowed,
            baseline=final[0][1],
            vector_k=vector_k,
            bm25_k=bm25_k,
            rerank_n=rerank_n,
        )
        if wider:
            final, chunks, fused = wider
            result.expanded = True

    result.chunks = await _build_rows(session, final[:k], chunks, fused, sources)
    return result


async def _recall(
    session: AsyncSession,
    query: str,
    *,
    result: RetrievalResult,
    embed_spec: ProviderSpec | None,
    book_ids: list[int],
    allowed: list[int] | None,
    vector_k: int,
    bm25_k: int,
) -> tuple[dict[int, float], list[str]]:
    """跑三路并融合。每一路都记一条轨迹。"""
    ranked_lists: list[list[int]] = []
    used: list[str] = []

    async with _stage(result.steps, "recall_vector", "向量召回") as step:
        if embed_spec is None:
            step.status = "skipped"
            step.detail = "未配置 Embedding"
        else:
            ranked = await _vector_recall(
                session,
                query,
                embed_spec=embed_spec,
                book_ids=book_ids,
                allowed=allowed,
                limit=vector_k,
            )
            step.detail = f"{len(ranked)} 条"
            if ranked:
                ranked_lists.append(ranked)
                used.append("vector")

    for name, kind, label in (
        ("recall_bm25_word", bm25.KIND_WORD, "关键词召回（词级）"),
        ("recall_bm25_bigram", bm25.KIND_BIGRAM, "关键词召回（字符 bigram）"),
    ):
        async with _stage(result.steps, name, label) as step:
            ranked = await _bm25_recall(
                session,
                query,
                kind=kind,
                book_ids=book_ids,
                allowed=allowed,
                limit=bm25_k,
            )
            step.detail = f"{len(ranked)} 条"
            if ranked:
                ranked_lists.append(ranked)
                used.append(f"bm25_{'word' if kind == bm25.KIND_WORD else 'bigram'}")

    async with _stage(result.steps, "fuse", "RRF 融合三路结果") as step:
        if not ranked_lists:
            step.status = "skipped"
            step.detail = "三路都没有召回"
            return {}, used
        fused = dict(merge_rankings(ranked_lists, k=DEFAULT_RRF_K))
        step.detail = f"合并 {len(fused)} 个候选"
        return fused, used


async def _try_rerank(
    session: AsyncSession,
    query: str,
    final: list[tuple[int, float]],
    chunks: dict[int, Chunk],
    result: RetrievalResult,
) -> tuple[list[tuple[int, float]], bool]:
    """重排前 top-N。失败或未配置都不抛异常，返回空的「未重排」结果。"""
    async with _stage(result.steps, "rerank", "重排精排") as step:
        spec = await provider_service.default_spec(session, "rerank")
        if spec is None:
            step.status = "skipped"
            step.detail = "未配置重排，保持 RRF 顺序"
            result.degraded.append("rerank")
            return [], False

        candidates = [(chunk_id, score, chunks[chunk_id].text) for chunk_id, score in final]
        try:
            hits = await _rerank(session, query, spec, candidates)
        except Exception as exc:
            logger.warning("重排失败，降级回 RRF 顺序：%s", exc)
            step.status = "failed"
            step.detail = "重排失败，已降级为 RRF 顺序"
            result.degraded.append("rerank_failed")
            return [], False

        step.detail = f"{len(hits)} 条，最高 {hits[0][1]:.3f}" if hits else "没有结果"
        return hits, bool(hits)


async def _rerank(
    session: AsyncSession,
    query: str,
    spec: ProviderSpec,
    candidates: list[tuple[int, float, str]],
) -> list[tuple[int, float]]:
    result = await rerank_provider.rerank(
        spec, query, [text for _, _, text in candidates], top_n=len(candidates)
    )
    await usage.record_rerank(
        session,
        await provider_service.default_provider(session, "rerank"),
        requests=1,
        action="rerank",
        ref_type="query",
    )
    return [
        (candidates[hit.index][0], hit.score)
        for hit in result.hits
        if 0 <= hit.index < len(candidates)
    ]


async def _expand(
    session: AsyncSession,
    query: str,
    *,
    result: RetrievalResult,
    embed_spec: ProviderSpec | None,
    book_ids: list[int],
    allowed: list[int] | None,
    baseline: float,
    vector_k: int,
    bm25_k: int,
    rerank_n: int,
) -> tuple[list[tuple[int, float]], dict[int, Chunk], dict[int, float]] | None:
    """低分扩召回：候选放大三倍再搜一遍，只有更好才采用。"""
    async with _stage(result.steps, "expand", "最低分偏低，扩大候选再试一次") as step:
        wider, _ = await _recall(
            session,
            query,
            result=result,
            embed_spec=embed_spec,
            book_ids=book_ids,
            allowed=allowed,
            vector_k=min(200, vector_k * EXPAND_FACTOR),
            bm25_k=min(200, bm25_k * EXPAND_FACTOR),
        )
        if not wider:
            step.status = "skipped"
            step.detail = "扩大候选后仍无结果"
            return None

        wide_top = sorted(wider.items(), key=lambda item: item[1], reverse=True)[
            : min(100, rerank_n * EXPAND_FACTOR)
        ]
        wide_chunks = await _load_chunks(session, [chunk_id for chunk_id, _ in wide_top])
        spec = await provider_service.default_spec(session, "rerank")
        if spec is None:
            step.status = "skipped"
            return None
        try:
            hits = await _rerank(
                session,
                query,
                spec,
                [
                    (chunk_id, score, wide_chunks[chunk_id].text)
                    for chunk_id, score in wide_top
                    if chunk_id in wide_chunks
                ],
            )
        except Exception as exc:
            logger.warning("扩召回后的重排失败：%s", exc)
            step.status = "failed"
            return None

        if not hits or hits[0][1] <= baseline:
            step.status = "skipped"
            step.detail = "扩大后没有更好"
            return None
        step.detail = f"最高分 {baseline:.3f} → {hits[0][1]:.3f}"
        return hits, wide_chunks, wider


async def _load_chunks(session: AsyncSession, chunk_ids: list[int]) -> dict[int, Chunk]:
    if not chunk_ids:
        return {}
    rows = await session.scalars(select(Chunk).where(Chunk.id.in_(chunk_ids)))
    return {chunk.id: chunk for chunk in rows}


async def _build_rows(
    session: AsyncSession,
    hits: list[tuple[int, float]],
    chunks: dict[int, Chunk],
    fused: dict[int, float],
    sources: list[str],
) -> list[RetrievedChunk]:
    chapter_ids = {chunk.chapter_id for chunk in chunks.values()}
    chapter_map: dict[int, int] = {}
    if chapter_ids:
        chapter_map = {
            int(chapter_id): int(idx)
            for chapter_id, idx in await session.execute(
                select(Chapter.id, Chapter.idx).where(Chapter.id.in_(chapter_ids))
            )
        }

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
                sources=list(sources),
            )
        )
    return rows
