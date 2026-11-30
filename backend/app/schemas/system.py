"""系统能力总览的响应模型（供 OpenAPI 生成前端类型）。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

State = Literal["ready", "missing"]


class ProviderState(BaseModel):
    state: State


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
