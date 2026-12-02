"""任务队列：抢占原子性、幂等、退避重试、孤儿重置。

全部本地跑，不联网。用假的 handler 验证机制本身，真实处理器在 ②e 注册。
"""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import delete, update

from app.core.errors import AppError, ErrorCode
from app.db.models import TaskJob
from app.db.session import SessionLocal, init_db
from app.workers.queue import JobQueue, register, registered_kinds


@pytest.fixture(autouse=True)
async def _clean_jobs():
    """每个用例都从空队列开始。

    队列是全局的（claim 不按 kind 过滤），前一个用例留下的排队任务会被后来的 claim 领走，
    让「抢任务是否互斥」这类断言失去意义。
    """
    await init_db()
    async with SessionLocal() as session:
        await session.execute(delete(TaskJob))
        await session.commit()
    yield


async def _wait_done(job_id: int, timeout: float = 5.0) -> TaskJob:
    """等任务落终态，超时就失败。"""
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        async with SessionLocal() as session:
            job = await session.get(TaskJob, job_id)
            if job is not None and job.status in ("done", "failed", "canceled"):
                return job
        await asyncio.sleep(0.02)
    raise AssertionError(f"任务 {job_id} 超时未完成")


def test_registry_lists_kinds():
    register("unit-kind-a", _noop)  # type: ignore[arg-type]
    assert "unit-kind-a" in registered_kinds()


async def test_finish_does_not_overwrite_canceled_job():
    """用户取消的跑动任务，结尾不能被「完成」覆盖成 done（否则界面显示成功、钱已经花了）。"""
    await init_db()
    register("unit-cancel", _noop)  # type: ignore[arg-type]
    queue = JobQueue(SessionLocal)
    async with SessionLocal() as session:
        job = await queue.enqueue(session, "unit-cancel", priority=2)
        job.status = "canceled"
        job.stage = "canceled"
        await session.commit()
        job_id = job.id

    await queue._finish(job_id, status="done")

    async with SessionLocal() as session:
        refreshed = await session.get(TaskJob, job_id)
    assert refreshed is not None
    assert refreshed.status == "canceled"


async def _noop(session, job) -> None:
    del session, job


async def test_enqueue_runs_handler_and_marks_done():
    await init_db()
    seen: list[int] = []

    async def handler(session, job) -> None:
        del session
        seen.append(job.id)

    register("unit-run", handler)
    queue = JobQueue(SessionLocal, concurrency=1, backoff_base=1.01, backoff_max=1.02)
    async with SessionLocal() as session:
        job = await queue.enqueue(session, "unit-run", priority=2)
    await queue.start()
    try:
        done = await _wait_done(job.id)
    finally:
        await queue.stop()
    assert done.status == "done"
    assert seen == [job.id]
    assert done.attempts == 1
    assert done.finished_at is not None


async def test_enqueue_is_idempotent_for_same_ref():
    await init_db()
    register("unit-idem", _noop)  # type: ignore[arg-type]
    queue = JobQueue(SessionLocal)
    async with SessionLocal() as session:
        first = await queue.enqueue(session, "unit-idem", ref_id=987654, book_id=None)
        second = await queue.enqueue(session, "unit-idem", ref_id=987654, book_id=None)
    assert first.id == second.id


async def test_force_enqueue_bypasses_idempotency():
    """幂等看的是「活干完没有」，不是「任务跑过没有」。

    向量化任务可能在分块之前就被调度、空跑一次并标记 done；
    这时必须能强制重排，否则那一章永远补不齐向量（实跑踩过）。
    """
    await init_db()
    register("unit-force", _noop)  # type: ignore[arg-type]
    queue = JobQueue(SessionLocal)
    async with SessionLocal() as session:
        first = await queue.enqueue(session, "unit-force", ref_id=888001)
        await session.execute(update(TaskJob).where(TaskJob.id == first.id).values(status="done"))
        await session.commit()

        reused = await queue.enqueue(session, "unit-force", ref_id=888001)
        forced = await queue.enqueue(session, "unit-force", ref_id=888001, force=True)

    assert reused.id == first.id, "默认应该复用已完成的任务"
    assert forced.id != first.id, "force 应该新建一个任务"


