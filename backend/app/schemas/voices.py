"""音色档案的请求 / 响应模型。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

VoiceRole = Literal["narrator", "character", "extra"]


class EdgeVoiceOut(BaseModel):
    id: str
    label: str


class VoiceProviderOut(BaseModel):
    id: int
    name: str
    model: str
    protocol: str
    # 只有千问 / MiniMax 才显示克隆 / 设计入口（需求 §3.8）
    can_clone: bool = False
    can_design: bool = False
    cost_class: str = "unknown"
    # 预生成确认框要按真实单价估算金额
    pricing: dict[str, float] = Field(default_factory=dict)


class VoiceOut(BaseModel):
    id: int
    book_id: int
    name: str
    role: str = "character"
    entity_id: int | None = None
    entity_name: str = ""
    provider_id: int | None = None
    provider_name: str = ""
    provider_model: str = ""
    voice_id: str = ""
    # edge = 服务端 Edge；provider = 云端供应商；browser = 浏览器本机兜底
    engine: Literal["edge", "provider", "browser"] = "edge"
    browser_voice: str = ""
    target_model: str = ""
    speed: float = 1.0
    pitch: float = 0.0
    volume: float = 1.0
    clone_status: str = ""
    clone_voice_id: str = ""
    design_prompt: str = ""
    design_status: str = ""
    has_clone_sample: bool = False
    can_clone: bool = False
    can_design: bool = False
    preview_url: str | None = None
    is_default: bool = False
    sort: int = 0
    is_custom: bool = False


class VoiceListOut(BaseModel):
    book_id: int
    items: list[VoiceOut] = Field(default_factory=list)
    # 「非 Edge 音色」的数量：> 3 时前端弹一次风险提示
    custom_count: int = 0
    edge_voices: list[EdgeVoiceOut] = Field(default_factory=list)
    providers: list[VoiceProviderOut] = Field(default_factory=list)


class VoiceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    role: VoiceRole = "character"
    entity_id: int | None = None
    provider_id: int | None = None
    voice_id: str = Field(default="", max_length=128)
    # 克隆音色的目标模型（千问要求与合成模型一致）
    target_model: str = Field(default="", max_length=128)
    speed: float = Field(default=1.0, ge=0.5, le=2.0)
    pitch: float = Field(default=0.0, ge=-12, le=12)
    volume: float = Field(default=1.0, ge=0.1, le=2.0)


class VoiceUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    role: VoiceRole | None = None
    entity_id: int | None = None
    provider_id: int | None = None
    voice_id: str | None = Field(default=None, max_length=128)
    target_model: str | None = Field(default=None, max_length=128)
    speed: float | None = Field(default=None, ge=0.5, le=2.0)
    pitch: float | None = Field(default=None, ge=-12, le=12)
    volume: float | None = Field(default=None, ge=0.1, le=2.0)
    is_default: bool | None = None
    sort: int | None = None


class PreviewIn(BaseModel):
    text: str = Field(default="", max_length=200)


class PreviewOut(BaseModel):
    voice_id: int
    audio_url: str
    cost: float = 0.0
    chars: int = 0
    duration_ms: int = 0
    # 试听算一次计费（需求 §3.10），返回金额让用户看得见
    billed: bool = False


class VoiceDesignIn(BaseModel):
    """提示词设计音色：千问 500 字描述 / 15–200 字试听；MiniMax 500 字试听。"""

    prompt: str = Field(min_length=1, max_length=500)
    preview_text: str = Field(min_length=1, max_length=500)


class UtteranceUpdate(BaseModel):
    speaker_id: int | None = None
    voice_profile_id: int | None = None
