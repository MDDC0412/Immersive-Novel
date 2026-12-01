"""阅读 / 收听进度的请求与响应模型。"""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import BaseModel, Field, field_serializer


class ProgressIn(BaseModel):
    chapter_idx: int = Field(ge=0)
    utterance_idx: int = Field(default=0, ge=0)
    seg_id: int | None = None
    mode: str = "text"
    audio_ms: int = Field(default=0, ge=0)


class ProgressOut(BaseModel):
    """进度。`exists=false` 表示还没读过（此时 chapter_idx 为 0）。"""

    exists: bool = False
    chapter_idx: int = 0
    utterance_idx: int = 0
    seg_id: int | None = None
    mode: str = "text"
    audio_ms: int = 0
    updated_at: datetime | None = None

    @field_serializer("updated_at")
    def _ser_updated(self, value: datetime | None) -> str | None:
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.isoformat()
