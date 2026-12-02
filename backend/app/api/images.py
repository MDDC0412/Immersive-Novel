"""插图接口：场景卡、单场景重画、预生成、导出。

只做「校验 → 调 service → 返回 schema」（AGENTS.md §4.1）。
"""

from __future__ import annotations

import io
from collections import Counter
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import paths
from app.core.errors import AppError, ErrorCode
from app.db.models import Book, Chapter, ChapterSummary, ImageAsset, ReadingProgress, Scene
from app.db.session import get_session
from app.schemas.images import (
    CastMemberOut,
    ImageProviderOut,
    ImageStatusOut,
    PrefetchRequest,
    PrefetchResult,
    RegenerateRequest,
    SceneListOut,
    SceneOut,
    SceneUpdate,
)
from app.services import library
from app.services.images import cast as cast_service
from app.services.images import scenes as scene_service
from app.services.images import service as image_service
from app.workers.queue import JobQueue

router = APIRouter(prefix="/api", tags=["images"])


def get_queue(request: Request) -> JobQueue:
    queue = getattr(request.app.state, "jobs", None)
    if queue is None:  # pragma: no cover
        raise RuntimeError("任务队列尚未启动")
    return queue


def _provider_out(state: image_service.ProviderState) -> ImageProviderOut:
    provider = state.provider
    if provider is None:
        return ImageProviderOut(
            state="missing", label="未配置", detail=state.detail, tier=state.tier
        )
    return ImageProviderOut(
        state="degraded" if state.detail else "ready",
        label=provider.model or provider.name,
        detail=state.detail,
        tier=state.tier,
        capabilities=image_service.caps(provider),
    )


def _to_out(scene: Scene, members: list[cast_service.CastMember] | None = None) -> SceneOut:
    ready = bool(scene.image_path) and scene.image_status == "ready"
    return SceneOut(
        id=scene.id,
        chapter_id=scene.chapter_id,
        idx=scene.idx,
        seg_start=scene.seg_start,
        seg_end=scene.seg_end,
        beat=scene.beat,
        prompt=scene.prompt,
        style=scene.style,
        seed=scene.seed,
        image_status=scene.image_status,  # type: ignore[arg-type]
        image_url=f"/api/scenes/{scene.id}/image/file?v={scene.attempts}" if ready else None,
        error=scene.error,
        attempts=scene.attempts,
        cast=[CastMemberOut(id=member.id, name=member.name) for member in members or []],
        cast_locked=bool(scene.cast_locked),
    )


@router.get("/books/{book_id}/chapters/{idx}/scenes", response_model=SceneListOut)
async def list_scenes(
    book_id: int, idx: int, session: AsyncSession = Depends(get_session)
) -> SceneListOut:
    """该章的场景卡。没有场景（还没跑摘要）就返回空列表 + 当前图像能力。"""
    chapter = await library.get_chapter(session, book_id, idx)
    # 新摘要跑完可能带新场景：读之前同步一次，避免「库里明明有摘要但场景卡是空的」
    await scene_service.sync_chapter(session, chapter.id)
    items = await scene_service.list_for_chapter(session, chapter.id)
    casts = await cast_service.resolve_casts(session, book_id, items)
    state = await image_service.current_provider(session)
    has_summary = await session.get(ChapterSummary, chapter.id) is not None
    if has_summary and items:
        source: str = "llm"
    elif items:
        source = "rule"
    else:
        source = "none"
    return SceneListOut(
        book_id=book_id,
        chapter_idx=chapter.idx,
        chapter_title=chapter.title,
        provider=_provider_out(state),
        scenes=[_to_out(item, casts.get(item.id, [])) for item in items],
        has_summary=has_summary,
        scene_source=source,  # type: ignore[arg-type]
        char_count=chapter.char_count or 0,
    )


@router.patch("/scenes/{scene_id}", response_model=SceneOut)
async def update_scene(
    scene_id: int, payload: SceneUpdate, session: AsyncSession = Depends(get_session)
) -> SceneOut:
    scene = await session.get(Scene, scene_id)
    if scene is None:
        raise AppError(ErrorCode.NOT_FOUND, "这个场景不存在。", status_code=404)
    if payload.beat is not None:
        scene.beat = payload.beat.strip()[:2000]
    if payload.prompt is not None:
        scene.prompt = payload.prompt.strip()[:4000]
    if payload.style is not None:
        scene.style = payload.style.strip()[:200]
    if payload.seed is not None:
        scene.seed = payload.seed
    await session.commit()
    await session.refresh(scene)
    members = await cast_service.resolve_cast(session, scene)
    return _to_out(scene, members)


