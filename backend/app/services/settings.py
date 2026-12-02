"""应用设置的读写（`app_settings` 键值表）。

只放「用户偏好」，不放业务数据：保留天数、默认预生成范围、音色提醒是否已确认。
没有这一层的话，每个模块都会自己写一套默认值，最后互相打架。
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AppSetting

# 默认值集中在这里：前端展示与后端行为用的是同一份
DEFAULTS: dict[str, str] = {
    # 音频保留天数；当前阅读章永远豁免
    "audio_keep_days": "30",
    "audio_keep_current_chapter": "1",
    # 音频目录磁盘上限（MB）；超了按最旧优先删
    "audio_disk_cap_mb": "2048",
    # 预生成默认范围：current | next_n | range | all
    "prefetch_scope": "current",
    "prefetch_next_n": "1",
    # 「>3 个自定义音色」风险提示是否已确认
    "voice_risk_ack": "0",
    # 朗读策略：读到「本章还有句子没预生成音频」时怎么办
    # ask / browser / edge / cloud（按书可覆盖，存在 books.tts_policy）
    "tts_playback_policy": "ask",
    # 上次音频清理时间（UTC ISO）
    "last_cleanup_at": "",
}


async def get(session: AsyncSession, key: str) -> str:
    row = await session.get(AppSetting, key)
    if row is None or row.value is None:
        return DEFAULTS.get(key, "")
    return row.value


async def get_int(session: AsyncSession, key: str) -> int:
    try:
        return int(await get(session, key))
    except (TypeError, ValueError):
        return int(DEFAULTS.get(key, "0") or 0)


async def get_bool(session: AsyncSession, key: str) -> bool:
    return (await get(session, key)).strip() in ("1", "true", "True", "yes")


async def set(session: AsyncSession, key: str, value: str) -> None:
    row = await session.get(AppSetting, key)
    if row is None:
        session.add(AppSetting(key=key, value=value))
    else:
        row.value = value
    await session.commit()


async def all_values(session: AsyncSession) -> dict[str, str]:
    rows = {row.key: row.value for row in await session.scalars(select(AppSetting))}
    return {key: rows.get(key, default) for key, default in DEFAULTS.items()}


async def update_many(session: AsyncSession, values: dict[str, str]) -> dict[str, str]:
    """批量写。只接受 DEFAULTS 里已有的键，避免往表里塞无意义的东西。"""
    for key, value in values.items():
        if key not in DEFAULTS:
            continue
        row = await session.get(AppSetting, key)
        if row is None:
            session.add(AppSetting(key=key, value=str(value)))
        else:
            row.value = str(value)
    await session.commit()
    return await all_values(session)
