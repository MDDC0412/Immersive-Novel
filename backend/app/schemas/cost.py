"""成本预估模型与接口。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class CostRequest(BaseModel):
    book_id: int | None = None
    questions: int = Field(default=10, ge=0, le=100_000)
    with_summary: bool = True
    with_rerank: bool = True
    # 插图：张数 = 章数 × 每章张数（需求 §3.10）；默认不算，避免给人「已经花了钱」的错觉
    with_images: bool = False
    images_per_chapter: int = Field(default=1, ge=0, le=4)
    with_upscale: bool = False
    # 摘要按「整本」还是「前 10 章」估
    whole_book: bool = False


class CostItemOut(BaseModel):
    name: str
    quantity: float
    unit: str
    tokens_in: int = 0
    tokens_out: int = 0
    calls: int = 0
    cost: float = 0.0
    note: str = ""


class CostEstimateOut(BaseModel):
    currency: str = "CNY"
    items: list[CostItemOut] = Field(default_factory=list)
    total: float = 0.0
    # 没填单价 / 没配供应商的部分：必须列出来，不能假装免费
    unknown: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
