"""记账与预算接口。

分层：这里只做参数校验与转发，金额怎么算、什么时候暂停都在 `services/budget.py`（AGENTS.md §4.1）。
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session
from app.schemas.usage import (
    ApplyResultOut,
    BudgetIn,
    BudgetOut,
    BudgetStatusOut,
    BudgetUpdate,
    UsageBucket,
    UsageOut,
    utc,
)
from app.services import budget as budget_service
from app.services import usage as usage_service

router = APIRouter(prefix="/api", tags=["usage"])


def _bucket(row: dict) -> UsageBucket:
    return UsageBucket(
        key=str(row["key"]),
        calls=int(row.get("calls", 0)),
        qty=float(row.get("qty", 0.0)),
        cost=float(row.get("cost", 0.0)),
    )


@router.get("/usage", response_model=UsageOut)
async def get_usage(
    start: datetime | None = Query(default=None, alias="from", description="含；UTC 或带时区"),
    end: datetime | None = Query(default=None, alias="to", description="不含；UTC 或带时区"),
    book_id: int | None = Query(default=None),
    group_by: str = Query(default="action", pattern="^(action|kind|model)$"),
    session: AsyncSession = Depends(get_session),
) -> UsageOut:
    start_at, end_at = utc(start), utc(end)
    items = await usage_service.summary(
        session, start=start_at, end=end_at, book_id=book_id, group_by=group_by
    )
    by_kind = await usage_service.summary(
        session, start=start_at, end=end_at, book_id=book_id, group_by="kind"
    )
    total = await usage_service.total(session, start=start_at, end=end_at, book_id=book_id)
    return UsageOut(
        total=round(total, 6),
        group_by=group_by,
        items=[_bucket(row) for row in items],
        by_kind=[_bucket(row) for row in by_kind],
        start=start_at.isoformat() if start_at else None,
        end=end_at.isoformat() if end_at else None,
    )


@router.get("/budgets", response_model=list[BudgetOut])
async def list_budgets(session: AsyncSession = Depends(get_session)) -> list[BudgetOut]:
    body = await budget_service.status(session)
    return [BudgetOut(**item) for item in body["policies"]]  # type: ignore[arg-type]


@router.get("/budgets/status", response_model=BudgetStatusOut)
async def budget_status(session: AsyncSession = Depends(get_session)) -> BudgetStatusOut:
    body = await budget_service.status(session)
    return BudgetStatusOut.model_validate(body)


@router.post("/budgets", response_model=BudgetOut, status_code=201)
async def create_budget(
    payload: BudgetIn, session: AsyncSession = Depends(get_session)
) -> BudgetOut:
    created = await budget_service.create_policy(
        session,
        name=payload.name,
        scope=payload.scope,
        book_id=payload.book_id,
        period=payload.period,
        amount=payload.amount,
        on_exceed=payload.on_exceed,
        paused_kinds=payload.paused_kinds,
        enabled=payload.enabled,
    )
    return await _out_of(session, created.id)


@router.post("/budgets/resume", response_model=ApplyResultOut)
async def resume_budget(session: AsyncSession = Depends(get_session)) -> ApplyResultOut:
    """「恢复」= 按当前策略重新判一次：没超限就把暂停的任务放回去。"""
    result = await budget_service.apply_to_queue(session)
    return ApplyResultOut(**result)


@router.patch("/budgets/{budget_id}", response_model=BudgetOut)
async def update_budget(
    budget_id: int,
    payload: BudgetUpdate,
    session: AsyncSession = Depends(get_session),
) -> BudgetOut:
    await budget_service.update_policy(session, budget_id, payload.model_dump(exclude_unset=True))
    return await _out_of(session, budget_id)


@router.delete("/budgets/{budget_id}", response_model=ApplyResultOut)
async def delete_budget(
    budget_id: int, session: AsyncSession = Depends(get_session)
) -> ApplyResultOut:
    result = await budget_service.delete_policy(session, budget_id)
    return ApplyResultOut(**result)


async def _out_of(session: AsyncSession, budget_id: int) -> BudgetOut:
    body = await budget_service.status(session)
    policies = body.get("policies") or []
    for item in policies:
        if isinstance(item, dict) and int(item["id"]) == budget_id:
            return BudgetOut(**item)
    raise AssertionError(f"预算 {budget_id} 刚写完却读不到")
