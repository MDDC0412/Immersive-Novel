"""角色卡与每幕出场角色接口。

角色卡 = 角色的英文外貌描述 + 固定 seed；出场角色默认按正文自动识别，
用户可以在场景卡上手动勾选覆盖。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.db.models import Book, Entity, EntityAlias, Scene
from app.db.session import get_session
from app.schemas.characters import (
    CastMemberOut,
    CastOut,
    CastUpdate,
    CharacterListOut,
    CharacterOut,
    CharacterUpdate,
)
from app.services.images import cast as cast_service

router = APIRouter(prefix="/api", tags=["characters"])


def _to_out(entity: Entity, book_id: int, aliases: list[str]) -> CharacterOut:
    member = cast_service.member_of(entity, book_id)
    return CharacterOut(
        id=entity.id,
        name=entity.canonical_name,
        aliases=sorted(aliases),
        description=entity.description or "",
        appearance=entity.appearance or "",
        seed=member.seed,
        seed_locked=entity.image_seed is not None,
    )


@router.get("/books/{book_id}/characters", response_model=CharacterListOut)
async def list_characters(
    book_id: int, session: AsyncSession = Depends(get_session)
) -> CharacterListOut:
    """这本书的角色卡（来自索引期抽取的 entities）。"""
    book = await session.get(Book, book_id)
    if book is None:
        raise AppError(ErrorCode.NOT_FOUND, "这本书不存在。", status_code=404)

    entities = list(
        await session.scalars(select(Entity).where(Entity.book_id == book_id).order_by(Entity.id))
    )
    # 实体表里混着地点/计划/书名；角色卡只展示看起来像人的，免得用户被红岸工程淹没
    entities = [entity for entity in entities if cast_service.looks_like_person(entity)]
    aliases: dict[int, list[str]] = {}
    for entity_id, alias in await session.execute(
        select(EntityAlias.entity_id, EntityAlias.alias).where(EntityAlias.book_id == book_id)
    ):
        aliases.setdefault(entity_id, []).append(alias)
    return CharacterListOut(
        book_id=book_id,
        items=[_to_out(entity, book_id, aliases.get(entity.id, [])) for entity in entities],
    )


@router.patch("/characters/{entity_id}", response_model=CharacterOut)
async def update_character(
    entity_id: int, payload: CharacterUpdate, session: AsyncSession = Depends(get_session)
) -> CharacterOut:
    """改角色卡：外貌描述与固定 seed。seed 传 null = 回到按名字派生。"""
    entity = await session.get(Entity, entity_id)
    if entity is None:
        raise AppError(ErrorCode.NOT_FOUND, "这个角色不存在。", status_code=404)
    fields = payload.model_fields_set
    if "appearance" in fields and payload.appearance is not None:
        entity.appearance = payload.appearance.strip()[:2000]
    if "seed" in fields:
        entity.image_seed = payload.seed
    await session.commit()
    await session.refresh(entity)

    aliases = list(
        await session.scalars(select(EntityAlias.alias).where(EntityAlias.entity_id == entity.id))
    )
    return _to_out(entity, entity.book_id, aliases)


@router.patch("/scenes/{scene_id}/cast", response_model=CastOut)
async def update_scene_cast(
    scene_id: int, payload: CastUpdate, session: AsyncSession = Depends(get_session)
) -> CastOut:
    """手动指定某一幕的出场角色；`locked=false` 回到自动识别。"""
    scene = await session.get(Scene, scene_id)
    if scene is None:
        raise AppError(ErrorCode.NOT_FOUND, "这个场景不存在。", status_code=404)
    members = await cast_service.set_cast(
        session, scene, locked=payload.locked, entity_ids=payload.entity_ids
    )
    return CastOut(
        scene_id=scene.id,
        locked=scene.cast_locked,
        cast=[CastMemberOut(id=member.id, name=member.name) for member in members],
    )
