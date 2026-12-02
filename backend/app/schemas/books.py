"""书架与章节的请求 / 响应模型。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_serializer

# 每本书的朗读策略；inherit = 跟随全局设置
TtsPolicy = Literal["inherit", "ask", "browser", "edge", "cloud"]


class BookOut(BaseModel):
    id: int
    title: str
    author: str
    source_format: str
    total_chars: int
    chapter_count: int
    status: str
    warnings: list[str] = Field(default_factory=list)
    # 封面地址带版本号（文件名里的随机串），换封面后 URL 自动变，不用清浏览器缓存
    cover_url: str | None = None
    # 本书的朗读策略；None = 跟随全局设置
    tts_policy: str | None = None
    created_at: datetime

    @field_serializer("created_at")
    def _serialize_utc(self, value: datetime) -> str:
        """SQLite 不保存时区，序列化时补上 UTC 标识（AGENTS.md §2.6）。"""
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.isoformat()


class CoverGenerateIn(BaseModel):
    """生成封面：描述可选，不填就用书名/作者兜底。"""

    description: str = Field(default="", max_length=600)


class TtsPolicyIn(BaseModel):
    """设置本书的朗读策略；inherit = 清除覆盖、跟随全局。"""

    policy: TtsPolicy


class ChapterSummary(BaseModel):
    id: int
    idx: int
    title: str
    char_count: int
    split_source: str


class SegmentOut(BaseModel):
    idx: int
    text: str
    kind: str
    char_offset: int


class ChapterDetail(BaseModel):
    id: int
    idx: int
    title: str
    char_count: int
    split_source: str
    segments: list[SegmentOut]


class ChapterRename(BaseModel):
    title: str = Field(min_length=1, max_length=200)


class RangeIn(BaseModel):
    """一个章节区间；用户拖动/合并后由前端提交。"""

    title: str = Field(min_length=1, max_length=200)
    start: int = Field(ge=0)
    end: int = Field(ge=0)


class RebuildIn(BaseModel):
    ranges: list[RangeIn] = Field(min_length=1)


class RebuildOut(BaseModel):
    chapter_count: int


class BookDeleteOut(BaseModel):
    """删书改为后台任务：立刻返回任务 id，书架按它显示进度条。"""

    book_id: int
    job_id: int
