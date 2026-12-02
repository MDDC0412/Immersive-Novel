"""设置接口：朗读预生成默认值、音频保留策略、清理预览。

设置是「用户偏好」，不是业务数据；真正的行为在 `services/settings.py` 与
`services/tts/retention.py`。这里只做类型转换与转发。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session
from app.schemas.settings import CleanupOut, SettingsOut, SettingsUpdate
from app.services import settings as setting_service
from app.services.tts import retention

router = APIRouter(prefix="/api", tags=["settings"])


def _to_out(values: dict[str, str]) -> SettingsOut:
    return SettingsOut(
        audio_keep_days=int(values.get("audio_keep_days") or 0),
        audio_keep_current_chapter=values.get("audio_keep_current_chapter") == "1",
        audio_disk_cap_mb=int(values.get("audio_disk_cap_mb") or 0),
        prefetch_scope=values.get("prefetch_scope") or "current",  # type: ignore[arg-type]
        prefetch_next_n=int(values.get("prefetch_next_n") or 1),
        voice_risk_ack=values.get("voice_risk_ack") == "1",
        tts_playback_policy=values.get("tts_playback_policy") or "ask",  # type: ignore[arg-type]
        last_cleanup_at=values.get("last_cleanup_at") or "",
    )


@router.get("/settings", response_model=SettingsOut)
async def read_settings(session: AsyncSession = Depends(get_session)) -> SettingsOut:
    return _to_out(await setting_service.all_values(session))


@router.put("/settings", response_model=SettingsOut)
async def write_settings(
    payload: SettingsUpdate, session: AsyncSession = Depends(get_session)
) -> SettingsOut:
    fields = payload.model_dump(exclude_unset=True)
    values = {
        key: ("1" if value is True else "0" if value is False else str(value))
        for key, value in fields.items()
        if value is not None
    }
    return _to_out(await setting_service.update_many(session, values))


@router.post("/settings/cleanup", response_model=CleanupOut)
async def cleanup_audio(
    dry_run: bool = Query(default=True, description="true 只预览，不真删"),
    session: AsyncSession = Depends(get_session),
) -> CleanupOut:
    """按保留天数与磁盘上限清理音频。默认 dry-run，管理页确认后再真删。"""
    result = await retention.cleanup(session, dry_run=dry_run)
    return CleanupOut(**result)  # type: ignore[arg-type]
