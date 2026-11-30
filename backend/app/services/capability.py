"""能力总览：五类供应商 + 解析器的可用/降级状态。

全项目只有这一处判断「什么能用、什么降级」，UI 直接渲染它（AGENTS.md §2.3）。
"""

from __future__ import annotations

from app.config import settings
from app.schemas.system import (
    AuthInfo,
    CapabilityOut,
    ParsingInfo,
    ProviderState,
)
from app.services.ingest.dispatch import SUPPORTED_EXTS, find_antiword, find_soffice

# 面向用户展示的格式：去掉扩展名点、去掉 markdown 这类别名、.doc 单列
_DISPLAY_FORMATS = {"txt", "md", "docx", "epub"}


def _display_formats() -> list[str]:
    return sorted({ext.lstrip(".") for ext in SUPPORTED_EXTS} & _DISPLAY_FORMATS)


def _provider(base_url: str, model: str) -> ProviderState:
    return ProviderState(state="ready" if (base_url and model) else "missing")


def snapshot() -> CapabilityOut:
    soffice = find_soffice()
    antiword = find_antiword()
    doc_ready = bool(soffice or antiword)

    return CapabilityOut(
        providers={
            "llm": _provider(settings.seed_llm_base_url, settings.seed_llm_model),
            "embed": _provider(settings.seed_embed_base_url, settings.seed_embed_model),
            "rerank": _provider(settings.seed_rerank_base_url, settings.seed_rerank_model),
            "tts": _provider(settings.seed_tts_base_url, settings.seed_tts_model),
            "image": _provider(settings.seed_image_base_url, settings.seed_image_model),
        },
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
