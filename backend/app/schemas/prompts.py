"""提示词管理的请求 / 响应模型。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class PromptOut(BaseModel):
    key: str
    name: str
    category: str
    content: str
    default_content: str
    is_builtin: bool = True
    version: int = 1
    updated_at: str = ""


class PromptUpdate(BaseModel):
    content: str = Field(min_length=1, max_length=20_000)


class PromptTestIn(BaseModel):
    book_id: int
    chapter_idx: int = Field(default=0, ge=0)


class PromptTestOut(BaseModel):
    summary: str = ""
    entities: int = 0
    scenes: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    truncated: bool = False
    prompt_version: int = 0
