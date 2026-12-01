"""系统能力总览的响应模型（供 OpenAPI 生成前端类型）。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

# ready = 配好且体检通过；degraded = 配了但最近一次体检没过；missing = 压根没配
State = Literal["ready", "degraded", "missing"]


class ProviderState(BaseModel):
    state: State
    detail: str = ""


class ParsingInfo(BaseModel):
    formats: list[str]
    doc_converter: str | None
    doc_state: State
    doc_hint: str


class AuthInfo(BaseModel):
    enabled: bool


class CapabilityOut(BaseModel):
    providers: dict[str, ProviderState]
    parsing: ParsingInfo
    auth: AuthInfo
