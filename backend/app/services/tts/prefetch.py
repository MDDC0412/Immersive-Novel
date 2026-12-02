"""TTS 预生成与音频保留。

预生成范围（需求 §3.10）：
- `current`：当前阅读章（默认，最省额度）
- `next_n`：当前章 + 后 N 章
- `range`：指定区间
- `all`：全书

**超过 5 章必须强确认**：请求里要带 `risk_ack="我已知晓风险"`，前端弹窗只是第一道，
后端也校验——不能只靠 UI 挡住误点。

保留策略：默认 30 天；**当前阅读章的音频永不清理**；另有磁盘上限，超了按最旧优先淘汰。
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import inspect as sa_inspect
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.db.models import Chapter, ReadingProgress, TaskJob, Utterance, VoiceProfile
from app.db.session import SessionLocal
from app.services import library, settings
from app.services.tts import service as tts_service
from app.services.tts import voices
from app.workers.queue import JobQueue, register, report

logger = logging.getLogger("novel.tts.prefetch")

KIND_TTS = "tts"
RISK_PHRASE = "我已知晓风险"
RISK_THRESHOLD = 5


@dataclass(slots=True)
class Plan:
    chapters: list[Chapter]
    current_idx: int

    @property
    def chars(self) -> int:
        return sum(int(chapter.char_count or 0) for chapter in self.chapters)


async def resolve_plan(
    session: AsyncSession,
    book_id: int,
    *,
    scope: str,
    next_n: int = 1,
    chapter_from: int = 0,
    chapter_to: int | None = None,
) -> Plan:
    chapters = await library.list_chapters(session, book_id)
    if not chapters:
        raise AppError(ErrorCode.BAD_REQUEST, "这本书还没有章节，先完成解析。", status_code=400)

    progress = await session.get(ReadingProgress, book_id)
    current_idx = progress.chapter_idx if progress is not None else 0
    current_idx = max(0, min(current_idx, chapters[-1].idx))

    if scope == "current":
        picked = [chapter for chapter in chapters if chapter.idx == current_idx]
    elif scope == "next_n":
        limit = current_idx + max(1, min(50, next_n))
        picked = [chapter for chapter in chapters if current_idx <= chapter.idx <= limit]
    elif scope == "range":
        end = chapter_to if chapter_to is not None else chapter_from
        low, high = sorted((chapter_from, end))
        picked = [chapter for chapter in chapters if low <= chapter.idx <= high]
    elif scope == "all":
        picked = chapters
    else:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"不认识的预生成范围 `{scope}`，可选：current / next_n / range / all。",
            status_code=400,
        )

    if not picked:
        raise AppError(ErrorCode.BAD_REQUEST, "这个范围里没有章节。", status_code=400)
    return Plan(chapters=picked, current_idx=current_idx)


def check_risk(plan: Plan, risk_ack: str) -> None:
    if len(plan.chapters) <= RISK_THRESHOLD:
        return
    if (risk_ack or "").strip() == RISK_PHRASE:
        return
    raise AppError(
        ErrorCode.PREFETCH_RISK_UNCONFIRMED,
        f"这个范围有 {len(plan.chapters)} 章，超过 {RISK_THRESHOLD} 章，"
        f"必须先确认风险（输入「{RISK_PHRASE}」）。",
        detail={
            "chapters": len(plan.chapters),
            "chars": plan.chars,
            "threshold": RISK_THRESHOLD,
            "risk_phrase": RISK_PHRASE,
        },
        status_code=409,
    )


async def prefetch(
    session: AsyncSession,
    queue: JobQueue,
    book_id: int,
    *,
    scope: str,
    next_n: int = 1,
    chapter_from: int = 0,
    chapter_to: int | None = None,
    risk_ack: str = "",
    concurrency: int = 3,
) -> dict[str, object]:
    plan = await resolve_plan(
        session,
        book_id,
        scope=scope,
        next_n=next_n,
        chapter_from=chapter_from,
        chapter_to=chapter_to,
    )
    check_risk(plan, risk_ack)
    # 并发是任务参数：同一本书下次用别的并发数，要重新入队才生效
    payload = json.dumps({"concurrency": max(1, min(6, int(concurrency)))})

    enqueued = 0
    skipped = 0
    for chapter in plan.chapters:
        if chapter.idx == plan.current_idx:
            priority = 0
        elif chapter.idx <= plan.current_idx + 1:
            priority = 1
        else:
            priority = 2
        job = await queue.enqueue(
            session,
            KIND_TTS,
            book_id=book_id,
            ref_id=chapter.id,
            priority=priority,
            payload_json=payload,
        )
        if job.status == "done":
            # 队列的幂等会把「同 kind + ref_id 已完成」直接返回，不会重新跑。
            # 但换过音色 / 改过语速以后，这一章的旧音频已经不作数了，必须重新排队。
            if await tts_service.chapter_needs_audio(session, chapter):
                job = await queue.enqueue(
                    session,
                    KIND_TTS,
                    book_id=book_id,
                    ref_id=chapter.id,
                    priority=priority,
                    payload_json=payload,
                    force=True,
                )
            else:
                skipped += 1
                continue
        enqueued += 1

    logger.info("预生成 TTS：书 %s 入队 %d 章，跳过 %d 章", book_id, enqueued, skipped)
    return {
        "enqueued": enqueued,
        "skipped": skipped,
        "chapters": len(plan.chapters),
        "chars": plan.chars,
        "chapter_idxs": [chapter.idx for chapter in plan.chapters],
    }


def _concurrency_of(job: TaskJob) -> int:
    """任务里带的并发数；缺省 1（串行），夹在 1–6。"""
    try:
        raw = json.loads(job.payload_json or "{}")
    except ValueError:
        return 1
    if not isinstance(raw, dict):
        return 1
    try:
        value = int(raw.get("concurrency", 1))
    except (TypeError, ValueError):
        return 1
    return max(1, min(6, value))


async def _synth_one(utterance_id: int, profile: VoiceProfile) -> None:
    """合成一句，**必须用独立会话**：并发时不能几个协程共用一个 AsyncSession。"""
    async with SessionLocal() as worker:
        row = await worker.get(Utterance, utterance_id)
        if row is None:
            return
        await tts_service.ensure_audio(worker, row, profile=profile)


async def _run_parallel(
    session: AsyncSession,
    job: TaskJob,
    chapter: Chapter,
    items: list[Utterance],
    concurrency: int,
) -> None:
    """并发合成：每句仍是独立音频，只是把「下一句」的等待时间叠起来。

    并发单位是「句」，不是「章」：一章内的句子按 `concurrency` 个一批一起请求，
    批与批之间串行。批内每句各开一个会话，写入的是各自的行与各自的音频文件，互不冲突。
    """
    total = max(1, len(items))
    profiles = await voices.ensure_defaults(session, chapter.book_id)
    pending: list[tuple[Utterance, VoiceProfile]] = []
    succeeded = 0
    for item in items:
        profile = await voices.resolve_for_utterance(session, item, profiles)
        if voices.is_browser(profile):
            succeeded += 1  # 浏览器音色不用合成，直接算完成
        else:
            pending.append((item, profile))
    attempted = len(pending)
    if attempted == 0:
        return

    first_error: AppError | None = None
    done = total - attempted
    for start in range(0, attempted, concurrency):
        # 取消只在批与批之间检查：已经开始的那一批（最多 3 句）会跑完，
        # 再往后一句都不合成，不会出现「点了取消还在持续花钱」。
        if sa_inspect(job).persistent:
            await session.refresh(job)
            if job.status == "canceled":
                logger.info("朗读预生成任务 %s 已取消，停在 %d/%d 句", job.id, done, total)
                return
        chunk = pending[start : start + concurrency]
        outcomes = await asyncio.gather(
            *(_synth_one(item.id, profile) for item, profile in chunk),
            return_exceptions=True,
        )
        for (item, _profile), outcome in zip(chunk, outcomes, strict=True):
            done += 1
            if isinstance(outcome, AppError):
                if outcome.code == ErrorCode.BUDGET_EXCEEDED:
                    # 预算超限立刻停：继续跑只会把已经超的钱再超一遍
                    raise outcome
                first_error = first_error or outcome
                logger.warning("第 %s 句合成失败：%s", item.idx, outcome.message)
            elif isinstance(outcome, BaseException):
                first_error = first_error or AppError(
                    ErrorCode.PROVIDER_UNAVAILABLE,
                    "朗读合成失败，已跳过这一句。",
                    detail=f"{type(outcome).__name__}: {outcome}"[:200],
                    retryable=True,
                    status_code=503,
                )
                logger.warning("第 %s 句合成异常：%r", item.idx, outcome)
            else:
                succeeded += 1
        await report(
            session,
            job,
            progress=5 + int(90 * done / total),
            stage="tts",
            detail=f"第 {chapter.idx + 1} 章：{done}/{total} 句（并发 {concurrency}）",
        )

    if attempted and succeeded == 0 and first_error is not None:
        raise first_error


async def handle_tts(session: AsyncSession, job: TaskJob) -> None:
    """把一章的句子逐条合成并落盘；已有**当前音色**音频的句子跳过（幂等）。"""
    if job.ref_id is None:
        return
    chapter = await session.get(Chapter, job.ref_id)
    if chapter is None:
        logger.warning("TTS 任务 %s 指向的章节已不存在（ref_id=%s）", job.id, job.ref_id)
        return

    segments = await library.get_segments(session, chapter.id)
    items = await tts_service.prepare_chapter(session, chapter, segments)
    total = max(1, len(items))
    await report(
        session,
        job,
        progress=5,
        stage="tts",
        detail=f"第 {chapter.idx + 1} 章：{total} 句待合成",
    )

    concurrency = _concurrency_of(job)
    if concurrency > 1:
        # 可选并发：每句仍是独立音频；批内并发、批间串行，取消在批间生效
        await _run_parallel(session, job, chapter, items, concurrency)
        return

    attempted = 0
    succeeded = 0
    first_error: AppError | None = None
    profiles = await voices.ensure_defaults(session, chapter.book_id)
    for position, item in enumerate(items, start=1):
        # 用户点「取消」时正在跑的 handler 不会被打断，只能协作式检查：
        # 每句都重新读一次状态，取消后就别再继续花钱了。
        if sa_inspect(job).persistent:
            await session.refresh(job)
            if job.status == "canceled":
                logger.info("朗读预生成任务 %s 已取消，停在 %d/%d 句", job.id, position - 1, total)
                return
        profile = await voices.resolve_for_utterance(session, item, profiles)
        if voices.is_browser(profile):
            # 浏览器音色不需要落盘，播放时由前端本机朗读
            succeeded += 1
        else:
            # 不按 audio_path 跳过：那是「有没有文件」，不是「是不是当前音色合成的」。
            # ensure_audio 会按音色指纹判断，音色换过就重新合成。
            attempted += 1
            try:
                await tts_service.ensure_audio(session, item, profile=profile)
            except AppError as exc:
                # 预算超限要立刻停：继续跑只会把已经超的钱再超一遍
                if exc.code == ErrorCode.BUDGET_EXCEEDED:
                    raise
                first_error = first_error or exc
                logger.warning("第 %s 句合成失败：%s", item.idx, exc.message)
            else:
                succeeded += 1
        if position % 5 == 0 or position == total:
            await report(
                session,
                job,
                progress=5 + int(90 * position / total),
                stage="tts",
                detail=f"第 {chapter.idx + 1} 章：{position}/{total} 句",
            )

    if attempted and succeeded == 0 and first_error is not None:
        raise first_error


async def schedule_cleanup(session: AsyncSession, queue: JobQueue) -> None:
    """启动时排一次清理：距上次超过 24 小时才排，避免每次重启都扫一遍磁盘。"""
    last = await settings.get(session, "last_cleanup_at")
    if last:
        try:
            previous = datetime.fromisoformat(last)
            if previous.tzinfo is None:
                previous = previous.replace(tzinfo=UTC)
            if (datetime.now(UTC) - previous).total_seconds() < 24 * 3600:
                return
        except ValueError:
            pass
    await queue.enqueue(session, "cleanup", priority=2)


def install() -> None:
    register(KIND_TTS, handle_tts)
