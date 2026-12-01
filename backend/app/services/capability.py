"""能力总览：五类供应商 + 解析器的可用/降级状态。

全项目只有这一处判断「什么能用、什么降级」，UI 直接渲染它（AGENTS.md §2.3）。
真相源是 providers 表里各类能力的默认项，不再读 `.env`——`.env` 只在首启时种一次。
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import Provider
from app.schemas.system import AuthInfo, CapabilityOut, ParsingInfo, ProviderState
from app.services import providers as provider_service
from app.services.ingest.dispatch import SUPPORTED_EXTS, find_antiword, find_soffice

# 面向用户展示的格式：去掉扩展名点、去掉 markdown 这类别名、.doc 单列
_DISPLAY_FORMATS = {"txt", "md", "docx", "epub"}

KINDS: tuple[str, ...] = ("llm", "embed", "rerank", "tts", "image")

# 没配置时「会缺什么」——直接决定 UI 上那句降级提示，不许写得含糊
_MISSING_HINT: dict[str, str] = {
    "llm": "未配置 LLM：章节摘要层与对话问答会降级为原文检索结果列表",
    "embed": "未配置 Embedding：语义检索关闭，只用 BM25 关键词检索",
    "rerank": "未配置 Rerank：走 RRF 排序，召回结果不做精排",
    "tts": "未配置 TTS：朗读走 Edge-TTS，失败再退浏览器机器声",
    "image": "未配置图像模型：插图不可用，只出场景卡",
}


def _display_formats() -> list[str]:
    return sorted({ext.lstrip(".") for ext in SUPPORTED_EXTS} & _DISPLAY_FORMATS)


def _last_check(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _state_of(kind: str, provider: Provider | None) -> ProviderState:
    if provider is None:
        return ProviderState(state="missing", detail=_MISSING_HINT.get(kind, ""))

    label = provider.model or provider.name or f"provider#{provider.id}"
    check = _last_check(provider.last_check_json)
    if check is not None and not check.get("ok", True):
        reason = str(check.get("detail") or "原因未知")
        return ProviderState(state="degraded", detail=f"{label}：最近一次体检未通过（{reason}）")
    return ProviderState(state="ready", detail=label)


async def snapshot(session: AsyncSession) -> CapabilityOut:
    states: dict[str, ProviderState] = {}
    for kind in KINDS:
        provider = await provider_service.default_provider(session, kind)
        states[kind] = _state_of(kind, provider)

    soffice = find_soffice()
    antiword = find_antiword()
    doc_ready = bool(soffice or antiword)

    return CapabilityOut(
        providers=states,
        parsing=ParsingInfo(
            formats=_display_formats(),
            doc_converter=soffice or antiword,
            doc_state="ready" if doc_ready else "missing",
            doc_hint=(
                ""
                if doc_ready
                else "未检测到 LibreOffice / antiword：.doc 会被拒绝，请另存为 .docx"
            ),
        ),
        auth=AuthInfo(enabled=bool(settings.app_access_password_hash)),
    )
