"""统一错误模型。

约定（AGENTS.md §4.4）：
- 业务代码只抛 AppError，不抛裸 Exception 给接口层。
- 前端按 `code` 分支，绝不解析 `message` 文本。
- 新增错误码必须加进本文件的常量表，并同步前端可枚举清单。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class ErrorCode:
    """错误码常量表。命名：域名_具体原因。"""

    # 通用
    BAD_REQUEST = "bad_request"
    NOT_FOUND = "not_found"
    CONFLICT = "conflict"
    INTERNAL = "internal_error"

    # 鉴权
    UNAUTHORIZED = "unauthorized"

    # 供应商
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    PROVIDER_AUTH_FAILED = "provider_auth_failed"
    PROVIDER_BAD_RESPONSE = "provider_bad_response"
    PROVIDER_NOT_FOUND = "provider_not_found"
    PROVIDER_INVALID = "provider_invalid"

    # 文档
    UNSUPPORTED_FORMAT = "unsupported_format"
    PARSE_FAILED = "parse_failed"
    DUPLICATE_BOOK = "duplicate_book"

    # 能力
    CAPABILITY_MISSING = "capability_missing"

    # 预算与声音（M5）
    BUDGET_EXCEEDED = "budget_exceeded"
    VOICE_CLONE_UNSUPPORTED = "voice_clone_unsupported"
    VOICE_DESIGN_UNSUPPORTED = "voice_design_unsupported"
    PREFETCH_RISK_UNCONFIRMED = "prefetch_risk_unconfirmed"


@dataclass(slots=True)
class AppError(Exception):
    code: str
    message: str
    detail: Any = None
    retryable: bool = False
    status_code: int = 400
    extra: dict[str, Any] = field(default_factory=dict)

    def __str__(self) -> str:  # pragma: no cover - 仅用于日志
        return f"[{self.code}] {self.message}"

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "error": {"code": self.code, "message": self.message, "detail": self.detail}
        }
        if self.extra:
            payload["error"]["extra"] = self.extra
        return payload