@router.post(
    "/scenes/{scene_id}/image",
    status_code=status.HTTP_202_ACCEPTED,
)
async def regenerate(
    scene_id: int,
    request: Request,
    payload: RegenerateRequest | None = None,
    session: AsyncSession = Depends(get_session),
) -> dict[str, object]:
    """重新生成这个场景的图（入队，不阻塞请求）。"""
    options = payload or RegenerateRequest()
    job = await image_service.regenerate_scene(
        session,
        get_queue(request),
        scene_id,
        aspect_ratio=options.aspect_ratio,
        upscale=options.upscale,
        tier=options.tier,
    )
    return {"job_id": job.id, "status": job.status, "priority": job.priority}


@router.get("/scenes/{scene_id}/image/file")
async def get_image_file(
    scene_id: int, session: AsyncSession = Depends(get_session)
) -> FileResponse:
    scene = await session.get(Scene, scene_id)
    if scene is None:
        raise AppError(ErrorCode.NOT_FOUND, "这个场景不存在。", status_code=404)
    asset = await session.scalar(
        select(ImageAsset)
        .where(ImageAsset.scene_id == scene.id, ImageAsset.is_current.is_(True))
        .order_by(ImageAsset.created_at.desc())
        .limit(1)
    )
    if asset is None:
        raise AppError(ErrorCode.NOT_FOUND, "这个场景还没有生成插图。", status_code=404)
    target = paths.data_dir() / asset.path
    if not target.exists():
        raise AppError(ErrorCode.NOT_FOUND, "插图文件丢失了，可以点「重新生成」。", status_code=404)
    media = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
    }.get(target.suffix.lower(), "application/octet-stream")
    return FileResponse(target, media_type=media)


@router.post(
    "/books/{book_id}/images/prefetch",
    response_model=PrefetchResult,
    status_code=status.HTTP_202_ACCEPTED,
)
async def prefetch(
    book_id: int,
    payload: PrefetchRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> PrefetchResult:
    """按优先级预生成插图。默认只跑当前章 + 下一章，全书顺序要显式选。"""
    book = await session.get(Book, book_id)
    if book is None:
        raise AppError(ErrorCode.NOT_FOUND, "这本书不存在。", status_code=404)

    total_chapters = int(
        await session.scalar(
            select(Chapter.idx)
            .where(Chapter.book_id == book_id)
            .order_by(Chapter.idx.desc())
            .limit(1)
        )
        or 0
    )
    last = total_chapters

    if payload.scope == "all":
        targets = list(range(0, last + 1))
    elif payload.scope == "range":
        start = payload.chapter_from
        end = payload.chapter_to if payload.chapter_to is not None else start
        if end < start:
            raise AppError(
                ErrorCode.BAD_REQUEST, "章节范围的结束章不能小于开始章。", status_code=400
            )
        targets = list(range(start, min(end, last) + 1))
    else:
        progress = await session.get(ReadingProgress, book_id)
        current = progress.chapter_idx if progress is not None else 0
        targets = [idx for idx in (current, current + 1) if idx <= last]

    stats: dict[str, int] = {}
    jobs, skipped = await image_service.prefetch_chapters(
        session,
        get_queue(request),
        book_id,
        targets,
        per_chapter_min=payload.per_chapter_min,
        per_chapter_max=payload.per_chapter_max,
        force=payload.force,
        aspect_ratio=payload.aspect_ratio,
        upscale=payload.upscale,
        tier=payload.tier,
        stats=stats,
    )
    by_priority = Counter(str(job.priority) for job in jobs)
    detail = ""
    if not jobs:
        reasons: list[str] = []
        if stats.get("max_zero"):
            reasons.append("每章张数设为 0")
        if stats.get("no_scene"):
            reasons.append(f"{stats['no_scene']} 章没有场景")
        if stats.get("already"):
            reasons.append(f"{stats['already']} 张已经就绪或在队列里")
        detail = "没有入队：" + "；".join(reasons) if reasons else "没有需要生成的图。"
    return PrefetchResult(
        enqueued=len(jobs),
        skipped_chapters=skipped,
        chapters=targets,
        by_priority=dict(by_priority),
        detail=detail,
    )


@router.get("/books/{book_id}/images/status", response_model=ImageStatusOut)
async def image_status(
    book_id: int, session: AsyncSession = Depends(get_session)
) -> ImageStatusOut:
    book = await session.get(Book, book_id)
    if book is None:
        raise AppError(ErrorCode.NOT_FOUND, "这本书不存在。", status_code=404)
    counts = await scene_service.stats(session, book_id)
    state = await image_service.current_provider(session)
    return ImageStatusOut(book_id=book_id, **counts, provider=_provider_out(state))


@router.get("/books/{book_id}/images/export")
async def export_images(
    book_id: int, session: AsyncSession = Depends(get_session)
) -> StreamingResponse:
    """把已生成的插图打包下载（zip 里带 manifest.json，含每张图的提示词与场景文案）。"""
    data, filename = await image_service.export_zip(session, book_id)
    quoted = quote(filename)
    return StreamingResponse(
        io.BytesIO(data),
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quoted}"},
    )
