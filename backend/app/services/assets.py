"""产出物管理：图片 / 音频 / 孤儿文件 / 磁盘占用。

原则：
- **删数据库记录必须同时删文件**，否则磁盘只涨不降（M4 之前删书漏过音频，踩过）。
- 删文件必须同时清数据库引用，否则界面会显示一个打不开的图/放不出的音。
- 孤儿扫描只报「能证明没人引用」的文件：数据库里引用了但文件没了，也算一类问题，
  但要分开报（一个是垃圾，一个是坏引用）。
- 所有路径都从 `core/paths.py` 拼，删之前 `resolve()` 并确认在 `data/` 内。
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import paths
from app.db.models import Book, Chapter, Entity, ImageAsset, Scene, Utterance, VoiceProfile

logger = logging.getLogger("novel.assets")


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _safe(relative: str) -> Path | None:
    """把库里的相对路径变成 data/ 下的绝对路径；越界一律返回 None。"""
    if not relative:
        return None
    target = (paths.data_dir() / relative).resolve()
    try:
        target.relative_to(paths.data_dir())
    except ValueError:
        logger.warning("拒绝越界路径：%s", relative)
        return None
    return target


async def overview(session: AsyncSession) -> dict[str, object]:
    """按**数据库引用**统计，和下面的列表一一对得上。

    不扫磁盘文件：`audio/` 下还有试听与克隆样本，`images/` 下有角色参考图；
    把它们混进「图片/音频」里，会出现「统计 5 张、列表 4 条」的对不上。
    磁盘上的无名文件交给「孤儿扫描」单独处理。
    """
    assets = list(await session.scalars(select(ImageAsset)))
    audio_rows = list(
        await session.scalars(select(Utterance).where(Utterance.audio_path.is_not(None)))
    )

    def image_size(asset: ImageAsset) -> int:
        target = _safe(asset.path)
        return _size(target) if target else 0

    def audio_size(row: Utterance) -> int:
        target = _safe(row.audio_path or "")
        return _size(target) if target else int(row.audio_bytes or 0)

    by_book: dict[int, dict[str, int]] = {}
    for book in await session.scalars(select(Book).order_by(Book.id)):
        by_book[book.id] = {
            "images": 0,
            "image_bytes": 0,
            "audio": 0,
            "audio_bytes": 0,
        }
    for asset in assets:
        bucket = by_book.setdefault(
            asset.book_id, {"images": 0, "image_bytes": 0, "audio": 0, "audio_bytes": 0}
        )
        bucket["images"] += 1
        bucket["image_bytes"] += image_size(asset)
    for row in audio_rows:
        bucket = by_book.setdefault(
            row.book_id, {"images": 0, "image_bytes": 0, "audio": 0, "audio_bytes": 0}
        )
        bucket["audio"] += 1
        bucket["audio_bytes"] += audio_size(row)

    titles = {row.id: row.title for row in await session.scalars(select(Book))}
    books = [
        {"book_id": book_id, "title": titles.get(book_id, ""), **values}
        for book_id, values in by_book.items()
    ]

    usage = shutil.disk_usage(paths.data_dir())
    return {
        "images": {
            "files": len(assets),
            "bytes": sum(image_size(asset) for asset in assets),
        },
        "audio": {
            "files": len(audio_rows),
            "bytes": sum(audio_size(row) for row in audio_rows),
        },
        "books": books,
        "disk": {"total": usage.total, "used": usage.used, "free": usage.free},
    }


async def list_images(
    session: AsyncSession, *, book_id: int | None = None, limit: int = 200
) -> list[dict[str, object]]:
    stmt = select(ImageAsset).order_by(ImageAsset.id.desc()).limit(limit)
    if book_id is not None:
        stmt = stmt.where(ImageAsset.book_id == book_id)
    titles = {row.id: row.title for row in await session.scalars(select(Book))}
    items: list[dict[str, object]] = []
    for asset in await session.scalars(stmt):
        target = _safe(asset.path)
        items.append(
            {
                "id": asset.id,
                "book_id": asset.book_id,
                "book_title": titles.get(asset.book_id, ""),
                "scene_id": asset.scene_id,
                "path": asset.path,
                "url": f"/api/assets/images/{asset.id}/file",
                "width": asset.width,
                "height": asset.height,
                "model": asset.model,
                "is_current": asset.is_current,
                "bytes": _size(target) if target else 0,
                "created_at": asset.created_at.isoformat(),
            }
        )
    return items


async def list_audio(
    session: AsyncSession, *, book_id: int | None = None, limit: int = 200
) -> list[dict[str, object]]:
    stmt = (
        select(Utterance)
        .where(Utterance.audio_path.is_not(None))
        .order_by(Utterance.id.desc())
        .limit(limit)
    )
    if book_id is not None:
        stmt = stmt.where(Utterance.book_id == book_id)
    rows = list(await session.scalars(stmt))
    chapters = {row.id: (row.idx, row.title) for row in await session.scalars(select(Chapter))}
    titles = {row.id: row.title for row in await session.scalars(select(Book))}
    items: list[dict[str, object]] = []
    for row in rows:
        chapter_idx, chapter_title = chapters.get(row.chapter_id, (0, ""))
        target = _safe(row.audio_path or "")
        items.append(
            {
                "id": row.id,
                "book_id": row.book_id,
                "book_title": titles.get(row.book_id, ""),
                "chapter_id": row.chapter_id,
                "chapter_idx": chapter_idx,
                "chapter_title": chapter_title,
                "idx": row.idx,
                "text": row.text[:60],
                "duration_ms": row.duration_ms or 0,
                "bytes": _size(target) if target else row.audio_bytes,
                "format": row.audio_format,
                "voice_profile_id": row.voice_profile_id,
                "status": row.status,
            }
        )
    return items


async def delete_images(session: AsyncSession, ids: list[int]) -> dict[str, int]:
    freed = 0
    deleted = 0
    for asset in await session.scalars(select(ImageAsset).where(ImageAsset.id.in_(ids))):
        target = _safe(asset.path)
        if target is not None:
            freed += _size(target)
            target.unlink(missing_ok=True)
        if asset.is_current:
            scene = await session.get(Scene, asset.scene_id)
            if scene is not None and scene.image_path == asset.path:
                scene.image_path = ""
                scene.image_status = "pending"
        await session.delete(asset)
        deleted += 1
    await session.commit()
    return {"deleted": deleted, "freed_bytes": freed}


async def delete_audio(session: AsyncSession, ids: list[int]) -> dict[str, int]:
    freed = 0
    deleted = 0
    for row in await session.scalars(select(Utterance).where(Utterance.id.in_(ids))):
        target = _safe(row.audio_path or "")
        if target is not None:
            freed += _size(target)
            target.unlink(missing_ok=True)
        row.audio_path = None
        row.status = "pending"
        row.duration_ms = None
        row.audio_bytes = 0
        deleted += 1
    await session.commit()
    return {"deleted": deleted, "freed_bytes": freed}


async def _referenced(session: AsyncSession) -> tuple[set[str], set[str]]:
    images: set[str] = {row for row in await session.scalars(select(ImageAsset.path))}
    images |= {row for row in await session.scalars(select(Entity.reference_path)) if row}

    audio: set[str] = {row for row in await session.scalars(select(Utterance.audio_path)) if row}
    for column in (
        VoiceProfile.clone_audio_path,
        VoiceProfile.preview_path,
    ):
        audio |= {row for row in await session.scalars(select(column)) if row}
    return images, audio


def _walk(root: Path) -> list[Path]:
    if not root.exists():
        return []
    return [item for item in root.rglob("*") if item.is_file()]


async def scan_orphans(session: AsyncSession) -> dict[str, list[dict[str, object]]]:
    image_refs, audio_refs = await _referenced(session)

    orphans: list[dict[str, object]] = []
    for kind, root, refs in (
        ("image", paths.images_dir(), image_refs),
        ("audio", paths.audio_dir(), audio_refs),
    ):
        for file in _walk(root):
            relative = paths.rel_to_data(file)
            if relative in refs:
                continue
            orphans.append(
                {
                    "kind": kind,
                    "path": relative,
                    "bytes": _size(file),
                    "reason": "文件在磁盘上，但数据库里没有引用",
                }
            )

    missing: list[dict[str, object]] = []
    for kind, refs in (("image", image_refs), ("audio", audio_refs)):
        for relative in refs:
            target = _safe(str(relative))
            if target is not None and not target.exists():
                missing.append(
                    {
                        "kind": kind,
                        "path": relative,
                        "bytes": 0,
                        "reason": "数据库有引用，但文件已经不在了",
                    }
                )
    return {"orphans": orphans, "missing": missing}


async def delete_orphans(session: AsyncSession, relatives: list[str]) -> dict[str, int]:
    """只删「现在仍然没人引用」的文件；传进来的路径会重新校验一次。"""
    image_refs, audio_refs = await _referenced(session)
    all_refs = image_refs | audio_refs
    freed = 0
    deleted = 0
    for relative in relatives:
        if relative in all_refs:
            continue
        target = _safe(relative)
        if target is None or not target.exists():
            continue
        freed += _size(target)
        target.unlink(missing_ok=True)
        deleted += 1
    return {"deleted": deleted, "freed_bytes": freed}
