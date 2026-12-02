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

import asyncio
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
    Scene,
    Segment,
    TaskJob,
)
from app.providers import embed as embed_provider
from app.providers.llm import ReasoningLevel
from app.services import prompts, usage
from app.services import providers as provider_service
from app.services.images import scenes as scene_service
from app.services.indexing import bm25
from app.services.indexing.chunk import DEFAULT_TARGET_CHARS, STRATEGIES, Unit, split_chapter
from app.services.indexing.summarize import summarize_book, summarize_chapter
from app.services.indexing.vector_store import vector_store
from app.workers.cpu import run_cpu
from app.workers.queue import JobQueue, register, report

logger = logging.getLogger("novel.indexing")

KIND_CHUNK = "chunk"
KIND_EMBED = "embed"
KIND_BM25 = "bm25"
KIND_SUMMARY = "summary"
KIND_BOOK_SUMMARY = "book_summary"

# 一次向量化任务最多处理多少块：一章 8 千字约 20 块，留足余量
EMBED_BATCH = 64

# 一个向量化任务最多循环几批。超长章（三体2 有 14 万字、350+ 块）要跑好几批，
# 早期版本只跑一批就标记 done，结果那几章永远补不齐向量。
MAX_EMBED_LOOPS = 50

# 允许的思考档位（和 providers/llm.py 的 ReasoningLevel 对应）
_REASONING_LEVELS: tuple[str, ...] = ("disabled", "default", "low", "high", "max")


def _reasoning_of(job: TaskJob) -> ReasoningLevel:
    """从任务载荷里取思考档位；没写就用 disabled（结构化抽取的最省档）。"""
    try:
        payload = json.loads(job.payload_json or "{}")
    except json.JSONDecodeError:
        payload = {}
    value = payload.get("reasoning") if isinstance(payload, dict) else None
    return value if value in _REASONING_LEVELS else "disabled"  # type: ignore[return-value]


def _force_of(job: TaskJob) -> bool:
    """任务是否被要求「重做已完成的工作」。默认 False = 已完成就跳过，别重复计费。"""
    try:
        payload = json.loads(job.payload_json or "{}")
    except json.JSONDecodeError:
        return False
    return bool(isinstance(payload, dict) and payload.get("force"))


def _summary_mode_of(job: TaskJob) -> str:
    """full（摘要+人物+场景）或 lite（只写梗概，输出费约省 80%）。"""
    try:
        payload = json.loads(job.payload_json or "{}")
    except json.JSONDecodeError:
        return "full"
    value = payload.get("summary_mode") if isinstance(payload, dict) else None
    return "lite" if value == "lite" else "full"


# 等前置任务跑完的上限：并发起来之后，后置任务可能先被调度
_WAIT_SECONDS = 5
_WAIT_ROUNDS = 60  # 最多等 5 分钟


async def _count_jobs(session: AsyncSession, *, book_id: int, kind: str) -> int:
    return int(
        await session.scalar(
            select(func.count())
            .select_from(TaskJob)
            .where(
                TaskJob.book_id == book_id,
                TaskJob.kind == kind,
                TaskJob.status.in_(("queued", "running")),
            )
        )
        or 0
    )


