"""对话接口的请求 / 响应模型。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_serializer

from app.schemas.retrieval import StepOut

ChatMode = Literal["companion", "analysis", "global"]
MemMode = Literal["recent", "tokens"]


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.isoformat()


class ChatIn(BaseModel):
    book_id: int | None = None
    title: str = ""
    mode: ChatMode = "companion"
    mem_mode: MemMode = "recent"
    mem_size: int = Field(default=6, ge=1, le=100)


class ChatPatch(BaseModel):
    title: str | None = None
    mode: ChatMode | None = None
    mem_mode: MemMode | None = None
    mem_size: int | None = Field(default=None, ge=1, le=100)


class ChatOut(BaseModel):
    id: int
    book_id: int | None = None
    book_title: str = ""
    title: str
    mode: str
    mem_mode: str
    mem_size: int
    created_at: datetime
    updated_at: datetime

    @field_serializer("created_at", "updated_at")
    def _ser(self, value: datetime) -> str | None:
        return _iso(value)


class CitationOut(BaseModel):
    n: int
    chunk_id: int
    book_id: int
    book_title: str = ""
    chapter_idx: int
    seg_start: int
    seg_end: int
    quote: str = ""


class MessageOut(BaseModel):
    id: int
    chat_id: int
    role: str
    content: str
    citations: list[CitationOut] = Field(default_factory=list)
    # 用 StepOut 而不是 dict：否则生成的前端类型是 {[key:string]: unknown}，等于没有类型
    steps: list[StepOut] = Field(default_factory=list)
    degraded: list[str] = Field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0
    model: str = ""
    created_at: datetime

    @field_serializer("created_at")
    def _ser(self, value: datetime) -> str | None:
        return _iso(value)


class AskIn(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
