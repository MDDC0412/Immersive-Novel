"""M5 记账与预算：计价、周期边界、超限判定、队列暂停/恢复。

全部本地跑，不联网。单价与金额都是算出来的，测试直接断言到小数。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import delete, select, update

from app.core.errors import AppError, ErrorCode
from app.db.models import Book, Budget, Provider, TaskJob, UsageEvent
from app.db.session import SessionLocal, init_db
from app.services import budget, usage
from app.workers.queue import JobQueue, register

SHANGHAI = ZoneInfo("Asia/Shanghai")


@pytest.fixture(autouse=True)
async def _clean():
    """每次从空账本、空预算、空队列开始（测试库在同一个临时目录里共享）。"""
    await init_db()
    async with SessionLocal() as session:
        for model in (UsageEvent, Budget, TaskJob, Provider):
            await session.execute(delete(model))
        await session.commit()
    yield


async def _provider(
    session,
    *,
    kind: str = "llm",
    cost_class: str = "paid",
    pricing: dict | None = None,
    model: str = "unit-model",
) -> Provider:
    row = Provider(
        kind=kind,
        name=f"unit-{kind}",
        protocol="openai",
        base_url="http://127.0.0.1:9",
        api_key_enc="",
        model=model,
        pricing_json=json.dumps(pricing or {}),
        cost_class=cost_class,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


async def _policy(session, **kwargs) -> Budget:
    row = Budget(
        name=kwargs.pop("name", "测试预算"),
        scope=kwargs.pop("scope", "global"),
        period=kwargs.pop("period", "month"),
        amount=kwargs.pop("amount", 0.0),
        on_exceed=kwargs.pop("on_exceed", "free_only"),
        **kwargs,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


# --------------------------------------------------------------------------- #
# 周期边界
# --------------------------------------------------------------------------- #
def test_period_bounds_use_shanghai_calendar():
    # 2026-12-01 00:30（上海）= 2026-11-30 16:30 UTC
    now = datetime(2026, 11, 30, 16, 30, tzinfo=UTC)

    day_start, day_end = budget.period_bounds("day", now=now, zone=SHANGHAI)
    assert day_start == datetime(2026, 11, 30, 16, 0, tzinfo=UTC)
    assert day_end == datetime(2026, 12, 1, 16, 0, tzinfo=UTC)

    week_start, week_end = budget.period_bounds("week", now=now, zone=SHANGHAI)
    # 2026-12-01 是周二；ISO 周从周一 2026-11-30 00:00 +08 起算
    assert week_start == datetime(2026, 11, 29, 16, 0, tzinfo=UTC)
    assert week_end == datetime(2026, 12, 6, 16, 0, tzinfo=UTC)

    month_start, month_end = budget.period_bounds("month", now=now, zone=SHANGHAI)
    assert month_start == datetime(2026, 11, 30, 16, 0, tzinfo=UTC)
    assert month_end == datetime(2026, 12, 31, 16, 0, tzinfo=UTC)


def test_december_month_rolls_over_to_next_year():
    now = datetime(2026, 12, 20, 4, 0, tzinfo=UTC)  # 上海 12-20 12:00
    start, end = budget.period_bounds("month", now=now, zone=SHANGHAI)
    assert start == datetime(2026, 11, 30, 16, 0, tzinfo=UTC)
    assert end == datetime(2026, 12, 31, 16, 0, tzinfo=UTC)  # 2027-01-01 00:00 +08


# --------------------------------------------------------------------------- #
# 计价
# --------------------------------------------------------------------------- #
async def test_llm_cost_uses_input_and_output_prices():
    async with SessionLocal() as session:
        provider = await _provider(session, pricing={"input_per_1m": 1.0, "output_per_1m": 2.0})
        event = await usage.record_llm(
            session,
            provider,
            action="chat",
            tokens_in=1_000_000,
            tokens_out=1_000_000,
        )
    assert event.kind == "llm"
    assert event.qty == 2_000_000
    assert event.cost == 3.0
    assert event.unit == "tokens"
    assert "in=1000000 out=1000000" in event.note


async def test_tts_and_embed_prices():
    async with SessionLocal() as session:
        tts_provider = await _provider(session, kind="tts", pricing={"per_1m_chars": 10.0})
        embed_provider = await _provider(session, kind="embed", pricing={"per_1m_tokens": 0.5})
        tts = await usage.record_tts(session, tts_provider, chars=1000, book_id=None, ref_id=None)
        free = await usage.record_tts(session, None, chars=1000, free=True)
        embed = await usage.record_embed(session, embed_provider, tokens=1_000_000)

    assert tts.cost == pytest.approx(0.01)
    assert tts.unit_price == pytest.approx(0.00001)
    assert free.cost == 0.0
    assert free.unit_price == 0.0
    assert embed.cost == pytest.approx(0.5)


async def test_missing_price_is_zero_but_flagged():
    """没填单价 = 不知道，不是免费。金额按 0 记，但 note 必须写明。"""
    async with SessionLocal() as session:
        provider = await _provider(session, pricing={})
        event = await usage.record_llm(
            session, provider, action="summary", tokens_in=100, tokens_out=50
        )
    assert event.cost == 0.0
    assert "未配置单价" in event.note


async def test_summary_groups_by_action():
    async with SessionLocal() as session:
        provider = await _provider(session, pricing={"input_per_1m": 1.0, "output_per_1m": 1.0})
        await usage.record_llm(session, provider, action="chat", tokens_in=1_000_000, tokens_out=0)
        await usage.record_llm(session, provider, action="chat", tokens_in=500_000, tokens_out=0)
        await usage.record_llm(session, provider, action="summary", tokens_in=250_000, tokens_out=0)
        rows = await usage.summary(session, group_by="action")

    by_key = {row["key"]: row for row in rows}
    assert by_key["chat"]["calls"] == 2
    assert by_key["chat"]["cost"] == pytest.approx(1.5)
    assert by_key["summary"]["cost"] == pytest.approx(0.25)


# --------------------------------------------------------------------------- #
# 超限判定
# --------------------------------------------------------------------------- #
async def test_free_only_blocks_paid_sync_calls():
    async with SessionLocal() as session:
        paid = await _provider(session)
        free = await _provider(session, cost_class="free", model="free-model")
        await _policy(session, amount=0.0, on_exceed="free_only")

        with pytest.raises(AppError) as exc:
            await budget.ensure_allowed(session, capability="llm", provider=paid, action="chat")
        assert exc.value.code == ErrorCode.BUDGET_EXCEEDED
        assert exc.value.status_code == 409

        # 免费供应商照常放行
        await budget.ensure_allowed(session, capability="llm", provider=free, action="chat")

        current = await budget.guard(session)
    assert current.queue_paid_blocked is True
    assert current.sync_paid_blocked is True


async def test_pause_paid_jobs_does_not_block_sync_requests():
    """「只停付费队列」的语义：后台任务停，用户手点的单次问答仍放行。"""
    async with SessionLocal() as session:
        paid = await _provider(session)
        await _policy(session, amount=0.0, on_exceed="pause_paid_jobs")
        await budget.ensure_allowed(session, capability="llm", provider=paid, action="chat")
        current = await budget.guard(session)
    assert current.queue_paid_blocked is True
    assert current.sync_paid_blocked is False


async def test_pause_kinds_only_pauses_selected_kinds():
    async with SessionLocal() as session:
        await _policy(
            session,
            amount=0.0,
            on_exceed="pause_kinds",
            paused_kinds_json=json.dumps(["tts"]),
        )
        tts_job = TaskJob(kind="tts", status="queued")
        image_job = TaskJob(kind="image", status="queued")
        session.add_all([tts_job, image_job])
        await session.commit()

        result = await budget.apply_to_queue(session)
        await session.refresh(tts_job)
        await session.refresh(image_job)
        gate_tts = await budget.job_gate(session, tts_job)
        gate_image = await budget.job_gate(session, image_job)

    assert result["paused"] == 1
    assert tts_job.paused is True
    assert image_job.paused is False
    assert gate_tts is not None and gate_tts.startswith(budget.PAUSE_REASON_PREFIX)
    assert gate_image is None


async def test_expanding_to_paid_kinds_pauses_every_paid_queue():
    async with SessionLocal() as session:
        await _provider(session, kind="tts", cost_class="paid")
        await _provider(session, kind="image", cost_class="paid")
        await _provider(session, kind="embed", cost_class="free", model="free-embed")
        await _policy(session, amount=0.0, on_exceed="pause_paid_jobs")

        tts_job = TaskJob(kind="tts", status="queued")
        image_job = TaskJob(kind="image", status="queued")
        embed_job = TaskJob(kind="embed", status="queued")
        chunk_job = TaskJob(kind="chunk", status="queued")
        session.add_all([tts_job, image_job, embed_job, chunk_job])
        await session.commit()

        result = await budget.apply_to_queue(session)
        for row in (tts_job, image_job, embed_job, chunk_job):
            await session.refresh(row)

    assert result["paused"] == 2
    assert tts_job.paused is True
    assert image_job.paused is True
    assert embed_job.paused is False, "免费供应商的 embedding 不该停"
    assert chunk_job.paused is False, "纯本地任务永远免费"


async def test_resume_clears_pause_when_budget_is_raised():
    async with SessionLocal() as session:
        await _provider(session, kind="tts", cost_class="paid")
        policy = await _policy(session, amount=0.0, on_exceed="free_only")
        job = TaskJob(kind="tts", status="queued")
        session.add(job)
        await session.commit()
        await budget.apply_to_queue(session)
        await session.refresh(job)
        assert job.paused is True

        # 调高预算 → 恢复
        await session.execute(update(Budget).where(Budget.id == policy.id).values(amount=100.0))
        await session.commit()
        result = await budget.apply_to_queue(session)
        await session.refresh(job)

    assert result["resumed"] == 1
    assert job.paused is False
    assert job.paused_reason == ""


async def test_book_scoped_budget_only_counts_that_book():
    async with SessionLocal() as session:
        book = Book(
            title="预算测试书",
            source_format="txt",
            file_path="uploads/unit-budget.txt",
            file_sha256="unit-budget-sha",
        )
        other = Book(
            title="另一本",
            source_format="txt",
            file_path="uploads/unit-budget-2.txt",
            file_sha256="unit-budget-sha-2",
        )
        session.add_all([book, other])
        await session.commit()
        await session.refresh(book)
        await session.refresh(other)

        await _policy(session, scope="book", book_id=book.id, amount=0.0)
        paid = await _provider(session, kind="tts")

        await usage.record_tts(session, paid, chars=10, book_id=other.id)
        other_guard = await budget.guard(session, book_id=other.id)
        this_guard = await budget.guard(session, book_id=book.id)

    assert other_guard.blocked is False, "另一本书的花费不该算到这本头上"
    assert this_guard.blocked is True


async def test_status_reports_spend_and_paused_jobs():
    async with SessionLocal() as session:
        await _provider(session, kind="tts", cost_class="paid", pricing={"per_1m_chars": 1.0})
        policy = await _policy(
            session, name="日预算", period="day", amount=0.0, on_exceed="free_only"
        )
        await usage.record_tts(session, None, chars=1000, free=True)
        job = TaskJob(kind="tts", status="queued")
        session.add(job)
        await session.commit()
        await budget.apply_to_queue(session)

        body = await budget.status(session)

    assert body["paused_total"] >= 1
    assert body["guard"]["queue_paid_blocked"] is True
    assert body["policies"][0]["period"] == "day"
    assert body["policies"][0]["remaining"] == pytest.approx(0.0)
    assert body["paused_jobs"].get("tts", 0) >= 1
    assert policy.id == body["policies"][0]["id"]


# --------------------------------------------------------------------------- #
# 队列闸门
# --------------------------------------------------------------------------- #
async def _noop(session, job) -> None:
    del session, job


async def test_enqueue_marks_job_paused_when_over_budget():
    await init_db()
    register("tts", _noop)  # type: ignore[arg-type]
    async with SessionLocal() as session:
        await _provider(session, kind="tts", cost_class="paid")
        await _policy(session, amount=0.0, on_exceed="free_only")
        queue = JobQueue(SessionLocal)
        job = await queue.enqueue(session, "tts", ref_id=900001)

    assert job.paused is True
    assert job.paused_reason.startswith(budget.PAUSE_REASON_PREFIX)


async def test_claim_skips_paused_jobs():
    await init_db()
    register("tts", _noop)  # type: ignore[arg-type]
    async with SessionLocal() as session:
        queue = JobQueue(SessionLocal)
        job = await queue.enqueue(session, "tts", ref_id=900002)
        await session.execute(update(TaskJob).where(TaskJob.id == job.id).values(paused=True))
        await session.commit()

        claimed = await queue.claim()
        rows = (await session.scalars(select(TaskJob))).all()

    assert claimed is None
    assert rows[0].status == "queued"


async def test_budget_api_roundtrip():
    """接口层：建预算 → 看状态 → 恢复 → 删除。不启动 lifespan，只测路由与 schema。"""
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://unit") as client:
        usage_body = (await client.get("/api/usage")).json()
        assert usage_body["total"] == 0.0

        created = await client.post(
            "/api/budgets",
            json={
                "name": "日预算",
                "period": "day",
                "amount": 5,
                "on_exceed": "free_only",
            },
        )
        assert created.status_code == 201, created.text
        budget = created.json()
        assert budget["period"] == "day"
        assert budget["amount"] == 5.0
        assert budget["remaining"] == 5.0

        status = (await client.get("/api/budgets/status")).json()
        assert len(status["policies"]) == 1
        assert status["policies"][0]["id"] == budget["id"]
        assert status["guard"]["blocked"] is False

        resumed = await client.post("/api/budgets/resume")
        assert resumed.status_code == 200

        deleted = await client.delete(f"/api/budgets/{budget['id']}")
        assert deleted.status_code == 200
        assert (await client.get("/api/budgets")).json() == []
