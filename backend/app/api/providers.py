"""供应商接口：CRUD + 体检。

只做「校验请求 → 调 service → 返回 schema」，不写业务逻辑、不直接查库（AGENTS.md §4.1）。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session
from app.schemas.providers import ModelListOut, ProviderIn, ProviderOut, ProviderUpdate
from app.services import providers as provider_service

router = APIRouter(prefix="/api/providers", tags=["providers"])


@router.get("", response_model=list[ProviderOut])
async def list_providers(session: AsyncSession = Depends(get_session)) -> list[ProviderOut]:
    rows = await provider_service.list_providers(session)
    return [provider_service.to_out(row) for row in rows]


@router.post("", response_model=ProviderOut, status_code=status.HTTP_201_CREATED)
async def create_provider(
    payload: ProviderIn, session: AsyncSession = Depends(get_session)
) -> ProviderOut:
    row = await provider_service.create_provider(session, payload)
    return provider_service.to_out(row)


@router.get("/{provider_id}", response_model=ProviderOut)
async def get_provider(
    provider_id: int, session: AsyncSession = Depends(get_session)
) -> ProviderOut:
    row = await provider_service.get_provider(session, provider_id)
    return provider_service.to_out(row)


@router.patch("/{provider_id}", response_model=ProviderOut)
async def update_provider(
    provider_id: int,
    payload: ProviderUpdate,
    session: AsyncSession = Depends(get_session),
) -> ProviderOut:
    row = await provider_service.update_provider(session, provider_id, payload)
    return provider_service.to_out(row)


@router.delete("/{provider_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_provider(provider_id: int, session: AsyncSession = Depends(get_session)) -> None:
    await provider_service.delete_provider(session, provider_id)


@router.post("/{provider_id}/check", response_model=ProviderOut)
async def check_provider(
    provider_id: int, session: AsyncSession = Depends(get_session)
) -> ProviderOut:
    """体检：真打一次上游，结果落 last_check_json。返回体里密钥仍是打码值。"""
    return await provider_service.check_provider(session, provider_id)


@router.get("/{provider_id}/models", response_model=ModelListOut)
async def list_models(
    provider_id: int, session: AsyncSession = Depends(get_session)
) -> ModelListOut:
    """拉模型列表给前端做下拉；`limits_detected=false` 时提示用户手填上限。"""
    return await provider_service.list_models(session, provider_id)
