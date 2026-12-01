"""朗读接口的请求 / 响应模型。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class UtteranceOut(BaseModel):
    id: int
    idx: int
    seg_idx: int = Field(description="所属段落在章内的序号，前端据此定位到段落")
    text: str
    kind: str
    char_start: int = Field(description="在所属段落文本内的起点，供句级高亮切片")
    char_end: int
    duration_ms: int | None
    ready: bool
    audio_url: str | None


class ChapterSpeech(BaseModel):
    chapter_id: int
    mode: str = Field(description="edge=服务端音频；browser=前端 speechSynthesis 兜底")
    voice: str
    utterances: list[UtteranceOut]