async def _wait_for_chapter_chunks(session: AsyncSession, chapter_id: int) -> None:
    """等这一章的分块任务跑完（最多 5 分钟）。

    为什么要等：`chunk` 与 `embed` 同优先级、同时入队，6 个 worker 下**可能并行起跑**。
    向量化先跑就会看到「0 个块」，如果直接返回，任务被标记 done 而向量一个都没建，
    界面上一直显示 0/N —— 这就是实跑时踩到的竞态。
    """
    for _ in range(_WAIT_ROUNDS):
        pending = int(
            await session.scalar(
                select(func.count())
                .select_from(TaskJob)
                .where(
                    TaskJob.kind == KIND_CHUNK,
                    TaskJob.ref_id == chapter_id,
                    TaskJob.status.in_(("queued", "running")),
                )
            )
            or 0
        )
        if not pending:
            return
        await asyncio.sleep(_WAIT_SECONDS)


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
    """把一章切成块。幂等：重跑会先删掉该章旧块（向量由外键级联一起清掉）。

    默认「已有块就跳过」：重新分块会级联删掉向量，等于把已经花过钱的向量化
    再来一遍。只有任务显式要求 `force`（用户勾了「重做已完成的部分」）才重切。
    """
    chapter = await session.get(Chapter, job.ref_id or 0)
    if chapter is None:
        raise AppError(ErrorCode.NOT_FOUND, "要分块的那一章不存在。", status_code=404)
    book = await session.get(Book, chapter.book_id)
    if book is None:
        raise AppError(ErrorCode.NOT_FOUND, "这一章所属的书不存在。", status_code=404)

    if not _force_of(job):
        existing = int(
            await session.scalar(select(func.count(Chunk.id)).where(Chunk.chapter_id == chapter.id))
            or 0
        )
        if existing:
            await report(
                session,
                job,
                progress=100,
                stage="skip",
                detail=f"第 {chapter.idx + 1} 章已有 {existing} 块，跳过（不重复计费）",
            )
            return

    segments = list(
        await session.scalars(
            select(Segment).where(Segment.chapter_id == chapter.id).order_by(Segment.idx)
        )
    )
    if not segments:
        return

    strategy = book.chunk_strategy if book.chunk_strategy in STRATEGIES else "recursive"
    await report(
        session,
        job,
        progress=5,
        stage="split",
        detail=f"第 {chapter.idx + 1} 章：切块中（{len(segments)} 段）",
    )
    drafts, warnings = await run_cpu(
        _split_chapter_cpu,
        [(segment.text, segment.idx) for segment in segments],
        strategy,
        DEFAULT_TARGET_CHARS,
    )
    await report(
        session,
        job,
        progress=80,
        stage="save",
        detail=f"第 {chapter.idx + 1} 章：写入 {len(drafts)} 块",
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

    provider = await provider_service.default_provider(session, "embed")
    spec = provider_service.to_spec(provider) if provider is not None else None
    if spec is None:
        raise AppError(
            ErrorCode.CAPABILITY_MISSING,
            "没有配置 Embedding，向量化跳过（检索会退化为纯关键词）。",
            retryable=False,
        )

    # 并发起来之后，向量化可能抢在分块前面跑（两者都是同一优先级）：
    # 那时这一章还没有块，直接返回就等于「假装做完了」，界面上会一直显示 0/N。
    # 所以先等分块任务跑完，再确认到底有没有块。
    await report(session, job, progress=5, stage="wait", detail=f"第 {chapter.idx + 1} 章：等分块")
    await _wait_for_chapter_chunks(session, chapter.id)

    # 等超时仍然没有块：不能当成「这一章没东西要向量化」直接标完成，
    # 那会把「分块刚失败」变成「已完成」，界面永远停在 0/N。交给队列重试。
    chunk_total = int(
        await session.scalar(select(func.count(Chunk.id)).where(Chunk.chapter_id == chapter.id))
        or 0
    )
    if chunk_total == 0:
        has_segments = await session.scalar(
            select(func.count(Segment.id)).where(Segment.chapter_id == chapter.id)
        )
        if has_segments:
            raise AppError(
                ErrorCode.INTERNAL,
                f"第 {chapter.idx + 1} 章等分块超时，稍后重试。",
                retryable=True,
            )

    total = int(
        await session.scalar(
            select(func.count(Chunk.id))
            .outerjoin(ChunkVector, ChunkVector.chunk_id == Chunk.id)
            .where(Chunk.chapter_id == chapter.id, ChunkVector.chunk_id.is_(None))
        )
        or 0
    )
    done = 0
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
        await usage.record_embed(
            session,
            provider,
            tokens=embedded.tokens,
            book_id=chapter.book_id,
            ref_type="chapter",
            ref_id=chapter.id,
        )
        missing_batches += 1
        done += len(missing)
        await report(
            session,
            job,
            progress=10 + int(85 * done / total) if total else 95,
            stage="embed",
            detail=f"第 {chapter.idx + 1} 章：{done}/{total or len(missing)} 块",
        )
        logger.info("第 %s 章向量化 %d 块（%d tokens）", chapter.idx, len(missing), embedded.tokens)

    if missing_batches >= MAX_EMBED_LOOPS:
        # 理论上不会到这里；真到了就是块太多，交给下一轮任务继续
        logger.warning("第 %s 章向量化达到循环上限，仍有未完成的块", chapter.idx)


# --------------------------------------------------------------------------- #
# BM25 倒排
# --------------------------------------------------------------------------- #
async def handle_bm25(session: AsyncSession, job: TaskJob) -> None:
    """为一本书重建关键词倒排（词级 + 字符 bigram）。纯本地计算，零额度。"""
    book_id = job.ref_id or 0
    book = await session.get(Book, book_id)
    if book is None:
        raise AppError(ErrorCode.NOT_FOUND, "要建倒排的那本书不存在。", status_code=404)

    # 和向量化同理：倒排依赖分块，并发下可能抢跑
    await report(session, job, progress=5, stage="wait", detail="等待分块完成")
    for _ in range(_WAIT_ROUNDS):
        pending = int(
            await session.scalar(
                select(func.count())
                .select_from(TaskJob)
                .where(
                    TaskJob.book_id == book_id,
                    TaskJob.kind == KIND_CHUNK,
                    TaskJob.status.in_(("queued", "running")),
                )
            )
            or 0
        )
        if not pending:
            break
        await asyncio.sleep(_WAIT_SECONDS)

    await report(session, job, progress=30, stage="index", detail="重建词级与 bigram 倒排")
    rows = await bm25.index_book(session, book_id)
    await report(session, job, progress=90, stage="idf", detail=f"倒排 {rows} 行，重算 IDF")
    logger.info("书 %s 倒排完成：%d 行", book_id, rows)


# --------------------------------------------------------------------------- #
# 章节摘要
# --------------------------------------------------------------------------- #
async def _repair_missing_scenes(session: AsyncSession, summary: ChapterSummary) -> None:
    """摘要已落库但场景行缺失时补写。

    摘要写入与场景同步是两步：前者提交成功、后者失败时，重试会命中「已有摘要，跳过」。
    这里只做纯本地补齐（不调模型、不计费），且**只在这章一行场景都没有时**才补，
    避免把用户手工改过的场景文案覆盖回模型版本。
    """
    if summary.prompt_key in scene_service.SCENELESS_PROMPT_KEYS:
        return
    if not scene_service.parse_scenes(summary.scenes_json):
        return
    has_scene = await session.scalar(
        select(func.count()).select_from(Scene).where(Scene.chapter_id == summary.chapter_id)
    )
    if has_scene:
        return
    await scene_service.sync_chapter(session, summary.chapter_id)


async def handle_summary(session: AsyncSession, job: TaskJob) -> None:
    """一章一次 LLM 调用，产出摘要 + 人物/别名 + 场景。

    默认「已有摘要就跳过」：一次摘要就是一次 LLM 调用，重跑等于重复计费。
    只有用户显式勾了「重做已完成的部分」（任务 payload `force`）才重写。
    """
    chapter = await session.get(Chapter, job.ref_id or 0)
    if chapter is None:
        raise AppError(ErrorCode.NOT_FOUND, "要摘要的那一章不存在。", status_code=404)
    book = await session.get(Book, chapter.book_id)
    if book is None:
        raise AppError(ErrorCode.NOT_FOUND, "这一章所属的书不存在。", status_code=404)

    existing = await session.get(ChapterSummary, chapter.id)
    if not _force_of(job) and existing is not None:
        # 摘要行已提交，但紧随其后的场景同步可能在上次尝试里失败了（重试时走到这里）。
        # 补一次纯本地的同步即可，不必再花钱调一次模型。
        await _repair_missing_scenes(session, existing)
        await report(
            session,
            job,
            progress=100,
            stage="skip",
            detail=f"第 {chapter.idx + 1} 章已有摘要，跳过（不重复计费）",
        )
        return

    provider = await provider_service.default_provider(session, "llm")
    spec = provider_service.to_spec(provider) if provider is not None else None
    if spec is None:
        raise AppError(
            ErrorCode.CAPABILITY_MISSING,
            "没有配置 LLM，跳过章节摘要（全局问答会退化为章节列表 + 原文片段）。",
            retryable=False,
        )

    prompt_key = "chapter_summary_lite" if _summary_mode_of(job) == "lite" else "chapter_summary"
    prompt_text, prompt_version = await prompts.get_content(session, prompt_key)
    segments = list(
        await session.scalars(
            select(Segment).where(Segment.chapter_id == chapter.id).order_by(Segment.idx)
        )
    )
    await report(
        session,
        job,
        progress=10,
        stage="llm",
        detail=f"第 {chapter.idx + 1} 章：调用模型中（{len(segments)} 段）",
    )

    result = await summarize_chapter(
        spec,
        chapter.title,
        [(segment.idx, segment.text) for segment in segments],
        reasoning=_reasoning_of(job),
        system_prompt=prompt_text,
    )

    await report(
        session,
        job,
        progress=85,
        stage="save",
        detail=f"第 {chapter.idx + 1} 章：写入摘要与场景",
    )

    existing = await session.get(ChapterSummary, chapter.id)
    lite = prompt_key == "chapter_summary_lite"
    if lite:
        # 轻量版不产出人物/场景：保留这一章原有的增量，别把已有的角色卡与场景卡擦掉
        entities_json = existing.entities_json if existing is not None else "{}"
        scenes_json = existing.scenes_json if existing is not None else "[]"
    else:
        entities_json = json.dumps(
            {"new": result.entities, "aliases": result.aliases}, ensure_ascii=False
        )
        scenes_json = json.dumps(
            [
                {
                    "para_range": [scene.seg_start, scene.seg_end],
                    "beat": scene.beat,
                    "visual_prompt": scene.visual_prompt,
                }
                for scene in result.scenes
            ],
            ensure_ascii=False,
        )

    payload = {
        "book_id": book.id,
        "summary": result.summary,
        "entities_json": entities_json,
        "scenes_json": scenes_json,
        "model": result.model,
        "tokens_in": result.tokens_in,
        "tokens_out": result.tokens_out,
        # 记下用的是哪一版提示词：以后改坏了能追溯是哪版生成的
        "prompt_key": prompt_key,
        "prompt_version": prompt_version,
    }

    if existing is None:
        session.add(ChapterSummary(chapter_id=chapter.id, **payload))
    else:
        for key, value in payload.items():
            setattr(existing, key, value)

    if not lite:
        # 轻量版没有新人物/场景可合并；调 sync 反而会按空列表重建
        await _merge_entities(session, book.id, chapter.id, result.entities, result.aliases)
    await session.commit()
    await usage.record_llm(
        session,
        provider,
        action="summary",
        tokens_in=result.tokens_in,
        tokens_out=result.tokens_out,
        book_id=book.id,
        ref_type="chapter",
        ref_id=chapter.id,
    )
    if not lite:
        # 摘要里带回来的场景立刻落成 scenes 行，阅读器打开这一章就有场景卡
        await scene_service.sync_chapter(session, chapter.id)
    logger.info(
        "第 %s 章摘要完成（%s，%d/%d tokens，%d 人物，%d 场景%s）",
        chapter.idx,
        prompt_key,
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
            kind=str(item.get("kind") or ""),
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

    if book.book_summary and not _force_of(job):
        await report(
            session,
            job,
            progress=100,
            stage="skip",
            detail="已有全书梗概，跳过（不重复计费）",
        )
        return

    provider = await provider_service.default_provider(session, "llm")
    spec = provider_service.to_spec(provider) if provider is not None else None
    if spec is None:
        raise AppError(
            ErrorCode.CAPABILITY_MISSING, "没有配置 LLM，跳过全书梗概。", retryable=False
        )

    prompt_text, _prompt_version = await prompts.get_content(session, "book_summary")
    await report(session, job, progress=5, stage="wait", detail="等待章节摘要")

    # 同样要等：梗概由「各章摘要」拼出来，摘要还在排队时直接跑必然报「没有摘要」
    for _ in range(_WAIT_ROUNDS):
        if not await _count_jobs(session, book_id=book.id, kind=KIND_SUMMARY):
            break
        await asyncio.sleep(_WAIT_SECONDS)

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

    await report(session, job, progress=30, stage="llm", detail="调用模型写全书梗概")
    summary, chat_result = await summarize_book(
        spec,
        book.title,
        [(int(idx), text) for idx, text in rows],
        reasoning=_reasoning_of(job),
        system_prompt=prompt_text,
    )
    # 先不发布：`report()` 会 commit，过早赋值等于「文本已落库、向量还没算」，
    # 向量失败后重试会命中「已有全书梗概」直接跳过，书级路由就永远没有向量。
    await report(session, job, progress=70, stage="vector", detail="梗概写完，计算书级向量")

    # 书级向量：没有 Embedding 就只存梗概，全局模式会退化为纯关键词路由
    embed_provider_row = await provider_service.default_provider(session, "embed")
    embed_spec = (
        provider_service.to_spec(embed_provider_row) if embed_provider_row is not None else None
    )
    embed_tokens = 0
    if embed_spec is not None and summary:
        embedded = await embed_provider.embed(embed_spec, [summary])
        blob, _ = vector_store.pack(embedded.vectors[0])
        book.book_summary_vec = blob
        book.book_summary_dim = embedded.dim
        embed_tokens = embedded.tokens

    # 梗概文本与它的向量在同一次提交里落库，避免「有文本没向量」的半成品。
    # 计费记录必须放在这次提交**之后**——usage.record_* 内部会 commit，
    # 放在前面等于把向量先提交出去，反而拆散了这两列。
    book.book_summary = summary
    await session.commit()
    if embed_tokens:
        await usage.record_embed(
            session,
            embed_provider_row,
            tokens=embed_tokens,
            action="book_summary",
            book_id=book.id,
            ref_type="book",
            ref_id=book.id,
        )
    await usage.record_llm(
        session,
        provider,
        action="book_summary",
        tokens_in=chat_result.tokens_in,
        tokens_out=chat_result.tokens_out,
        book_id=book.id,
        ref_type="book",
        ref_id=book.id,
    )
    logger.info("全书梗概完成（%d/%d tokens）", chat_result.tokens_in, chat_result.tokens_out)


# --------------------------------------------------------------------------- #
# 注册与编排
# --------------------------------------------------------------------------- #
def install() -> None:
    """把五类任务注册进队列。由 lifespan 在 queue.start() 之前调用。"""
    register(KIND_CHUNK, handle_chunk)
    register(KIND_EMBED, handle_embed)
    register(KIND_BM25, handle_bm25)
    register(KIND_SUMMARY, handle_summary)
    register(KIND_BOOK_SUMMARY, handle_book_summary)


async def _enqueue_if_needed(
    session: AsyncSession,
    queue: JobQueue,
    kind: str,
    *,
    book_id: int,
    ref_id: int,
    priority: int,
    payload_json: str,
    wanted: bool,
) -> TaskJob | None:
    """需要做才入队；已有排队/运行中的任务就复用，不重复排。

    `wanted=False` 表示「这件事已经做完了」——直接返回 None，不再建任务。
    `wanted=True` 但队列里躺着一条 `done`（任务历史被清理过、内容却还没做），
    要 `force` 建一条新的，否则幂等会把它当成功挡回去，界面显示做完了、活却没干。
    """
    if not wanted:
        return None
    job = await queue.enqueue(
        session, kind, book_id=book_id, ref_id=ref_id, priority=priority, payload_json=payload_json
    )
    if job.status in ("queued", "running"):
        return job
    # done 但活还没干完、或者上次失败了：重排一条新的
    return await queue.enqueue(
        session,
        kind,
        book_id=book_id,
        ref_id=ref_id,
        priority=priority,
        payload_json=payload_json,
        force=True,
    )


async def enqueue_book_index(
    session: AsyncSession,
    queue: JobQueue,
    book_id: int,
    *,
    chapter_from: int = 0,
    chapter_to: int | None = None,
    with_summary: bool | None = None,
    reasoning: ReasoningLevel = "disabled",
    force: bool = False,
    summary_mode: str = "full",
    stats: dict[str, int] | None = None,
) -> list[TaskJob]:
    """为一段章节范围排入 分块 → 向量化 →（可选）摘要，最后排全书梗概。

    `force=False`（默认）只补缺失：已有分块/摘要的章不重做，**不重复烧钱**；
    `force=True` 才全部重做（重新分块会级联删向量，于是重新向量化、重新摘要）。
    `summary_mode="lite"` 只写梗概（不产出人物/场景），输出费约省 80%。
    """
    book = await session.get(Book, book_id)
    if book is None:
        raise AppError(ErrorCode.NOT_FOUND, "这本书不存在。", status_code=404)

    if with_summary is None:
        with_summary = (await provider_service.default_spec(session, "llm")) is not None
    mode = "lite" if summary_mode == "lite" else "full"

    payload_json = json.dumps(
        {"reasoning": reasoning, "force": force, "summary_mode": mode}, ensure_ascii=False
    )
    counters = stats if stats is not None else {}
    counters.setdefault("skipped_chapters", 0)

    statement = (
        select(Chapter.id, Chapter.idx).where(Chapter.book_id == book_id).order_by(Chapter.idx)
    )
    statement = statement.where(Chapter.idx >= chapter_from)
    if chapter_to is not None:
        statement = statement.where(Chapter.idx <= chapter_to)
    chapter_rows = (await session.execute(statement)).all()

    have_chunks = {
        int(chapter_id)
        for chapter_id in await session.scalars(
            select(Chunk.chapter_id).where(Chunk.book_id == book_id).distinct()
        )
    }
    have_summary = {
        int(chapter_id)
        for chapter_id in await session.scalars(
            select(ChapterSummary.chapter_id).where(ChapterSummary.book_id == book_id)
        )
    }
    # 哪些章还有「没有向量的块」——判断标准是活干完没有，不是任务跑过没有
    needs_embed = {
        int(chapter_id)
        for chapter_id in (
            await session.scalars(
                select(Chunk.chapter_id)
                .outerjoin(ChunkVector, ChunkVector.chunk_id == Chunk.id)
                .where(Chunk.book_id == book_id, ChunkVector.chunk_id.is_(None))
                .distinct()
            )
        )
    }

    jobs: list[TaskJob] = []
    for chapter_id, idx in chapter_rows:
        chapter_id = int(chapter_id)
        del idx
        # 指定了范围就是「用户现在要读的那几章」，给最高优先级
        priority = 0 if chapter_to is not None else 2
        chunk_will_run = force or chapter_id not in have_chunks
        chapter_jobs: list[TaskJob] = []

        job = await _enqueue_if_needed(
            session,
            queue,
            KIND_CHUNK,
            book_id=book_id,
            ref_id=chapter_id,
            priority=priority,
            payload_json=payload_json,
            wanted=chunk_will_run,
        )
        if job is not None:
            chapter_jobs.append(job)

        job = await _enqueue_if_needed(
            session,
            queue,
            KIND_EMBED,
            book_id=book_id,
            ref_id=chapter_id,
            priority=priority,
            payload_json=payload_json,
            wanted=force or chunk_will_run or chapter_id in needs_embed,
        )
        if job is not None:
            chapter_jobs.append(job)

        if with_summary:
            job = await _enqueue_if_needed(
                session,
                queue,
                KIND_SUMMARY,
                book_id=book_id,
                ref_id=chapter_id,
                priority=priority,
                payload_json=payload_json,
                wanted=force or chapter_id not in have_summary,
            )
            if job is not None:
                chapter_jobs.append(job)

        jobs.extend(chapter_jobs)
        if not chapter_jobs:
            counters["skipped_chapters"] += 1

    if with_summary:
        job = await _enqueue_if_needed(
            session,
            queue,
            KIND_BOOK_SUMMARY,
            book_id=book_id,
            ref_id=book_id,
            priority=2,
            payload_json=payload_json,
            wanted=force or not book.book_summary,
        )
        if job is not None:
            jobs.append(job)

    # 关键词倒排是本地计算（零额度）。三种情况要重建：强制重来、这次动过分块、
    # 或倒排本身是缺的/上次建库失败了（不然「开始 / 继续」永远修不好关键词检索）。
    bm25_needed = force or any(job.kind == KIND_CHUNK for job in jobs)
    if not bm25_needed:
        bm25_needed = await _bm25_needs_repair(session, book_id)
    if bm25_needed:
        # 走 _enqueue_if_needed：排队/运行中的复用，`done` 的那条要作废重排，
        # 否则新块的倒排永远进不来（旧 done 任务会被幂等当成「已经建过」）。
        job = await _enqueue_if_needed(
            session,
            queue,
            KIND_BM25,
            book_id=book_id,
            ref_id=book_id,
            priority=2,
            payload_json="{}",
            wanted=True,
        )
        if job is not None:
            jobs.append(job)
    return jobs


async def _bm25_needs_repair(session: AsyncSession, book_id: int) -> bool:
    """倒排缺失或上次建库失败时返回 True。只看任务状态，不猜分块内容。"""
    status = await session.scalar(
        select(TaskJob.status)
        .where(TaskJob.kind == KIND_BM25, TaskJob.ref_id == book_id)
        .order_by(TaskJob.id.desc())
        .limit(1)
    )
    if status is None:
        chunks = await session.scalar(
            select(func.count()).select_from(Chunk).where(Chunk.book_id == book_id)
        )
        return bool(chunks)
    # 失败或被用户取消：倒排都是残的，下一次「开始 / 继续」要能补上
    return status in ("failed", "canceled")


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
