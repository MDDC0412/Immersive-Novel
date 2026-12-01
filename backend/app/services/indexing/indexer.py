"""索引编排：把「分块 → 向量化 → 逐章摘要 → 全书梗概」拆成可观察的后台任务。

粒度选**按章**而不是按书：
- 一章的块只有几十个，向量化一批就完，任务小、重试便宜；
- 取消 / 重试的粒度就是「这一章」，而不是「整本书重来」；
- 优先级按章号给（当前章 0、其余 2），将来朗读与生图复用同一套。

成本控制（用户明确要求别猛造额度）：
- 没配 LLM 就**不排**摘要任务，只做分块 + 向量化；
- 摘要一章只调**一次**；超长章截断并告警（见 summarize.MAX_CHAPTER_CHARS）；
- 任务可按章取消，跑到一半发现额度不够可以随时停。
"""

from __future__ import annotations

import json
import logging

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.db.models import (
    Book,
    Chapter,
    ChapterSummary,
    Chunk,
    ChunkVector,
    Entity,
    EntityAlias,
    Segment,
    TaskJob,
)
from app.providers import embed as embed_provider
from app.services import providers as provider_service
from app.services.indexing.chunk import DEFAULT_TARGET_CHARS, STRATEGIES, Unit, split_chapter
from app.services.indexing.summarize import summarize_book, summarize_chapter
from app.services.indexing.vector_store import vector_store
from app.workers.cpu import run_cpu
from app.workers.queue import JobQueue, register

logger = logging.getLogger("novel.indexing")

KIND_CHUNK = "chunk"
KIND_EMBED = "embed"
KIND_SUMMARY = "summary"
KIND_BOOK_SUMMARY = "book_summary"

# 一次向量化任务最多处理多少块：一章 8 千字约 20 块，留足余量
EMBED_BATCH = 64

# 一个向量化任务最多循环几批。超长章（三体2 有 14 万字、350+ 块）要跑好几批，
# 早期版本只跑一批就标记 done，结果那几章永远补不齐向量。
MAX_EMBED_LOOPS = 50


# --------------------------------------------------------------------------- #
# 进程池入口（必须是模块级函数，可 pickle）
# --------------------------------------------------------------------------- #
def _split_chapter_cpu(
    rows: list[tuple[str, int]], strategy: str, target_chars: int
) -> tuple[list[tuple[int, str, int, int, int]], list[str]]:
    """跑在进程池里：段落 → 块。只传元组，别传 dataclass（序列化开销大）。"""
    units = [Unit(text=text, seg_idx=idx) for text, idx in rows]
    result = split_chapter(units, strategy=strategy, target_chars=target_chars)
    chunks = [
        (draft.idx, draft.text, draft.seg_start, draft.seg_end, draft.char_count)
        for draft in result.chunks
    ]
    return chunks, result.warnings


# --------------------------------------------------------------------------- #
# 分块
# --------------------------------------------------------------------------- #
async def handle_chunk(session: AsyncSession, job: TaskJob) -> None:
    """把一章切成块。幂等：重跑会先删掉该章旧块（向量由外键级联一起清掉）。"""
    chapter = await session.get(Chapter, job.ref_id or 0)
    if chapter is None:
        raise AppError(ErrorCode.NOT_FOUND, "要分块的那一章不存在。", status_code=404)
    book = await session.get(Book, chapter.book_id)
    if book is None:
        raise AppError(ErrorCode.NOT_FOUND, "这一章所属的书不存在。", status_code=404)

    segments = list(
        await session.scalars(
            select(Segment).where(Segment.chapter_id == chapter.id).order_by(Segment.idx)
        )
    )
    if not segments:
        return

    strategy = book.chunk_strategy if book.chunk_strategy in STRATEGIES else "recursive"
    drafts, warnings = await run_cpu(
        _split_chapter_cpu,
        [(segment.text, segment.idx) for segment in segments],
        strategy,
        DEFAULT_TARGET_CHARS,
    )

    await session.execute(delete(Chunk).where(Chunk.chapter_id == chapter.id))
    for idx, text, seg_start, seg_end, char_count in drafts:
        session.add(
            Chunk(
                book_id=book.id,
                chapter_id=chapter.id,
                idx=idx,
                text=text,
                seg_start=seg_start,
                seg_end=seg_end,
                char_count=char_count,
            )
        )
    await session.commit()
    vector_store.invalidate(book.id)
    if warnings:
        logger.info("第 %s 章分块提示：%s", chapter.idx, "；".join(warnings))


