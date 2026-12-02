"""任务队列：SQLite 表 + 进程内 worker。

规则（AGENTS.md §4.6）：
1. **领取靠带条件的 UPDATE**：`... WHERE id=? AND status='queued'`，靠影响行数判断是否抢到，
   而不是先 SELECT 再 UPDATE（两个 worker 会同时选中同一行）。
2. **幂等**：同 `kind + ref_id` 已有 queued/running/done 的记录就不再入队，避免重复烧钱。
3. **失败退避**：可重试的错误按指数退避重新排队；不可重试的（参数错、鉴权失败）直接落 failed。
4. **孤儿重置**：进程重启时把 `running` 放回 `queued`，否则那些任务永远卡住。

后端是单进程（AGENTS.md §2.1），所以 worker 就是几个 asyncio 任务，不跨进程抢任务。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.errors import AppError, ErrorCode
from app.db.models import TaskJob
from app.services import budget as budget_service

logger = logging.getLogger("novel.jobs")

# 处理器签名：拿会话和任务行，自己决定怎么做；业务规则在 services/ 里
Handler = Callable[[AsyncSession, TaskJob], Awaitable[None]]

_handlers: dict[str, Handler] = {}

DEFAULT_CONCURRENCY = 6
BACKOFF_BASE_SECONDS = 2.0
BACKOFF_MAX_SECONDS = 60.0

# 按任务类型限流：**慢的是网络，不是 CPU**。
# 实测《三体》全量索引里 chunk 合计 2.6s、embed 12.6s，而 summary 合计 609.7s——
# 所以提速靠「同时挂几个 LLM 调用」，而不是「把分块改成多线程」。
# 但也别一味加：LLM 并发太高容易被网关限流（429），embed 批量大会撞单请求 token 上限。
DEFAULT_KIND_LIMITS: dict[str, int] = {
    "summary": 3,  # LLM 调用：慢且贵，3 个并发足够把等待期填满
    "book_summary": 1,
    "embed": 6,  # 向量化：纯 IO，可以多挂几个
    "chunk": 4,  # 分块：真正吃 CPU，与进程池 worker 数对齐，多了只会在池里排队
    "bm25": 1,  # 倒排：全表 GROUP BY 重算 df，串行更稳
    # 生图：本地 GPU 任务，与本地 TTS 共用串行队列 + GPU 互斥。
    # 并发 1 是硬要求（AGENTS.md §2.1 / 需求 §3.9），不是调优参数。
    "image": 1,
    # 朗读：本地 TTS 也是 GPU 任务；云端虽然能并发，但逐句合成已经够快，串行更好排查问题
    "tts": 1,
    "cleanup": 1,
}


def register(kind: str, handler: Handler) -> None:
    """注册某类任务的处理器。重复注册以最后一次为准（重载时方便）。"""
    _handlers[kind] = handler


def registered_kinds() -> list[str]:
    return sorted(_handlers)


async def report(
    session: AsyncSession,
    job: TaskJob,
    *,
    progress: int | None = None,
    stage: str | None = None,
    detail: str | None = None,
) -> None:
    """处理器上报进度：任务中心按它画进度条。

    只写必要字段，不碰 status；进度只增不减，避免多个阶段来回跳。
    """
    if job.status == "canceled":
        return
    if progress is not None:
        job.progress = max(job.progress or 0, max(0, min(100, int(progress))))
    if stage is not None:
        job.stage = stage[:16]
    if detail is not None:
        job.detail = detail[:300]
    await session.commit()


def _now() -> datetime:
    return datetime.now(UTC)


class JobQueue:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        concurrency: int = DEFAULT_CONCURRENCY,
        backoff_base: float = BACKOFF_BASE_SECONDS,
        backoff_max: float = BACKOFF_MAX_SECONDS,
        kind_limits: dict[str, int] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._concurrency = max(1, concurrency)
        self._backoff_base = backoff_base
        self._backoff_max = backoff_max
        self._kind_limits = dict(DEFAULT_KIND_LIMITS if kind_limits is None else kind_limits)
        # 每个类型一个信号量：worker 再多，同类任务的并发也不超过这个数
        self._semaphores: dict[str, asyncio.Semaphore] = {
            kind: asyncio.Semaphore(max(1, limit)) for kind, limit in self._kind_limits.items()
        }
        self._workers: list[asyncio.Task[None]] = []
        self._stopping = asyncio.Event()

    # ------------------------------------------------------------------ #
    # 生命周期
    # ------------------------------------------------------------------ #
    async def start(self) -> None:
        await self.reset_orphans()
        self._stopping.clear()
        self._workers = [
            asyncio.create_task(self._worker(index), name=f"job-worker-{index}")
            for index in range(self._concurrency)
        ]
        logger.info(
            "任务队列启动：%d 个 worker，已注册任务类型 %s", self._concurrency, registered_kinds()
        )

    async def stop(self) -> None:
        self._stopping.set()
        for worker in self._workers:
            worker.cancel()
        await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers.clear()
        logger.info("任务队列已停止")

    async def reset_orphans(self) -> int:
        """把上次进程留下的 running 任务放回队列。"""
        async with self._session_factory() as session:
            result = await session.execute(
                update(TaskJob)
                .where(TaskJob.status == "running")
                .values(status="queued", started_at=None)
            )
            await session.commit()
            count = result.rowcount or 0
        if count:
            logger.warning("重置了 %d 个上次没跑完的任务", count)
        return count

    # ------------------------------------------------------------------ #
    # 入队
    # ------------------------------------------------------------------ #
    async def enqueue(
        self,
        session: AsyncSession,
        kind: str,
        *,
        book_id: int | None = None,
        ref_id: int | None = None,
        priority: int = 2,
        payload_json: str = "{}",
        max_attempts: int = 3,
        force: bool = False,
    ) -> TaskJob:
        """入队。同 kind + ref_id 已在排队/运行/完成时直接返回那条记录（幂等）。

        `force=True` 用于「上一个任务虽然跑完了，但活没干完」的场景——
        例如向量化任务完成时这一章还没分块，于是它什么也没做却标记了 done。
        幂等应该看**活干完没有**，而不是**任务跑过没有**。
        """
        if kind not in _handlers:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"未知的任务类型 `{kind}`，可用：{'、'.join(registered_kinds()) or '（暂无）'}。",
                status_code=400,
            )

        if ref_id is not None and not force:
            existing = await session.scalar(
                select(TaskJob)
                .where(
                    TaskJob.kind == kind,
                    TaskJob.ref_id == ref_id,
                    TaskJob.status.in_(("queued", "running", "done")),
                )
                .order_by(TaskJob.id.desc())
                .limit(1)
            )
            if existing is not None:
                return existing

        job = TaskJob(
            kind=kind,
            book_id=book_id,
            ref_id=ref_id,
            priority=max(0, min(2, priority)),
            status="queued",
            payload_json=payload_json,
            max_attempts=max(1, max_attempts),
        )
        session.add(job)
        await session.commit()
        await session.refresh(job)
        # 入队时先判一次预算：新任务直接带上暂停标记，界面上看得见
        reason = await budget_service.job_gate(session, job)
        if reason:
            job.paused = True
            job.paused_reason = reason
            await session.commit()
            logger.info("任务 %s（%s）因预算暂停：%s", job.id, job.kind, reason)
        return job

    # ------------------------------------------------------------------ #
    # 领取与执行
    # ------------------------------------------------------------------ #
    async def claim(self) -> TaskJob | None:
        """抢一个最该跑的任务；抢不到返回 None。

        先按 (priority, created_at) 选候选，再用带条件的 UPDATE 确认 ——
        只有 UPDATE 影响到行才算真的抢到，别的 worker 改过就重来。
        """
        async with self._session_factory() as session:
            for _ in range(3):
                candidate = await session.scalar(
                    select(TaskJob.id)
                    .where(TaskJob.status == "queued", TaskJob.paused.is_(False))
                    .order_by(TaskJob.priority, TaskJob.created_at, TaskJob.id)
                    .limit(1)
                )
                if candidate is None:
                    return None

                # 预算闸门：真正的花费发生在执行时，所以领取前再判一次。
                # 超限就把它连同同类任务一起标暂停（一次 UPDATE，不逐个跑一遍）。
                job = await session.get(TaskJob, candidate)
                if job is not None:
                    reason = await budget_service.job_gate(session, job)
                    if reason:
                        await budget_service.apply_to_queue(session)
                        continue

                result = await session.execute(
                    update(TaskJob)
                    .where(TaskJob.id == candidate, TaskJob.status == "queued")
                    .values(
                        status="running",
                        started_at=_now(),
                        attempts=TaskJob.attempts + 1,
                        error="",
                        progress=0,
                        stage="start",
                        detail="",
                    )
                )
                await session.commit()
                if result.rowcount:
                    job = await session.get(TaskJob, candidate)
                    return job
            return None

    async def _worker(self, index: int) -> None:
        logger.debug("worker-%d 就绪", index)
        while not self._stopping.is_set():
            job = await self.claim()
            if job is None:
                # 空转别烧 CPU：等一小会儿，或者被 stop() 提前叫醒
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._stopping.wait(), timeout=1.0)
                continue
            delay = await self._run(job)
            if delay:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._stopping.wait(), timeout=delay)

    async def _run(self, job: TaskJob) -> float:
        """执行一个任务；返回需要退避的秒数（0 表示不等待）。"""
        handler = _handlers.get(job.kind)
        if handler is None:
            await self._finish(
                job.id, status="failed", error=f"没有注册任务类型 {job.kind}", retryable=False
            )
            return 0.0

        # 同类任务按信号量限流：worker 再多，summary 同时最多 3 个（免得被网关 429）
        semaphore = self._semaphores.get(job.kind)
        if semaphore is None:
            return await self._invoke(job, handler)
        async with semaphore:
            return await self._invoke(job, handler)

    async def _invoke(self, job: TaskJob, handler: Handler) -> float:
        async with self._session_factory() as session:
            row = await session.get(TaskJob, job.id)
            if row is None:
                return 0.0
            try:
                await handler(session, row)
            except AppError as exc:
                await self._fail(job, message=exc.message, retryable=exc.retryable)
                return self._backoff(job) if exc.retryable else 0.0
            except Exception as exc:  # 未预期错误也要落库，别让 worker 死掉
                logger.exception("任务 %s 执行失败", job.id)
                await self._fail(job, message=f"{type(exc).__name__}: {exc}"[:300], retryable=True)
                return self._backoff(job)

        await self._finish(job.id, status="done")
        logger.info("任务 %s（%s）完成", job.id, job.kind)
        return 0.0

    def _backoff(self, job: TaskJob) -> float:
        return min(self._backoff_max, self._backoff_base ** max(1, job.attempts))

    async def _finish(
        self,
        job_id: int,
        *,
        status: str,
        error: str = "",
        retryable: bool = True,
    ) -> None:
        values: dict = {
            "status": status,
            "error": error,
            "retryable": retryable,
            "finished_at": _now(),
            "stage": status,
            "detail": error[:300] if error else "",
        }
        if status == "done":
            values["progress"] = 100
        async with self._session_factory() as session:
            # 已被用户取消的任务不能再被「完成」覆盖：取消是让人少花钱的，
            # 覆盖回 done 会让任务中心显示成功、账单却已经花出去了。
            await session.execute(
                update(TaskJob)
                .where(TaskJob.id == job_id, TaskJob.status != "canceled")
                .values(**values)
            )
            await session.commit()

    async def _fail(self, job: TaskJob, *, message: str, retryable: bool) -> None:
        """决定是重试还是落 failed。"""
        can_retry = retryable and job.attempts < job.max_attempts
        if can_retry:
            async with self._session_factory() as session:
                await session.execute(
                    update(TaskJob)
                    .where(TaskJob.id == job.id, TaskJob.status != "canceled")
                    .values(
                        status="queued",
                        error=message,
                        retryable=True,
                        started_at=None,
                        progress=0,
                        stage="retry",
                        detail=message[:300],
                    )
                )
                await session.commit()
            logger.warning(
                "任务 %s（%s）第 %d 次失败，将重试：%s", job.id, job.kind, job.attempts, message
            )
            return

        await self._finish(job.id, status="failed", error=message, retryable=retryable)
        logger.error("任务 %s（%s）失败：%s", job.id, job.kind, message)

    # ------------------------------------------------------------------ #
    # 人工干预
    # ------------------------------------------------------------------ #
    async def cancel(self, job_id: int) -> TaskJob:
        async with self._session_factory() as session:
            job = await session.get(TaskJob, job_id)
            if job is None:
                raise AppError(ErrorCode.NOT_FOUND, "找不到这个任务。", status_code=404)
            if job.status in ("done", "failed", "canceled"):
                return job
            job.status = "canceled"
            job.stage = "canceled"
            job.finished_at = _now()
            await session.commit()
            await session.refresh(job)
            return job

    async def retry(self, job_id: int) -> TaskJob:
        """把失败/取消的任务重新排队（人工点「重试」）。"""
        async with self._session_factory() as session:
            job = await session.get(TaskJob, job_id)
            if job is None:
                raise AppError(ErrorCode.NOT_FOUND, "找不到这个任务。", status_code=404)
            if job.status in ("queued", "running"):
                return job
            job.status = "queued"
            job.attempts = 0
            job.error = ""
            job.started_at = None
            job.finished_at = None
            job.paused = False
            job.paused_reason = ""
            job.progress = 0
            job.stage = "queued"
            job.detail = ""
            await session.commit()
            await session.refresh(job)
            reason = await budget_service.job_gate(session, job)
            if reason:
                job.paused = True
                job.paused_reason = reason
                await session.commit()
            return job
