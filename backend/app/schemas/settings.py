"""设置的请求 / 响应模型（只暴露设置页用到的偏好项）。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

PrefetchScope = Literal["current", "next_n", "range", "all"]
# 朗读策略：ask=每次询问，browser=浏览器本机，edge=服务端 Edge（免费），cloud=云端按需（计费）
PlaybackPolicy = Literal["ask", "browser", "edge", "cloud"]


class SettingsOut(BaseModel):
    audio_keep_days: int = 30
    audio_keep_current_chapter: bool = True
    audio_disk_cap_mb: int = 2048
    prefetch_scope: PrefetchScope = "current"
    prefetch_next_n: int = 1
    voice_risk_ack: bool = False
    tts_playback_policy: PlaybackPolicy = "ask"
    last_cleanup_at: str = ""


class SettingsUpdate(BaseModel):
    audio_keep_days: int | None = Field(default=None, ge=0, le=3650)
    audio_keep_current_chapter: bool | None = None
    audio_disk_cap_mb: int | None = Field(default=None, ge=0, le=1_000_000)
    prefetch_scope: PrefetchScope | None = None
    prefetch_next_n: int | None = Field(default=None, ge=1, le=50)
    voice_risk_ack: bool | None = None
    tts_playback_policy: PlaybackPolicy | None = None


class CleanupOut(BaseModel):
    dry_run: bool = False
    deleted_files: int = 0
    freed_bytes: int = 0
    kept_files: int = 0
    kept_bytes: int = 0
    skipped_current: int = 0
    missing_files: int = 0