# --------------------------------------------------------------------------- #
# 向量化
# --------------------------------------------------------------------------- #
async def handle_embed(session: AsyncSession, job: TaskJob) -> None:
    """给一章里还没有向量的块补向量。没有 Embedding 时明确失败（不重试）。"""
    chapter = await session.get(Chapter, job.ref_id or 0)
    if chapter is None:
        raise AppError(ErrorCode.NOT_FOUND, "要向量化的那一章不存在。", status_code=404)

    spec = await provider_service.default_spec(session, "embed")
    if spec is None:
        raise AppError(
            ErrorCode.CAPABILITY_MISSING,
            "没有配置 Embedding，向量化跳过（检索会退化为纯关键词）。",
            retryable=False,
        )

    missing_batches = 0
    while missing_batches < MAX_EMBED_LOOPS:
        missing = (
            await session.execute(
                select(Chunk.id, Chunk.text)
                .outerjoin(ChunkVector, ChunkVector.chunk_id == Chunk.id)
                .where(Chunk.chapter_id == chapter.id, ChunkVector.chunk_id.is_(None))
                .order_by(Chunk.idx)
                .limit(EMBED_BATCH)
            )
        ).all()
        if not missing:
            break

        embedded = await embed_provider.embed(spec, [text for _, text in missing])
        await vector_store.upsert(
            session,
            [(chunk_id, vec) for (chunk_id, _), vec in zip(missing, embedded.vectors, strict=True)],
            model=spec.model,
        )
        missing_batches += 1
        logger.info("第 %s 章向量化 %d 块（%d tokens）", chapter.idx, len(missing), embedded.tokens)

    if missing_batches >= MAX_EMBED_LOOPS:
        # 理论上不会到这里；真到了就是块太多，交给下一轮任务继续
        logger.warning("第 %s 章向量化达到循环上限，仍有未完成的块", chapter.idx)


# --------------------------------------------------------------------------- #
# 章节摘要
# --------------------------------------------------------------------------- #
async def handle_summary(session: AsyncSession, job: TaskJob) -> None:
    """一章一次 LLM 调用，产出摘要 + 人物/别名 + 场景。"""
    chapter = await session.get(Chapter, job.ref_id or 0)
    if chapter is None:
        raise AppError(ErrorCode.NOT_FOUND, "要摘要的那一章不存在。", status_code=404)
    book = await session.get(Book, chapter.book_id)
    if book is None:
        raise AppError(ErrorCode.NOT_FOUND, "这一章所属的书不存在。", status_code=404)

    spec = await provider_service.default_spec(session, "llm")
    if spec is None:
        raise AppError(
            ErrorCode.CAPABILITY_MISSING,
            "没有配置 LLM，跳过章节摘要（全局问答会退化为章节列表 + 原文片段）。",
            retryable=False,
        )

    segments = list(
        await session.scalars(
            select(Segment).where(Segment.chapter_id == chapter.id).order_by(Segment.idx)
        )
    )
    result = await summarize_chapter(
        spec, chapter.title, [(segment.idx, segment.text) for segment in segments]
    )

    payload = {
        "book_id": book.id,
        "summary": result.summary,
        "entities_json": json.dumps(
            {"new": result.entities, "aliases": result.aliases}, ensure_ascii=False
        ),
        "scenes_json": json.dumps(
            [
                {
                    "para_range": [scene.seg_start, scene.seg_end],
                    "beat": scene.beat,
                    "visual_prompt": scene.visual_prompt,
                }
                for scene in result.scenes
            ],
            ensure_ascii=False,
        ),
        "model": result.model,
        "tokens_in": result.tokens_in,
        "tokens_out": result.tokens_out,
    }

    existing = await session.get(ChapterSummary, chapter.id)
    if existing is None:
        session.add(ChapterSummary(chapter_id=chapter.id, **payload))
    else:
        for key, value in payload.items():
            setattr(existing, key, value)

    await _merge_entities(session, book.id, chapter.id, result.entities, result.aliases)
    await session.commit()
    logger.info(
        "第 %s 章摘要完成（%d/%d tokens，%d 人物，%d 场景%s）",
        chapter.idx,
        result.tokens_in,
        result.tokens_out,
        len(result.entities),
        len(result.scenes),
        "，超长已截断" if result.truncated else "",
    )


