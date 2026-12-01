"""检索接口的请求 / 响应模型。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

# companion = 陪读模式（只看读到的地方）；analysis = 分析模式（全书）
SearchMode = Literal["companion", "analysis"]


class StepOut(BaseModel):
    """一条过程轨迹。前端右侧面板按它逐条点亮。"""

    name: str
    label: str
    status: Literal["running", "done", "skipped", "failed"] = "done"
    detail: str = ""
    elapsed_ms: int = 0


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    # 空 = 全局模式（跨书路由）；给了就限定在这本书里
    book_id: int | None = None
    mode: SearchMode = "companion"
    # 显式覆盖章号上限（调试用；正常情况下由 mode + 阅读进度推导）
    chapter_idx_max: int | None = Field(default=None, ge=0)
    k: int = Field(default=8, ge=1, le=50)


class SearchHitOut(BaseModel):
    chunk_id: int
    book_id: int
    book_title: str
    chapter_idx: int
    seg_start: int
    seg_end: int
    text: str
    score: float
    rrf: float
    sources: list[str] = Field(default_factory=list)


class SearchResultOut(BaseModel):
    query: str
    mode: SearchMode
    hits: list[SearchHitOut] = Field(default_factory=list)
    steps: list[StepOut] = Field(default_factory=list)
    routed_books: list[int] = Field(default_factory=list)
    # 剧透边界：实际生效的章号上限（None = 不限）
    chapter_idx_max: int | None = None
    reranked: bool = False
    expanded: bool = False
    chapter_layer: bool = False
    degraded: list[str] = Field(default_factory=list)
