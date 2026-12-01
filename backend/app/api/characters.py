"""角色卡与角色库接口。

角色库 = 用户从摘要抽取的实体里「导入」进来的人物；只有库内角色会出现在角色页、
自动出场与提示词里。删除只是移出库（可重新导入），实体本身不删。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import paths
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
    ImportRequest,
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
        kind=entity.kind or "",
        appearance=entity.appearance or "",
        seed=member.seed,
        seed_locked=entity.image_seed is not None,
        locked=bool(entity.locked),
        reference_url=f"/api/characters/{entity.id}/reference" if entity.reference_path else None,
    )


async def _aliases_of(session: AsyncSession, book_id: int) -> dict[int, list[str]]:
    aliases: dict[int, list[str]] = {}
    for entity_id, alias in await session.execute(
        select(EntityAlias.entity_id, EntityAlias.alias).where(EntityAlias.book_id == book_id)
    ):
        aliases.setdefault(entity_id, []).append(alias)
    return aliases


async def _library(session: AsyncSession, book_id: int) -> CharacterListOut:
    aliases = await _aliases_of(session, book_id)
    entities = await cast_service.library_entities(session, book_id)
    return CharacterListOut(
        book_id=book_id,
        items=[_to_out(entity, book_id, aliases.get(entity.id, [])) for entity in entities],
    )


async def _book_or_404(session: AsyncSession, book_id: int) -> Book:
    book = await session.get(Book, book_id)
    if book is None:
        raise AppError(ErrorCode.NOT_FOUND, "这本书不存在。", status_code=404)
    return book


@router.get("/books/{book_id}/characters", response_model=CharacterListOut)
async def list_characters(
    book_id: int, session: AsyncSession = Depends(get_session)
) -> CharacterListOut:
    """角色库（导入前是空列表）。"""
    await _book_or_404(session, book_id)
    return await _library(session, book_id)


@router.get("/books/{book_id}/characters/candidates", response_model=CharacterListOut)
async def list_candidates(
    book_id: int, session: AsyncSession = Depends(get_session)
) -> CharacterListOut:
    """可导入的候选：只列还没入库、且看起来像人的实体（由模型标注或启发式判断）。"""
    await _book_or_404(session, book_id)
    aliases = await _aliases_of(session, book_id)
    entities = await cast_service.candidate_entities(session, book_id)
    return CharacterListOut(
        book_id=book_id,
        items=[_to_out(entity, book_id, aliases.get(entity.id, [])) for entity in entities],
    )


@router.post("/books/{book_id}/characters/import", response_model=CharacterListOut)
async def import_characters(
    book_id: int, payload: ImportRequest, session: AsyncSession = Depends(get_session)
) -> CharacterListOut:
    """把候选导入角色库；已入库的不会被重复处理。"""
    await _book_or_404(session, book_id)
    if not payload.entity_ids:
        raise AppError(ErrorCode.BAD_REQUEST, "没有选择要导入的角色。", status_code=400)
    await cast_service.import_entities(session, book_id, payload.entity_ids)
    return await _library(session, book_id)


@router.patch("/characters/{entity_id}", response_model=CharacterOut)
async def update_character(
    entity_id: int, payload: CharacterUpdate, session: AsyncSession = Depends(get_session)
) -> CharacterOut:
    """改角色卡。锁定后只能解锁（长按 5 秒由前端控制），不能改内容。"""
    entity = await session.get(Entity, entity_id)
    if entity is None:
        raise AppError(ErrorCode.NOT_FOUND, "这个角色不存在。", status_code=404)
    fields = payload.model_fields_set
    editing = {"appearance", "seed"} & fields
    if entity.locked and editing:
        raise AppError(
            ErrorCode.BAD_REQUEST, "这个角色已锁定，先长按锁定按钮 5 秒解锁再改。", status_code=409
        )
    if "appearance" in fields and payload.appearance is not None:
        entity.appearance = payload.appearance.strip()[:2000]
    if "seed" in fields:
        entity.image_seed = payload.seed
    if "locked" in fields and payload.locked is not None:
        entity.locked = payload.locked
    await session.commit()
    await session.refresh(entity)
    aliases = list(
        await session.scalars(select(EntityAlias.alias).where(EntityAlias.entity_id == entity.id))
    )
    return _to_out(entity, entity.book_id, aliases)


@router.delete("/characters/{entity_id}", status_code=204, response_model=None)
async def delete_character(entity_id: int, session: AsyncSession = Depends(get_session)) -> None:
    """移出角色库（不删实体，之后还能重新导入）；锁定的角色拒绝删除。"""
    entity = await session.get(Entity, entity_id)
    if entity is None:
        raise AppError(ErrorCode.NOT_FOUND, "这个角色不存在。", status_code=404)
    await cast_service.remove_from_library(session, entity)


@router.post("/characters/{entity_id}/reference", response_model=CharacterOut)
async def upload_reference(
    entity_id: int,
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_session),
) -> CharacterOut:
    """上传角色参考图（PNG/JPEG/WebP，≤8 MB）。锁定后不能改。"""
    entity = await session.get(Entity, entity_id)
    if entity is None:
        raise AppError(ErrorCode.NOT_FOUND, "这个角色不存在。", status_code=404)
    if entity.locked:
        raise AppError(ErrorCode.BAD_REQUEST, "这个角色已锁定，先解锁再换参考图。", status_code=409)
    data = await file.read()
    await cast_service.save_reference(session, entity, data, file.content_type or "")
    aliases = list(
        await session.scalars(select(EntityAlias.alias).where(EntityAlias.entity_id == entity.id))
    )
    return _to_out(entity, entity.book_id, aliases)


@router.delete("/characters/{entity_id}/reference", response_model=CharacterOut)
async def delete_reference(
    entity_id: int, session: AsyncSession = Depends(get_session)
) -> CharacterOut:
    entity = await session.get(Entity, entity_id)
    if entity is None:
        raise AppError(ErrorCode.NOT_FOUND, "这个角色不存在。", status_code=404)
    if entity.locked:
        raise AppError(ErrorCode.BAD_REQUEST, "这个角色已锁定，先解锁再改参考图。", status_code=409)
    await cast_service.clear_reference(session, entity)
    aliases = list(
        await session.scalars(select(EntityAlias.alias).where(EntityAlias.entity_id == entity.id))
    )
    return _to_out(entity, entity.book_id, aliases)


@router.get("/characters/{entity_id}/reference")
async def get_reference(
    entity_id: int, session: AsyncSession = Depends(get_session)
) -> FileResponse:
    entity = await session.get(Entity, entity_id)
    if entity is None or not entity.reference_path:
        raise AppError(ErrorCode.NOT_FOUND, "这个角色还没有参考图。", status_code=404)
    target = paths.data_dir() / entity.reference_path
    if not target.exists():
        raise AppError(ErrorCode.NOT_FOUND, "参考图文件丢失了，重新上传一张。", status_code=404)
    media = {".png": "image/png", ".jpg": "image/jpeg", ".webp": "image/webp"}.get(
        target.suffix.lower(), "application/octet-stream"
    )
    return FileResponse(target, media_type=media)


@router.patch("/scenes/{scene_id}/cast", response_model=CastOut)
async def update_scene_cast(
    scene_id: int, payload: CastUpdate, session: AsyncSession = Depends(get_session)
) -> CastOut:
    """手动指定某一幕的出场角色；`locked=false` 回到自动识别。"""
    scene = await session.get(Scene, scene_id)
    if scene is None:
        raise AppError(ErrorCode.NOT_FOUND, "这个场景不存在。", status_code=404)
    if payload.locked and payload.entity_ids:
        # 只允许从角色库里选人，避免把地点/作品塞进提示词
        allowed = {
            entity.id for entity in await cast_service.library_entities(session, scene.book_id)
        }
        bad = [entity_id for entity_id in payload.entity_ids if entity_id not in allowed]
        if bad:
            raise AppError(ErrorCode.BAD_REQUEST, "只能选择已导入角色库的角色。", status_code=400)
    members = await cast_service.set_cast(
        session, scene, locked=payload.locked, entity_ids=payload.entity_ids
    )
    return CastOut(
        scene_id=scene.id,
        locked=scene.cast_locked,
        cast=[CastMemberOut(id=member.id, name=member.name) for member in members],
    )