async def _merge_entities(
    session: AsyncSession,
    book_id: int,
    chapter_id: int,
    entities: list[dict[str, str]],
    aliases: list[dict[str, str]],
) -> None:
    """把模型给的人物合并进词典：同名不重复插，别名已存在就跳过。"""
    known = dict(
        (
            await session.execute(
                select(Entity.canonical_name, Entity.id).where(Entity.book_id == book_id)
            )
        ).all()
    )

    for item in entities:
        name = item["name"].strip()
        if not name or name in known:
            continue
        entity = Entity(
            book_id=book_id,
            canonical_name=name,
            description=item.get("description", "")[:500],
            first_chapter_id=chapter_id,
            source="llm",
        )
        session.add(entity)
        await session.flush()
        known[name] = entity.id

    for item in aliases:
        entity_id = known.get(item["canonical"].strip())
        alias = item["alias"].strip()
        if not entity_id or not alias:
            continue
        exists = await session.scalar(
            select(EntityAlias.id).where(EntityAlias.book_id == book_id, EntityAlias.alias == alias)
        )
        if exists is None:
            session.add(EntityAlias(entity_id=entity_id, book_id=book_id, alias=alias))


# --------------------------------------------------------------------------- #
# 全书梗概（全局模式的书级路由用）
# --------------------------------------------------------------------------- #
async def handle_book_summary(session: AsyncSession, job: TaskJob) -> None:
    """把各章摘要压成一段全书梗概，并顺手算书级向量。"""
    book = await session.get(Book, job.ref_id or 0)
    if book is None:
        raise AppError(ErrorCode.NOT_FOUND, "要写梗概的那本书不存在。", status_code=404)

    spec = await provider_service.default_spec(session, "llm")
    if spec is None:
        raise AppError(
            ErrorCode.CAPABILITY_MISSING, "没有配置 LLM，跳过全书梗概。", retryable=False
        )

    rows = (
        await session.execute(
            select(Chapter.idx, ChapterSummary.summary)
            .join(Chapter, Chapter.id == ChapterSummary.chapter_id)
            .where(ChapterSummary.book_id == book.id)
            .order_by(Chapter.idx)
        )
    ).all()
    if not rows:
        raise AppError(
            ErrorCode.CAPABILITY_MISSING, "还没有任何章节摘要，无法生成全书梗概。", retryable=False
        )

    summary, chat_result = await summarize_book(
        spec, book.title, [(int(idx), text) for idx, text in rows]
    )
    book.book_summary = summary

    # 书级向量：没有 Embedding 就只存梗概，全局模式会退化为纯关键词路由
    embed_spec = await provider_service.default_spec(session, "embed")
    if embed_spec is not None and summary:
        embedded = await embed_provider.embed(embed_spec, [summary])
        blob, _ = vector_store.pack(embedded.vectors[0])
        book.book_summary_vec = blob
        book.book_summary_dim = embedded.dim

    await session.commit()
    logger.info("全书梗概完成（%d/%d tokens）", chat_result.tokens_in, chat_result.tokens_out)


