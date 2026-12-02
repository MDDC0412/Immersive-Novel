"""音色档案接口：CRUD、克隆、试听。

试听**算一次计费**（需求 §3.10）：接口回 `cost`，前端要显示「本次约 ¥x」。
克隆只对千问 / MiniMax 开放；其余供应商的 `can_clone=False`，界面不显示入口。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import paths
from app.core.errors import AppError, ErrorCode
from app.db.models import Entity, Provider, VoiceProfile
from app.db.session import get_session
from app.providers import tts as tts_provider
from app.schemas.voices import (
    EdgeVoiceOut,
    PreviewIn,
    PreviewOut,
    VoiceCreate,
    VoiceDesignIn,
    VoiceListOut,
    VoiceOut,
    VoiceProviderOut,
    VoiceUpdate,
)
from app.services import providers as provider_service
from app.services import usage as usage_service
from app.services.tts import voices as voice_service

router = APIRouter(prefix="/api", tags=["voices"])


async def _tts_providers(session: AsyncSession) -> dict[int, Provider]:
    rows = await session.scalars(
        select(Provider).where(Provider.kind == "tts").order_by(Provider.id)
    )
    return {row.id: row for row in rows}


def _can_clone(provider: Provider | None) -> bool:
    if provider is None:
        return False
    return tts_provider.supports_clone(provider_service.to_spec(provider))


def _can_design(provider: Provider | None) -> bool:
    if provider is None:
        return False
    return tts_provider.supports_design(provider_service.to_spec(provider))


def _provider_out(provider: Provider) -> VoiceProviderOut:
    pricing = usage_service.pricing_of(provider)
    return VoiceProviderOut(
        id=provider.id,
        name=provider.name or provider.model or f"provider#{provider.id}",
        model=provider.model,
        protocol=provider.protocol,
        can_clone=_can_clone(provider),
        can_design=_can_design(provider),
        cost_class=provider.cost_class or "unknown",
        pricing={
            str(key): float(value)
            for key, value in pricing.items()
            if isinstance(value, (int, float))
        },
    )


async def _out(
    session: AsyncSession,
    profile: VoiceProfile,
    providers: dict[int, Provider] | None = None,
    entities: dict[int, str] | None = None,
) -> VoiceOut:
    provider_map = providers if providers is not None else await _tts_providers(session)
    entity_map = entities
    if entity_map is None:
        rows = await session.execute(
            select(Entity.id, Entity.canonical_name).where(Entity.book_id == profile.book_id)
        )
        entity_map = dict(rows.all())
    provider = provider_map.get(profile.provider_id) if profile.provider_id else None
    engine = (
        "browser" if voice_service.is_browser(profile) else ("provider" if provider else "edge")
    )
    return VoiceOut(
        id=profile.id,
        book_id=profile.book_id,
        name=profile.name,
        role=profile.role,
        entity_id=profile.entity_id,
        entity_name=entity_map.get(profile.entity_id or -1, ""),
        provider_id=profile.provider_id,
        provider_name=(provider.name or provider.model) if provider else "",
        provider_model=provider.model if provider else "",
        voice_id=profile.voice_id,
        engine=engine,
        browser_voice=voice_service.browser_voice(profile),
        target_model=profile.target_model,
        speed=profile.speed,
        pitch=profile.pitch,
        volume=profile.volume,
        clone_status=profile.clone_status,
        clone_voice_id=profile.clone_voice_id,
        design_prompt=profile.design_prompt,
        design_status=profile.design_status,
        has_clone_sample=bool(profile.clone_audio_path),
        can_clone=_can_clone(provider),
        can_design=_can_design(provider),
        preview_url=f"/api/voices/{profile.id}/preview/audio" if profile.preview_path else None,
        is_default=profile.is_default,
        sort=profile.sort,
        is_custom=profile.provider_id is not None,
    )


async def _list(session: AsyncSession, book_id: int) -> VoiceListOut:
    profiles = await voice_service.ensure_defaults(session, book_id)
    providers = await _tts_providers(session)
    rows = await session.execute(
        select(Entity.id, Entity.canonical_name).where(Entity.book_id == book_id)
    )
    entities = dict(rows.all())
    items = [await _out(session, profile, providers, entities) for profile in profiles]
    return VoiceListOut(
        book_id=book_id,
        items=items,
        custom_count=sum(1 for item in items if item.is_custom),
        edge_voices=[
            EdgeVoiceOut(id=voice_id, label=label) for voice_id, label in voice_service.EDGE_VOICES
        ],
        providers=[_provider_out(provider) for provider in providers.values()],
    )


@router.get("/books/{book_id}/voices", response_model=VoiceListOut)
async def list_voices(book_id: int, session: AsyncSession = Depends(get_session)) -> VoiceListOut:
    """音色档案列表；第一次打开会自动建一个「旁白」。"""
    return await _list(session, book_id)


@router.post("/books/{book_id}/voices", response_model=VoiceOut, status_code=201)
async def create_voice(
    book_id: int, payload: VoiceCreate, session: AsyncSession = Depends(get_session)
) -> VoiceOut:
    profile = await voice_service.create_profile(
        session,
        book_id,
        name=payload.name,
        role=payload.role,
        entity_id=payload.entity_id,
        provider_id=payload.provider_id,
        voice_id=payload.voice_id,
        target_model=payload.target_model,
        speed=payload.speed,
        pitch=payload.pitch,
        volume=payload.volume,
    )
    return await _out(session, profile)


@router.patch("/voices/{voice_id}", response_model=VoiceOut)
async def update_voice(
    voice_id: int, payload: VoiceUpdate, session: AsyncSession = Depends(get_session)
) -> VoiceOut:
    profile = await voice_service.get_profile(session, voice_id)
    updated = await voice_service.update_profile(
        session, profile, payload.model_dump(exclude_unset=True)
    )
    return await _out(session, updated)


@router.delete("/voices/{voice_id}", status_code=204, response_model=None)
async def delete_voice(voice_id: int, session: AsyncSession = Depends(get_session)) -> None:
    profile = await voice_service.get_profile(session, voice_id)
    await voice_service.delete_profile(session, profile)


@router.post("/voices/{voice_id}/clone", response_model=VoiceOut)
async def clone_voice(
    voice_id: int,
    file: UploadFile = File(...),
    ref_text: str = Form(default=""),
    session: AsyncSession = Depends(get_session),
) -> VoiceOut:
    """上传参考音频并克隆（仅千问 / MiniMax）。千问是异步审核，返回 `deploying`。"""
    profile = await voice_service.get_profile(session, voice_id)
    data = await file.read()
    if not data:
        raise AppError(ErrorCode.BAD_REQUEST, "参考音频是空的。", status_code=400)
    updated = await voice_service.clone(
        session,
        profile,
        data=data,
        mime=file.content_type or "audio/wav",
        ref_text=ref_text,
    )
    return await _out(session, updated)


@router.get("/voices/{voice_id}/clone", response_model=VoiceOut)
async def clone_status(voice_id: int, session: AsyncSession = Depends(get_session)) -> VoiceOut:
    """查询克隆状态（千问审核中时前端会轮询这个）。"""
    profile = await voice_service.get_profile(session, voice_id)
    updated = await voice_service.refresh_clone_status(session, profile)
    return await _out(session, updated)


@router.post("/voices/{voice_id}/design", response_model=VoiceOut)
async def design_voice(
    voice_id: int,
    payload: VoiceDesignIn,
    session: AsyncSession = Depends(get_session),
) -> VoiceOut:
    """用提示词设计音色（千问 voice-enrollment / MiniMax voice_design）。

    创建音色免费；返回的预览音频可能计费，已按 `voice_design_preview` 记账。
    """
    profile = await voice_service.get_profile(session, voice_id)
    updated = await voice_service.design(
        session,
        profile,
        prompt=payload.prompt,
        preview_text=payload.preview_text,
    )
    return await _out(session, updated)


@router.post("/voices/{voice_id}/preview", response_model=PreviewOut)
async def preview_voice(
    voice_id: int,
    payload: PreviewIn,
    session: AsyncSession = Depends(get_session),
) -> PreviewOut:
    """试听；**算一次计费**，返回金额。"""
    profile = await voice_service.get_profile(session, voice_id)
    text = (payload.text or "").strip() or voice_service.PREVIEW_TEXT
    result = await voice_service.synthesize(
        session,
        profile=profile,
        text=text,
        book_id=profile.book_id,
        action="tts_preview",
        ref_type="voice",
        ref_id=profile.id,
    )

    target_dir = paths.audio_dir() / str(profile.book_id) / "voice"
    target_dir.mkdir(parents=True, exist_ok=True)
    extension = voice_service.media_extension(result.content_type)
    target = target_dir / f"preview-{profile.id}{extension}"
    target.write_bytes(result.audio)
    profile.preview_path = paths.rel_to_data(target)
    await session.commit()

    return PreviewOut(
        voice_id=profile.id,
        audio_url=f"/api/voices/{profile.id}/preview/audio",
        cost=result.cost,
        chars=result.chars,
        duration_ms=result.duration_ms,
        billed=result.provider is not None,
    )


@router.get("/voices/{voice_id}/preview/audio")
async def preview_audio(
    voice_id: int, session: AsyncSession = Depends(get_session)
) -> FileResponse:
    profile = await session.get(VoiceProfile, voice_id)
    if profile is None or not profile.preview_path:
        raise AppError(ErrorCode.NOT_FOUND, "这个音色还没有试听音频。", status_code=404)
    target = paths.data_dir() / profile.preview_path
    if not target.exists():
        raise AppError(ErrorCode.NOT_FOUND, "试听音频文件丢失了，重新试听一次。", status_code=404)
    media = {"wav": "audio/wav", "m4a": "audio/mp4"}.get(target.suffix.lstrip("."), "audio/mpeg")
    return FileResponse(target, media_type=media, filename=target.name)
