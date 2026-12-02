"""成本预估模型与接口。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class CostRequest(BaseModel):
    book_id: int | None = None
    questions: int = Field(default=10, ge=0, le=100_000)
    with_summary: bool = True
    # full = 摘要 + 人物/别名 + 场景；lite = 只写梗概，输出费约省 80%
    summary_mode: Literal["full", "lite"] = "full"
    with_rerank: bool = True
    # 插图：张数 = 章数 × 每章张数（需求 §3.10）；默认不算，避免给人「已经花了钱」的错觉
    with_images: bool = False
    images_per_chapter: int = Field(default=1, ge=0, le=4)
    with_upscale: bool = False
    # 摘要只跑前 10 章是省钱默认；「全书」要单独勾
    whole_book: bool = False
    # 两个范围分开：摘要 / 插图各自可以选全书；不传则沿用 whole_book
    summary_whole_book: bool | None = None
    images_whole_book: bool | None = None
    # 不建索引时可以把向量化这一项关掉
    with_embedding: bool = True
    # 朗读合成：按字符数 × 元 / 百万字符；默认只算前 10 章
    with_tts: bool = False
    tts_whole_book: bool = False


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
    # 分组展示：哪一类走哪个模型；这本书的规模与入库进度
    models: dict[str, str] = Field(default_factory=dict)
    book_chars: int = 0
    book_chapters: int = 0
    estimated_chunks: int = 0
    indexed_chunks: int = 0
    summary_chapters: int = 0
    image_chapters: int = 0
    tts_chars: int = 0
