"""记账与预算的请求 / 响应模型。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator

Period = Literal["day", "week", "month"]
OnExceed = Literal["pause_paid_jobs", "pause_kinds", "free_only"]


def utc(value: datetime | None) -> datetime | None:
    """接口允许传不带时区的时间，统一按 UTC 解释（库里存的就是 UTC）。"""
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


class UsageBucket(BaseModel):
    key: str
    calls: int = 0
    qty: float = 0.0
    cost: float = 0.0


class UsageOut(BaseModel):
    currency: str = "CNY"
    total: float = 0.0
    group_by: str = "action"
    items: list[UsageBucket] = Field(default_factory=list)
    by_kind: list[UsageBucket] = Field(default_factory=list)
    start: str | None = None
    end: str | None = None


class BudgetIn(BaseModel):
    name: str = Field(default="", max_length=64)
    scope: Literal["global", "book"] = "global"
    book_id: int | None = None
    period: Period = "month"
    amount: float = Field(default=0.0, ge=0)
    on_exceed: OnExceed = "free_only"
    paused_kinds: list[str] = Field(default_factory=list)
    enabled: bool = True

    @model_validator(mode="after")
    def _check(self) -> BudgetIn:
        if self.scope == "book" and self.book_id is None:
            raise ValueError("单本预算必须指定 book_id")
        if self.scope == "global":
            self.book_id = None
        if self.on_exceed == "pause_kinds" and not self.paused_kinds:
            raise ValueError("选「自定义暂停」时至少要勾选一类任务")
        return self


class BudgetUpdate(BaseModel):
    """全部可选：没传的字段保持原值。"""

    name: str | None = Field(default=None, max_length=64)
    scope: Literal["global", "book"] | None = None
    book_id: int | None = None
    period: Period | None = None
    amount: float | None = Field(default=None, ge=0)
    on_exceed: OnExceed | None = None
    paused_kinds: list[str] | None = None
    enabled: bool | None = None


class BudgetOut(BaseModel):
    id: int
    name: str = ""
    scope: str = "global"
    book_id: int | None = None
    period: str = "month"
    amount: float = 0.0
    spent: float = 0.0
    remaining: float = 0.0
    exceeded: bool = False
    on_exceed: str = "free_only"
    paused_kinds: list[str] = Field(default_factory=list)
    enabled: bool = True
    period_start: str = ""
    period_end: str = ""


class BudgetGuardOut(BaseModel):
    blocked: bool = False
    queue_paid_blocked: bool = False
    sync_paid_blocked: bool = False
    blocked_job_kinds: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)


class BudgetStatusOut(BaseModel):
    policies: list[BudgetOut] = Field(default_factory=list)
    guard: BudgetGuardOut = Field(default_factory=BudgetGuardOut)
    paused_jobs: dict[str, int] = Field(default_factory=dict)
    paused_total: int = 0


class ApplyResultOut(BaseModel):
    paused: int = 0
    resumed: int = 0