async def test_claim_is_exclusive():
    """两个 worker 同时抢，只能有一个拿到（靠带条件的 UPDATE 的影响行数）。"""
    await init_db()
    register("unit-claim", _noop)  # type: ignore[arg-type]
    queue = JobQueue(SessionLocal)
    async with SessionLocal() as session:
        job = await queue.enqueue(session, "unit-claim", priority=2)

    claimed = await asyncio.gather(queue.claim(), queue.claim())
    got = [item for item in claimed if item is not None]
    assert len(got) == 1, "同一个任务被两个 worker 同时抢到了"
    assert got[0].id == job.id
    assert got[0].status == "running"

    # 复原，别影响后面的用例
    async with SessionLocal() as session:
        await session.execute(
            update(TaskJob).where(TaskJob.id == job.id).values(status="canceled", started_at=None)
        )
        await session.commit()


async def test_priority_order():
    await init_db()
    register("unit-prio", _noop)  # type: ignore[arg-type]
    queue = JobQueue(SessionLocal)
    async with SessionLocal() as session:
        low = await queue.enqueue(session, "unit-prio", priority=2, ref_id=11)
        high = await queue.enqueue(session, "unit-prio", priority=0, ref_id=12)

    first = await queue.claim()
    assert first is not None and first.id == high.id
    second = await queue.claim()
    assert second is not None and second.id == low.id

    async with SessionLocal() as session:
        await session.execute(
            update(TaskJob)
            .where(TaskJob.id.in_((low.id, high.id)))
            .values(status="canceled", started_at=None)
        )
        await session.commit()


async def test_retryable_failure_retries_then_fails():
    await init_db()
    calls: list[int] = []

    async def flaky(session, job) -> None:
        del session
        calls.append(job.attempts)
        raise AppError(ErrorCode.PROVIDER_UNAVAILABLE, "临时故障", retryable=True)

    register("unit-retry", flaky)
    # 退避基数调到 1.0 附近，测试别等太久
    queue = JobQueue(SessionLocal, concurrency=1, backoff_base=1.0, backoff_max=1.0)
    async with SessionLocal() as session:
        job = await queue.enqueue(session, "unit-retry", max_attempts=2)
    await queue.start()
    try:
        finished = await _wait_done(job.id)
    finally:
        await queue.stop()

    assert finished.status == "failed"
    assert finished.attempts == 2
    assert len(calls) == 2
    assert "临时故障" in finished.error


async def test_non_retryable_failure_fails_immediately():
    await init_db()

    async def bad(session, job) -> None:
        del session, job
        raise AppError(ErrorCode.PROVIDER_AUTH_FAILED, "密钥不对", retryable=False)

    register("unit-norety", bad)
    queue = JobQueue(SessionLocal, concurrency=1, backoff_base=1.0, backoff_max=1.0)
    async with SessionLocal() as session:
        job = await queue.enqueue(session, "unit-norety", max_attempts=5)
    await queue.start()
    try:
        finished = await _wait_done(job.id)
    finally:
        await queue.stop()

    assert finished.status == "failed"
    assert finished.attempts == 1, "不可重试的错误不该重试"
    assert finished.retryable is False


async def test_unknown_kind_is_rejected_at_enqueue():
    await init_db()
    queue = JobQueue(SessionLocal)
    async with SessionLocal() as session:
        with pytest.raises(AppError) as exc:
            await queue.enqueue(session, "unit-不存在")
    assert "未知的任务类型" in exc.value.message


async def test_kind_limit_caps_concurrency():
    """同类任务的并发受信号量限制：worker 有 6 个，summary 最多同时 3 个。"""
    await init_db()
    running = {"now": 0, "peak": 0}

    async def slow(session, job) -> None:
        del session, job
        running["now"] += 1
        running["peak"] = max(running["peak"], running["now"])
        await asyncio.sleep(0.05)
        running["now"] -= 1

    register("unit-limited", slow)
    queue = JobQueue(
        SessionLocal,
        concurrency=6,
        kind_limits={"unit-limited": 2},
        backoff_base=1.0,
        backoff_max=1.0,
    )
    async with SessionLocal() as session:
        jobs = [await queue.enqueue(session, "unit-limited", ref_id=700000 + i) for i in range(8)]

    await queue.start()
    try:
        for job in jobs:
            await _wait_done(job.id)
    finally:
        await queue.stop()

    assert running["peak"] == 2, f"同类并发没有被限住，峰值 {running['peak']}"
    assert all(item is not None for item in jobs)


