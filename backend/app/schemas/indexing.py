"""索引接口的请求 / 响应模型。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.jobs import JobProgress

# 思考档位：和 providers/llm.py 的 ReasoningLevel 一一对应。
# 结构化抽取默认 disabled（实测耗时砍半）；思考型模型压不到 0，界面上要如实提示。
ReasoningLevel = Literal["disabled", "default", "low", "high", "max"]


class IndexRequest(BaseModel):
    """入队参数。默认整本；给了 `chapter_to` 就只跑那一段（并给最高优先级）。"""

    chapter_from: int = Field(default=0, ge=0)
    chapter_to: int | None = Field(default=None, ge=0)
    # None = 有 LLM 就做摘要；False = 只做分块与向量化（省钱）
    with_summary: bool | None = None
    # 摘要时的思考强度。默认 disabled（最省），用户可以调到 default/high 让它多想
    reasoning: ReasoningLevel = "disabled"
    # 默认 False = 只补缺失：已有分块 / 向量 / 摘要的章直接跳过，重复点击不重复烧钱。
    # True = 全部重做（重新分块会级联删向量，于是重新向量化、重新摘要，费用重新产生）。
    force: bool = False


class IndexEnqueued(BaseModel):
    """入队结果：新排了多少任务、按类型各多少、多少章因为已完成而跳过。"""

    enqueued: int = 0
    by_kind: dict[str, int] = Field(default_factory=dict)
    skipped: int = 0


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
