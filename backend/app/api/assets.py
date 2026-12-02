"""产出物管理接口：总览、图片/音频列表、批量删除、孤儿扫描与清理。

删除是**不可逆**操作：前端必须二次确认，接口只做「校验 + 转发」，
真正的文件与数据库清理在 `services/assets.py`。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import paths
from app.core.errors import AppError, ErrorCode
from app.db.models import ImageAsset
from app.db.session import get_session
from app.schemas.assets import (
    AssetsOverviewOut,
    AudioAssetOut,
    DeleteAssetsOut,
    DeleteIdsIn,
    DeletePathsIn,
    ImageAssetOut,
    OrphanScanOut,
)
from app.services import assets as asset_service

router = APIRouter(prefix="/api/assets", tags=["assets"])


@router.get("/overview", response_model=AssetsOverviewOut)
async def overview(session: AsyncSession = Depends(get_session)) -> AssetsOverviewOut:
    return AssetsOverviewOut.model_validate(await asset_service.overview(session))


@router.get("/images", response_model=list[ImageAssetOut])
async def list_images(
    book_id: int | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
    session: AsyncSession = Depends(get_session),
) -> list[ImageAssetOut]:
    rows = await asset_service.list_images(session, book_id=book_id, limit=limit)
    return [ImageAssetOut(**row) for row in rows]  # type: ignore[arg-type]


@router.get("/images/{asset_id}/file")
async def image_file(asset_id: int, session: AsyncSession = Depends(get_session)) -> FileResponse:
    """按资产 id 取图（管理页要能预览所有历史候选，而不只是当前生效那张）。"""
    asset = await session.get(ImageAsset, asset_id)
    if asset is None:
        raise AppError(ErrorCode.NOT_FOUND, "这张图不存在。", status_code=404)
    target = (paths.data_dir() / asset.path).resolve()
    try:
        target.relative_to(paths.data_dir())
    except ValueError:
        raise AppError(ErrorCode.NOT_FOUND, "路径不合法。", status_code=404) from None
    if not target.exists():
        raise AppError(ErrorCode.NOT_FOUND, "图片文件丢失了。", status_code=404)
    media = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
    }.get(target.suffix.lower(), "application/octet-stream")
    return FileResponse(target, media_type=media)


@router.post("/images/delete", response_model=DeleteAssetsOut)
async def delete_images(
    payload: DeleteIdsIn, session: AsyncSession = Depends(get_session)
) -> DeleteAssetsOut:
    result = await asset_service.delete_images(session, payload.ids)
    return DeleteAssetsOut(**result)


@router.get("/audio", response_model=list[AudioAssetOut])
async def list_audio(
    book_id: int | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
    session: AsyncSession = Depends(get_session),
) -> list[AudioAssetOut]:
    rows = await asset_service.list_audio(session, book_id=book_id, limit=limit)
    return [AudioAssetOut(**row) for row in rows]  # type: ignore[arg-type]


@router.post("/audio/delete", response_model=DeleteAssetsOut)
async def delete_audio(
    payload: DeleteIdsIn, session: AsyncSession = Depends(get_session)
) -> DeleteAssetsOut:
    result = await asset_service.delete_audio(session, payload.ids)
    return DeleteAssetsOut(**result)


@router.get("/orphans", response_model=OrphanScanOut)
async def scan_orphans(session: AsyncSession = Depends(get_session)) -> OrphanScanOut:
    return OrphanScanOut.model_validate(await asset_service.scan_orphans(session))


@router.post("/orphans/delete", response_model=DeleteAssetsOut)
async def delete_orphans(
    payload: DeletePathsIn, session: AsyncSession = Depends(get_session)
) -> DeleteAssetsOut:
    result = await asset_service.delete_orphans(session, payload.paths)
    return DeleteAssetsOut(**result)
