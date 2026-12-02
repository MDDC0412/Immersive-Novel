"""朗读接口的请求 / 响应模型。"""

from __future__ import annotations

from typing import Literal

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
    # 这句由谁说、用哪个音色
    speaker_id: int | None = None
    speaker_name: str = ""
    voice_profile_id: int | None = None
    voice_name: str = ""
    # edge=服务端音频；browser=浏览器本机音色（这句不走 /audio）
    engine: str = "edge"
    browser_voice: str = ""


class ChapterSpeech(BaseModel):
    chapter_id: int
    mode: str = Field(description="edge=服务端音频；browser=前端 speechSynthesis 兜底")
    voice: str
    utterances: list[UtteranceOut]
    # 「本章还有多少句子没预生成」：播放前的确认弹窗用它算字数与预计花费
    pending_count: int = 0
    pending_chars: int = 0


class SpeechPrefetchIn(BaseModel):
    """预生成范围。超过 5 章时**必须**带 `risk_ack`（后端也校验，不只靠前端弹窗）。"""

    scope: Literal["current", "next_n", "range", "all"] = "current"
    next_n: int = Field(default=1, ge=1, le=50)
    chapter_from: int = Field(default=0, ge=0)
    chapter_to: int | None = Field(default=None, ge=0)
    risk_ack: str = Field(default="", max_length=32)
    # 同时发给 TTS 的句子数；每句仍是独立音频，句级高亮/拖动不受影响。
    # 默认 3：阿里网关在 4 路并发时容易 429，调低即可。
    concurrency: int = Field(default=3, ge=1, le=6)


class SpeechPrefetchOut(BaseModel):
    enqueued: int = 0
    # 已经用当前音色合成好、这次没再排队的章数
    skipped: int = 0
    chapters: int = 0
    chars: int = 0
    chapter_idxs: list[int] = Field(default_factory=list)


class ChapterSpeechStats(BaseModel):
    """某章朗读就绪情况：目录据此把已预生成的章节加粗。"""

    chapter_id: int
    ready: int = 0
    total: int = 0
