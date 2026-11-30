"""能力总览：五类供应商 + 解析器的可用/降级状态。

全项目只有这一处判断「什么能用、什么降级」，UI 直接渲染它（AGENTS.md §2.3）。
"""

from __future__ import annotations

from typing import Any, Literal

from app.config import settings
from app.services.ingest.dispatch import SUPPORTED_EXTS, find_antiword, find_soffice

State = Literal["ready", "missing"]


def _provider(base_url: str, model: str) -> dict[str, Any]:
    ready = bool(base_url and model)
    return {"state": "ready" if ready else "missing"}


def snapshot() -> dict[str, Any]:
    soffice = find_soffice()
    antiword = find_antiword()
    doc_state: State = "ready" if (soffice or antiword) else "missing"

    return {
        "providers": {
            "llm": _provider(settings.seed_llm_base_url, settings.seed_llm_model),
            "embed": _provider(settings.seed_embed_base_url, settings.seed_embed_model),
            "rerank": _provider(settings.seed_rerank_base_url, settings.seed_rerank_model),
            "tts": _provider(settings.seed_tts_base_url, settings.seed_tts_model),
            "image": _provider(settings.seed_image_base_url, settings.seed_image_model),
        },
        "parsing": {
            "formats": sorted(ext.lstrip(".") for ext in SUPPORTED_EXTS),
            "doc_converter": soffice or antiword,
            "doc_state": doc_state,
            "doc_hint": (
                ""
                if doc_state == "ready"
                else "未检测到 LibreOffice / antiword：.doc 会被拒绝，请另存为 .docx"
            ),
        },
        "auth": {"enabled": bool(settings.app_access_password_hash)},
    }
