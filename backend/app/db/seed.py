"""首启种子：把 `.env` 里的 `seed_*` 写进 providers 表。

只在「该类能力一条记录都没有」时写。之后以界面配置为准——
改了 `.env` 不会覆盖用户在界面上做的修改（否则重启一次配置就被打回去，很难查）。
"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.crypto import encrypt
from app.db.models import Provider

logger = logging.getLogger("novel.seed")


def _seeds() -> list[tuple[str, str, str, str]]:
    """(kind, base_url, api_key, model)。空值由调用方跳过。"""
    return [
        ("llm", settings.seed_llm_base_url, settings.seed_llm_api_key, settings.seed_llm_model),
        (
            "embed",
            settings.seed_embed_base_url,
            settings.seed_embed_api_key,
            settings.seed_embed_model,
        ),
        (
            "rerank",
            settings.seed_rerank_base_url,
            settings.seed_rerank_api_key,
            settings.seed_rerank_model,
        ),
        ("tts", settings.seed_tts_base_url, settings.seed_tts_api_key, settings.seed_tts_model),
        (
            "image",
            settings.seed_image_base_url,
            settings.seed_image_api_key,
            settings.seed_image_model,
        ),
    ]


async def seed_providers(session: AsyncSession) -> None:
    for kind, base_url, api_key, model in _seeds():
        if not base_url.strip() or not model.strip():
            continue
        existing = await session.scalar(select(Provider.id).where(Provider.kind == kind).limit(1))
        if existing is not None:
            continue
        session.add(
            Provider(
                kind=kind,
                name=f"{kind}（来自 .env）",
                # 种子一律按 OpenAI 兼容协议落库；Rerank 若用 DashScope 原生地址，
                # 需要在界面上把协议切成 dashscope（体检会提示 404）
                protocol="openai",
                base_url=base_url.strip(),
                api_key_enc=encrypt(api_key),
                model=model.strip(),
                is_default=True,
            )
        )
        await session.commit()
        logger.info("已从 .env 种入供应商：%s / %s", kind, model)
