"""预算与超限闸门。

口径（需求 §3.10 / 2026-12-01 拍板）：
- 周期：日 / 周 / 月，**各自一条策略**，可同时存在；按 `APP_TIMEZONE` 算自然日 / ISO 周 / 自然月。
- 范围：全库 / 单本。
- 超限动作三选一：
  1. `pause_paid_jobs`：只暂停**付费的后台任务**；免费的本地任务（分块/BM25/Edge）继续，
     用户手动点的问答/试听也放行（单次可控）。
  2. `pause_kinds`：按用户勾选的任务类型暂停（队列层）。
  3. `free_only`（默认）：付费的后台任务与同步请求全停，只留免费/本地能力。
- 超限**不删任务**：标 `paused` 并写原因，`claim()` 跳过；恢复后清标记接着跑。

「免费」的判定：供应商上的 `cost_class`。`free` 才算免费，`unknown` 按付费处理
（宁可少花，也不要在未知单价时闷头刷账单）。Edge-TTS 不是供应商，恒为免费。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.errors import AppError, ErrorCode
from app.db.models import Budget, Provider, TaskJob
from app.services import providers as provider_service
from app.services import usage

logger = logging.getLogger("novel.budget")

PERIODS = ("day", "week", "month")
ON_EXCEED = ("pause_paid_jobs", "pause_kinds", "free_only")

# 能力 → 后台任务类型。队列暂停按任务类型落地，计价却按能力算，所以需要这张映射。
CAPABILITY_JOB_KINDS: dict[str, tuple[str, ...]] = {
    "llm": ("summary", "book_summary"),
    "embed": ("embed",),
    "image": ("image",),
    "tts": ("tts",),
}

# 反查：任务类型 → 能力。没有映射的任务（chunk/bm25/vacuum/cleanup）纯本地，永远免费。
JOB_CAPABILITY: dict[str, str] = {
    job_kind: capability
    for capability, job_kinds in CAPABILITY_JOB_KINDS.items()
    for job_kind in job_kinds
}

PAUSE_REASON_PREFIX = "预算："


def _zone() -> ZoneInfo:
    try:
        return ZoneInfo(settings.app_timezone)
    except (ZoneInfoNotFoundError, ValueError):
        logger.warning("时区 %s 不可用，预算周期改用 UTC", settings.app_timezone)
        return ZoneInfo("UTC")


def period_bounds(
    period: str, *, now: datetime | None = None, zone: ZoneInfo | None = None
) -> tuple[datetime, datetime]:
    """返回该周期的 [start, end)（UTC）。周期边界用本地时区算，存储仍是 UTC。"""
    tz = zone or _zone()
    moment = (now or datetime.now(UTC)).astimezone(tz)

    if period == "day":
        start_local = moment.replace(hour=0, minute=0, second=0, microsecond=0)
        end_local = start_local + timedelta(days=1)
    elif period == "week":
        monday = moment - timedelta(days=moment.weekday())
        start_local = monday.replace(hour=0, minute=0, second=0, microsecond=0)
        end_local = start_local + timedelta(days=7)
    elif period == "month":
        start_local = moment.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        year, month = start_local.year, start_local.month
        end_local = (
            start_local.replace(year=year + 1, month=1)
            if month == 12
            else start_local.replace(month=month + 1)
        )
    else:
        raise ValueError(f"未知预算周期：{period}")

    return start_local.astimezone(UTC), end_local.astimezone(UTC)


@dataclass(slots=True)
class Guard:
    """一次预算判定的结果。所有入口都只看它，不各自去算钱。"""

    queue_paid_blocked: bool = False
    sync_paid_blocked: bool = False
    blocked_job_kinds: frozenset[str] = frozenset()
    reasons: tuple[str, ...] = field(default_factory=tuple)

    @property
    def blocked(self) -> bool:
        return self.queue_paid_blocked or self.sync_paid_blocked or bool(self.blocked_job_kinds)

    def job_blocked(self, job_kind: str, *, paid: bool) -> bool:
        if job_kind in self.blocked_job_kinds:
            return True
        return paid and self.queue_paid_blocked

    def sync_blocked(self, *, paid: bool) -> bool:
        return paid and self.sync_paid_blocked

    def reason_text(self) -> str:
        return "；".join(self.reasons) if self.reasons else "预算未超限"


def is_free(provider: Provider | None) -> bool:
    """没有供应商（Edge/本地免费）或显式 `cost_class=free` 才算免费。"""
    if provider is None:
        return True
    return provider.cost_class == "free"


def _paused_kinds(raw: str | None) -> frozenset[str]:
    if not raw:
        return frozenset()
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return frozenset()
    if not isinstance(data, list):
        return frozenset()
    return frozenset(str(item) for item in data if isinstance(item, str))


async def list_policies(session: AsyncSession) -> list[Budget]:
    rows = await session.scalars(select(Budget).order_by(Budget.period, Budget.id))
    return list(rows)


async def _spend(session: AsyncSession, policy: Budget) -> float:
    start, end = period_bounds(policy.period)
    book_id = policy.book_id if policy.scope == "book" else None
    return await usage.total(session, start=start, end=end, book_id=book_id)


async def guard(session: AsyncSession, *, book_id: int | None = None) -> Guard:
    """算出「现在什么该被拦」。逐条策略判断，取并集（最严格的那个生效）。"""
    queue_paid = False
    sync_paid = False
    blocked_kinds: set[str] = set()
    reasons: list[str] = []

    for policy in await list_policies(session):
        if not policy.enabled:
            continue
        if policy.scope == "book" and policy.book_id != book_id:
            continue
        if policy.scope == "book" and policy.book_id is None:
            continue

        spent = await _spend(session, policy)
        if spent < float(policy.amount):
            continue

        label = policy.name or f"{policy.period}/{policy.scope}"
        reasons.append(f"{label} 已花 ¥{spent:.4f}，达到上限 ¥{policy.amount:.4f}")
        if policy.on_exceed == "pause_paid_jobs":
            queue_paid = True
        elif policy.on_exceed == "free_only":
            queue_paid = True
            sync_paid = True
        elif policy.on_exceed == "pause_kinds":
            blocked_kinds |= set(_paused_kinds(policy.paused_kinds_json))

    return Guard(
        queue_paid_blocked=queue_paid,
        sync_paid_blocked=sync_paid,
        blocked_job_kinds=frozenset(blocked_kinds),
        reasons=tuple(reasons),
    )


async def _paid_capabilities(session: AsyncSession) -> dict[str, bool]:
    """各能力当前用到的默认供应商是不是付费的。没有供应商 = 免费。"""
    result: dict[str, bool] = {}
    for capability in CAPABILITY_JOB_KINDS:
        provider = await provider_service.default_provider(session, capability)
        result[capability] = not is_free(provider)
    return result


async def blocked_job_kind_set(session: AsyncSession, current: Guard) -> set[str]:
    """当前应暂停的任务类型集合（含「付费能力」展开成具体 job.kind）。"""
    kinds = set(current.blocked_job_kinds)
    if current.queue_paid_blocked:
        paid = await _paid_capabilities(session)
        for capability, job_kinds in CAPABILITY_JOB_KINDS.items():
            if paid.get(capability, True):
                kinds |= set(job_kinds)
    return kinds


async def job_gate(session: AsyncSession, job: TaskJob) -> str | None:
    """任务能不能跑。返回 `None` = 放行；否则返回暂停原因。"""
    current = await guard(session, book_id=job.book_id)
    if not current.blocked:
        return None

    capability = JOB_CAPABILITY.get(job.kind)
    provider = (
        await provider_service.default_provider(session, capability)
        if capability is not None
        else None
    )
    paid = capability is not None and not is_free(provider)
    if current.job_blocked(job.kind, paid=paid):
        return PAUSE_REASON_PREFIX + current.reason_text()
    return None


async def apply_to_queue(session: AsyncSession) -> dict[str, int]:
    """把当前判定落到队列上：该停的停、该恢复的恢复。返回 {paused, resumed}。"""
    current = await guard(session)
    kinds = await blocked_job_kind_set(session, current)
    reason = (PAUSE_REASON_PREFIX + current.reason_text())[:300]
    paused = resumed = 0

    if kinds:
        result = await session.execute(
            update(TaskJob)
            .where(
                TaskJob.status == "queued",
                TaskJob.paused.is_(False),
                TaskJob.kind.in_(sorted(kinds)),
            )
            .values(paused=True, paused_reason=reason)
        )
        paused = int(result.rowcount or 0)
        result = await session.execute(
            update(TaskJob)
            .where(
                TaskJob.status == "queued",
                TaskJob.paused.is_(True),
                TaskJob.paused_reason.like(f"{PAUSE_REASON_PREFIX}%"),
                TaskJob.kind.not_in(sorted(kinds)),
            )
            .values(paused=False, paused_reason="")
        )
        resumed = int(result.rowcount or 0)
    else:
        # 没有该停的：把之前因预算暂停的全部恢复
        result = await session.execute(
            update(TaskJob)
            .where(
                TaskJob.status == "queued",
                TaskJob.paused.is_(True),
                TaskJob.paused_reason.like(f"{PAUSE_REASON_PREFIX}%"),
            )
            .values(paused=False, paused_reason="")
        )
        resumed = int(result.rowcount or 0)

    await session.commit()
    if paused or resumed:
        logger.info("预算闸门：暂停 %d 个、恢复 %d 个任务", paused, resumed)
    return {"paused": paused, "resumed": resumed}


async def ensure_allowed(
    session: AsyncSession,
    *,
    capability: str,
    provider: Provider | None,
    book_id: int | None = None,
    action: str = "",
) -> None:
    """同步请求（问答/试听/单张重画/克隆）的闸门。超限直接抛 `budget_exceeded`。"""
    current = await guard(session, book_id=book_id)
    if not current.sync_blocked(paid=not is_free(provider)):
        return
    raise AppError(
        ErrorCode.BUDGET_EXCEEDED,
        "预算已超限，这个操作会产生费用，已拦下。"
        f"（{current.reason_text()}）请调高预算、切换免费能力，或等下一个周期。",
        detail={"action": action, "capability": capability, "reasons": list(current.reasons)},
        status_code=409,
    )


async def create_policy(
    session: AsyncSession,
    *,
    name: str,
    scope: str,
    book_id: int | None,
    period: str,
    amount: float,
    on_exceed: str,
    paused_kinds: list[str] | None = None,
    enabled: bool = True,
) -> Budget:
    policy = Budget(
        name=name.strip(),
        scope=scope,
        book_id=book_id if scope == "book" else None,
        period=period,
        amount=max(0.0, float(amount)),
        on_exceed=on_exceed,
        paused_kinds_json=json.dumps(paused_kinds or [], ensure_ascii=False),
        enabled=enabled,
    )
    session.add(policy)
    await session.commit()
    await session.refresh(policy)
    await apply_to_queue(session)
    return policy


async def update_policy(session: AsyncSession, policy_id: int, fields: dict) -> Budget:
    policy = await session.get(Budget, policy_id)
    if policy is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这条预算。", status_code=404)

    if "name" in fields and fields["name"] is not None:
        policy.name = str(fields["name"]).strip()
    if "scope" in fields and fields["scope"] is not None:
        policy.scope = fields["scope"]
    if "book_id" in fields:
        policy.book_id = fields["book_id"] if policy.scope == "book" else None
    if "period" in fields and fields["period"] is not None:
        policy.period = fields["period"]
    if "amount" in fields and fields["amount"] is not None:
        policy.amount = max(0.0, float(fields["amount"]))
    if "on_exceed" in fields and fields["on_exceed"] is not None:
        policy.on_exceed = fields["on_exceed"]
    if "paused_kinds" in fields and fields["paused_kinds"] is not None:
        policy.paused_kinds_json = json.dumps(fields["paused_kinds"], ensure_ascii=False)
    if "enabled" in fields and fields["enabled"] is not None:
        policy.enabled = bool(fields["enabled"])

    await session.commit()
    await session.refresh(policy)
    await apply_to_queue(session)
    return policy


async def delete_policy(session: AsyncSession, policy_id: int) -> dict[str, int]:
    policy = await session.get(Budget, policy_id)
    if policy is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这条预算。", status_code=404)
    await session.delete(policy)
    await session.commit()
    return await apply_to_queue(session)


async def status(session: AsyncSession) -> dict[str, object]:
    """给界面用：每条策略花了多少、还剩多少，以及当前被暂停的任务数。"""
    current = await guard(session)
    policies: list[dict[str, object]] = []
    for policy in await list_policies(session):
        start, end = period_bounds(policy.period)
        spent = await _spend(session, policy)
        policies.append(
            {
                "id": policy.id,
                "name": policy.name,
                "scope": policy.scope,
                "book_id": policy.book_id,
                "period": policy.period,
                "amount": round(float(policy.amount), 6),
                "spent": round(spent, 6),
                "remaining": round(max(0.0, float(policy.amount) - spent), 6),
                "exceeded": spent >= float(policy.amount),
                "on_exceed": policy.on_exceed,
                "paused_kinds": sorted(_paused_kinds(policy.paused_kinds_json)),
                "enabled": policy.enabled,
                "period_start": start.isoformat(),
                "period_end": end.isoformat(),
            }
        )

    rows = (
        await session.execute(
            select(TaskJob.kind, func.count(TaskJob.id))
            .where(TaskJob.paused.is_(True), TaskJob.status == "queued")
            .group_by(TaskJob.kind)
        )
    ).all()

    return {
        "policies": policies,
        "guard": {
            "queue_paid_blocked": current.queue_paid_blocked,
            "sync_paid_blocked": current.sync_paid_blocked,
            "blocked_job_kinds": sorted(current.blocked_job_kinds),
            "reasons": list(current.reasons),
            "blocked": current.blocked,
        },
        "paused_jobs": {row[0]: int(row[1]) for row in rows},
        "paused_total": sum(int(row[1]) for row in rows),
    }
