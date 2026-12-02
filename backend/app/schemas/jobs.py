"""任务队列的请求 / 响应模型。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field, field_serializer


def _utc(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.isoformat()


class JobOut(BaseModel):
    id: int
    kind: str
    book_id: int | None = None
    ref_id: int | None = None
    priority: int = 2
    status: str
    # 预算超限被暂停：任务还在队列里，只是领取时被跳过
    paused: bool = False
    paused_reason: str = ""
    progress: int = 0
    stage: str = ""
    detail: str = ""
    payload: dict[str, Any] = Field(default_factory=dict)
    # 人看的：这本书叫什么、这个任务对应哪一章
    book_title: str = ""
    ref_label: str = ""
    attempts: int = 0
    max_attempts: int = 3
    error: str = ""
    retryable: bool = True
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None

    @field_serializer("created_at")
    def _ser_created(self, value: datetime) -> str:
        return _utc(value) or ""

    @field_serializer("started_at", "finished_at")
    def _ser_maybe(self, value: datetime | None) -> str | None:
        return _utc(value)


class JobProgress(BaseModel):
    """队列整体进度，给「入库进度可见」用。"""

    queued: int = 0
    running: int = 0
    done: int = 0
    failed: int = 0
    canceled: int = 0

    @property
    def total(self) -> int:
        return self.queued + self.running + self.done + self.failed + self.canceled


class JobListOut(BaseModel):
    items: list[JobOut] = Field(default_factory=list)
    progress: JobProgress = Field(default_factory=JobProgress)
    # 因预算被暂停的任务数（它们仍然算 queued，所以单独给一个数字）
    paused: int = 0


class JobCleanupIn(BaseModel):
    """批量删任务：只允许删已落终态的记录，运行中的任务不能被「清理」掉。"""

    ids: list[int] = Field(default_factory=list)
    statuses: list[str] = Field(default_factory=lambda: ["done"])
    book_id: int | None = None


class JobCleanupOut(BaseModel):
    deleted: int = 0
    kept: int = 0
