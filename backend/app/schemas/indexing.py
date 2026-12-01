"""索引接口的请求 / 响应模型。"""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.schemas.jobs import JobProgress


class IndexRequest(BaseModel):
    """入队参数。默认整本；给了 `chapter_to` 就只跑那一段（并给最高优先级）。"""

    chapter_from: int = Field(default=0, ge=0)
    chapter_to: int | None = Field(default=None, ge=0)
    # None = 有 LLM 就做摘要；False = 只做分块与向量化（省钱）
    with_summary: bool | None = None


class IndexEnqueued(BaseModel):
    """入队结果：新排了多少任务、按类型各多少（已存在的幂等任务不重复计）。"""

    enqueued: int = 0
    by_kind: dict[str, int] = Field(default_factory=dict)


class IndexStatusOut(BaseModel):
    book_id: int
    title: str
    chapter_count: int = 0
    chunk_count: int = 0
    vector_count: int = 0
    summary_count: int = 0
    entity_count: int = 0
    chunk_strategy: str = "recursive"
    has_book_summary: bool = False
    jobs: JobProgress = Field(default_factory=JobProgress)
