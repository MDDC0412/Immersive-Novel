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
    AudioAssetListOut,
    AudioChapterGroupOut,
    DeleteAssetsOut,
    DeleteAudioIn,
    DeleteIdsIn,
    DeletePathsIn,
    ImageAssetListOut,
    OrphanScanOut,
)
from app.services import assets as asset_service

router = APIRouter(prefix="/api/assets", tags=["assets"])


@router.get("/overview", response_model=AssetsOverviewOut)
async def overview(session: AsyncSession = Depends(get_session)) -> AssetsOverviewOut:
    return AssetsOverviewOut.model_validate(await asset_service.overview(session))


@router.get("/images", response_model=ImageAssetListOut)
async def list_images(
    book_id: int | None = Query(default=None),
    only_current: bool = Query(default=False, description="只看当前生效的图"),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=60, ge=1, le=200),
    session: AsyncSession = Depends(get_session),
) -> ImageAssetListOut:
    rows = await asset_service.list_images(
        session, book_id=book_id, only_current=only_current, offset=offset, limit=limit
    )
    return ImageAssetListOut.model_validate(rows)


@router.get("/audio/summary", response_model=list[AudioChapterGroupOut])
async def audio_summary(
    book_id: int | None = Query(default=None),
    session: AsyncSession = Depends(get_session),
) -> list[AudioChapterGroupOut]:
    """按书 → 章汇总音频，产出物界面先看分组再展开。"""
    rows = await asset_service.audio_summary(session, book_id=book_id)
    return [AudioChapterGroupOut(**row) for row in rows]  # type: ignore[arg-type]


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


@router.get("/audio", response_model=AudioAssetListOut)
async def list_audio(
    chapter_id: int = Query(..., ge=1, description="按章展开；先用 /audio/summary 拿分组"),
    keyword: str = Query(default="", description="按句子文本搜索"),
    only_stale: bool = Query(default=False, description="只看换过音色、待重合成的句子"),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=60, ge=1, le=500),
    session: AsyncSession = Depends(get_session),
) -> AudioAssetListOut:
    rows = await asset_service.list_audio(
        session,
        chapter_id=chapter_id,
        keyword=keyword,
        only_stale=only_stale,
        offset=offset,
        limit=limit,
    )
    return AudioAssetListOut.model_validate(rows)


@router.post("/audio/delete", response_model=DeleteAssetsOut)
async def delete_audio(
    payload: DeleteAudioIn, session: AsyncSession = Depends(get_session)
) -> DeleteAssetsOut:
    """按句子 id 删，或传 chapter_id 整章删（产出物里按章清理更顺手）。"""
    if payload.chapter_id is not None:
        result = await asset_service.delete_chapter_audio(session, payload.chapter_id)
    elif payload.ids:
        result = await asset_service.delete_audio(session, payload.ids)
    else:
        raise AppError(
            ErrorCode.BAD_REQUEST, "要删哪些音频？请给句子 id 或 chapter_id。", status_code=400
        )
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