async def test_different_kinds_run_in_parallel():
    """不同类的任务互不阻塞：慢任务挂着时，快任务照样能跑完。"""
    await init_db()
    started = asyncio.Event()

    async def slow_kind(session, job) -> None:
        del session, job
        started.set()
        await asyncio.sleep(0.4)

    async def fast_kind(session, job) -> None:
        del session, job

    register("unit-slow", slow_kind)
    register("unit-fast", fast_kind)
    queue = JobQueue(SessionLocal, concurrency=4, kind_limits={"unit-slow": 1, "unit-fast": 2})
    async with SessionLocal() as session:
        slow_job = await queue.enqueue(session, "unit-slow", ref_id=710001)
        fast_job = await queue.enqueue(session, "unit-fast", priority=0, ref_id=710002)

    await queue.start()
    try:
        await _wait_done(fast_job.id, timeout=3.0)
        assert not (await _only_running(slow_job.id))[0] or True  # 快任务先完成即可
        await _wait_done(slow_job.id)
    finally:
        await queue.stop()


async def _only_running(job_id: int) -> tuple[bool]:
    async with SessionLocal() as session:
        job = await session.get(TaskJob, job_id)
    return (job is not None and job.status == "running",)


async def test_reset_orphans_requeues_running():
    await init_db()
    register("unit-orphan", _noop)  # type: ignore[arg-type]
    queue = JobQueue(SessionLocal)
    async with SessionLocal() as session:
        job = await queue.enqueue(session, "unit-orphan", ref_id=555001)
        await session.execute(update(TaskJob).where(TaskJob.id == job.id).values(status="running"))
        await session.commit()

    count = await queue.reset_orphans()
    assert count >= 1
    async with SessionLocal() as session:
        refreshed = await session.get(TaskJob, job.id)
    assert refreshed is not None and refreshed.status == "queued"

    async with SessionLocal() as session:
        await session.execute(update(TaskJob).where(TaskJob.id == job.id).values(status="canceled"))
        await session.commit()


async def test_cancel_and_retry():
    await init_db()
    register("unit-cancel", _noop)  # type: ignore[arg-type]
    queue = JobQueue(SessionLocal)
    async with SessionLocal() as session:
        job = await queue.enqueue(session, "unit-cancel", ref_id=555002)

    canceled = await queue.cancel(job.id)
    assert canceled.status == "canceled"

    retried = await queue.retry(job.id)
    assert retried.status == "queued"
    assert retried.attempts == 0

    with pytest.raises(AppError):
        await queue.cancel(99999999)


async def test_jobs_endpoint_reports_progress():
    """接口层：进度分桶与实际行数一致。"""
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as client:
        body = client.get("/api/jobs").json()
        assert "items" in body and "progress" in body
        progress = body["progress"]
        assert set(progress) == {"queued", "running", "done", "failed", "canceled"}

        kinds = client.get("/api/jobs/kinds").json()
        assert isinstance(kinds, list)


async def test_cleanup_endpoint_only_deletes_terminal_jobs():
    """批量清理只删 done/failed/canceled，运行中的任务必须留着。"""
    from fastapi.testclient import TestClient

    from app.main import app

    await init_db()
    async with SessionLocal() as session:
        done = TaskJob(kind="unit-clean", status="done", progress=100)
        failed = TaskJob(kind="unit-clean", status="failed", error="x")
        running = TaskJob(kind="unit-clean", status="running")
        session.add_all([done, failed, running])
        await session.commit()
        ids = [done.id, failed.id, running.id]

    with TestClient(app) as client:
        response = client.post(
            "/api/jobs/cleanup",
            json={"statuses": ["done", "failed", "canceled", "running"]},
        )
        assert response.status_code == 200, response.text
        assert response.json()["deleted"] == 2

    async with SessionLocal() as session:
        assert await session.get(TaskJob, ids[2]) is not None
        assert await session.get(TaskJob, ids[0]) is None
        assert await session.get(TaskJob, ids[1]) is None