# --------------------------------------------------------------------------- #
# 注册与编排
# --------------------------------------------------------------------------- #
def install() -> None:
    """把四类任务注册进队列。由 lifespan 在 queue.start() 之前调用。"""
    register(KIND_CHUNK, handle_chunk)
    register(KIND_EMBED, handle_embed)
    register(KIND_SUMMARY, handle_summary)
    register(KIND_BOOK_SUMMARY, handle_book_summary)


async def enqueue_book_index(
    session: AsyncSession,
    queue: JobQueue,
    book_id: int,
    *,
    chapter_from: int = 0,
    chapter_to: int | None = None,
    with_summary: bool | None = None,
) -> list[TaskJob]:
    """为一段章节范围排入 分块 → 向量化 →（可选）摘要，最后排全书梗概。"""
    book = await session.get(Book, book_id)
    if book is None:
        raise AppError(ErrorCode.NOT_FOUND, "这本书不存在。", status_code=404)

    if with_summary is None:
        with_summary = (await provider_service.default_spec(session, "llm")) is not None

    statement = (
        select(Chapter.id, Chapter.idx).where(Chapter.book_id == book_id).order_by(Chapter.idx)
    )
    statement = statement.where(Chapter.idx >= chapter_from)
    if chapter_to is not None:
        statement = statement.where(Chapter.idx <= chapter_to)

    jobs: list[TaskJob] = []
    for chapter_id, idx in (await session.execute(statement)).all():
        # 指定了范围就是「用户现在要读的那几章」，给最高优先级
        priority = 0 if chapter_to is not None else 2
        del idx
        jobs.append(
            await queue.enqueue(
                session, KIND_CHUNK, book_id=book_id, ref_id=int(chapter_id), priority=priority
            )
        )
        jobs.append(
            await queue.enqueue(
                session, KIND_EMBED, book_id=book_id, ref_id=int(chapter_id), priority=priority
            )
        )
        if with_summary:
            jobs.append(
                await queue.enqueue(
                    session,
                    KIND_SUMMARY,
                    book_id=book_id,
                    ref_id=int(chapter_id),
                    priority=priority,
                )
            )

    if with_summary:
        jobs.append(
            await queue.enqueue(session, KIND_BOOK_SUMMARY, book_id=book_id, ref_id=book_id)
        )
    return jobs


async def index_status(session: AsyncSession, book_id: int) -> dict:
    """入库进度：章 / 块 / 向量 / 摘要四条线，外加任务分桶。"""
    book = await session.get(Book, book_id)
    if book is None:
        raise AppError(ErrorCode.NOT_FOUND, "这本书不存在。", status_code=404)

    chapters = await session.scalar(
        select(func.count()).select_from(Chapter).where(Chapter.book_id == book_id)
    )
    chunks = await session.scalar(
        select(func.count()).select_from(Chunk).where(Chunk.book_id == book_id)
    )
    vectors = await session.scalar(
        select(func.count())
        .select_from(ChunkVector)
        .join(Chunk, Chunk.id == ChunkVector.chunk_id)
        .where(Chunk.book_id == book_id)
    )
    summaries = await session.scalar(
        select(func.count()).select_from(ChapterSummary).where(ChapterSummary.book_id == book_id)
    )
    entities = await session.scalar(
        select(func.count()).select_from(Entity).where(Entity.book_id == book_id)
    )
    buckets = dict(
        (
            await session.execute(
                select(TaskJob.status, func.count())
                .where(TaskJob.book_id == book_id)
                .group_by(TaskJob.status)
            )
        ).all()
    )

    return {
        "book_id": book_id,
        "title": book.title,
        "chapter_count": int(chapters or 0),
        "chunk_count": int(chunks or 0),
        "vector_count": int(vectors or 0),
        "summary_count": int(summaries or 0),
        "entity_count": int(entities or 0),
        "chunk_strategy": book.chunk_strategy,
        "has_book_summary": bool(book.book_summary),
        "jobs": {
            name: int(buckets.get(name, 0))
            for name in ("queued", "running", "done", "failed", "canceled")
        },
    }
