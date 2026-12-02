"""供应商接口的请求 / 响应模型（前端类型由此生成）。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_serializer

Kind = Literal["llm", "embed", "rerank", "tts", "image"]
CostClass = Literal["free", "paid", "unknown"]

# 各类能力允许的协议；和 providers/ 下的适配器一一对应
PROTOCOLS: dict[str, tuple[str, ...]] = {
    "llm": ("openai",),
    "embed": ("openai",),
    "rerank": ("openai", "siliconflow", "cohere", "dashscope"),
    "tts": ("openai", "dashscope", "minimax", "custom"),
    "image": ("openai",),
}


def _utc(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.isoformat()


class ProviderIn(BaseModel):
    kind: Kind
    name: str = Field(default="", max_length=64)
    protocol: str = "openai"
    base_url: str = Field(min_length=1, max_length=300)
    # 首次创建可以不填密钥（本地推理服务常常不校验）；接口永远不回显它
    api_key: str | None = None
    model: str = Field(default="", max_length=128)
    # 模型能力上限。网关不返回时留空 = 未知，由用户填；填了就用它分块与限长
    context_window: int | None = Field(default=None, ge=1)
    max_output_tokens: int | None = Field(default=None, ge=1)
    pricing: dict[str, float] = Field(default_factory=dict)
    capabilities: dict[str, bool] = Field(default_factory=dict)
    # 预算里「免费/付费」的判定依据。unknown 按付费处理（宁可少花）
    cost_class: CostClass = "unknown"
    # 自定义 HTTP TTS 的适配器配置（只有 protocol=custom 用）
    adapter: dict[str, Any] | None = None
    is_default: bool | None = None


class ProviderUpdate(BaseModel):
    """全部可选。没传的字段保持原值——尤其是 api_key：

    传 `null` 或不传 = 不动；传空串 = 清空。前端「不改密钥」时不要提交这个字段。
    """

    name: str | None = Field(default=None, max_length=64)
    protocol: str | None = None
    base_url: str | None = Field(default=None, min_length=1, max_length=300)
    api_key: str | None = None
    model: str | None = Field(default=None, max_length=128)
    context_window: int | None = Field(default=None, ge=1)
    max_output_tokens: int | None = Field(default=None, ge=1)
    pricing: dict[str, float] | None = None
    capabilities: dict[str, bool] | None = None
    cost_class: CostClass | None = None
    adapter: dict[str, Any] | None = None
    is_default: bool | None = None


class ProviderCheck(BaseModel):
    """体检结果。存进 providers.last_check_json，也直接回给前端。"""

    ok: bool
    checked_at: datetime
    latency_ms: int | None = None
    models: list[str] = Field(default_factory=list)
    detail: str = ""
    error_code: str | None = None

    @field_serializer("checked_at")
    def _ser_checked_at(self, value: datetime) -> str:
        return _utc(value)


class ProviderOut(BaseModel):
    id: int
    kind: str
    name: str
    protocol: str
    base_url: str
    model: str
    api_key_masked: str
    has_api_key: bool
    is_default: bool
    context_window: int | None = None
    max_output_tokens: int | None = None
    pricing: dict[str, Any] = Field(default_factory=dict)
    capabilities: dict[str, Any] = Field(default_factory=dict)
    cost_class: str = "unknown"
    adapter: dict[str, Any] = Field(default_factory=dict)
    last_check: ProviderCheck | None = None
    created_at: datetime

    @field_serializer("created_at")
    def _ser_created_at(self, value: datetime) -> str:
        return _utc(value)


class ModelInfoOut(BaseModel):
    """`GET /api/providers/{id}/models` 的一行：给前端做下拉选择用。

    `context_window` / `max_output_tokens` 为 null 表示网关没给，需要用户自己填。
    """

    id: str
    context_window: int | None = None
    max_output_tokens: int | None = None


class ModelListOut(BaseModel):
    models: list[ModelInfoOut] = Field(default_factory=list)
    # 网关是否自报了能力上限；false 时前端要提示「请手动填写最大上下文/最大输出」
    limits_detected: bool = False
