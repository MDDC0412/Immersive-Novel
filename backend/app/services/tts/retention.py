"""音频保留：按天数清理 + 磁盘上限淘汰。

两条硬规则：
1. **当前阅读章的音频永不清理**（正在听的那章被删掉，播放器会突然没声）。
2. 删除只动 `utterances.audio_path` 指向的音频；克隆样本、试听文件不在这里处理
   （它们是「配置」，不是「缓存」）。

清理前可用 `dry_run=True` 预览，管理页据此给用户看「将删除 N 个文件、释放 X MB」。
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import paths
from app.db.models import ReadingProgress, TaskJob, Utterance
from app.services import settings
from app.workers.queue import register, report

logger = logging.getLogger("novel.tts.retention")

KIND_CLEANUP = "cleanup"


def _size_of(path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


async def cleanup(
    session: AsyncSession, *, now: datetime | None = None, dry_run: bool = False
) -> dict[str, int | bool]:
    moment = now or datetime.now(UTC)
    keep_days = await settings.get_int(session, "audio_keep_days")
    keep_current = await settings.get_bool(session, "audio_keep_current_chapter")
    cap_mb = await settings.get_int(session, "audio_disk_cap_mb")
    cap_bytes = max(0, cap_mb) * 1024 * 1024

    current_chapters = {
        row for row in await session.scalars(select(ReadingProgress.chapter_id)) if row is not None
    }

    rows = list(await session.scalars(select(Utterance).where(Utterance.audio_path.is_not(None))))
    entries: list[tuple[Utterance, Path, int, datetime]] = []
    missing = 0
    for utterance in rows:
        target = paths.data_dir() / (utterance.audio_path or "")
        if not target.exists():
            missing += 1
            if not dry_run:
                utterance.audio_path = None
                utterance.status = "pending"
                utterance.duration_ms = None
                utterance.audio_bytes = 0
            continue
        mtime = datetime.fromtimestamp(target.stat().st_mtime, tz=UTC)
        entries.append((utterance, target, _size_of(target), mtime))

    to_delete: list[tuple[Utterance, Path, int, datetime]] = []
    kept: list[tuple[Utterance, Path, int, datetime]] = []
    skipped_current = 0

    for entry in entries:
        utterance = entry[0]
        if keep_current and utterance.chapter_id in current_chapters:
            kept.append(entry)
            skipped_current += 1
            continue
        age_days = (moment - entry[3]).total_seconds() / 86400
        if keep_days > 0 and age_days > keep_days:
            to_delete.append(entry)
        else:
            kept.append(entry)

    # 磁盘上限：按最旧优先淘汰（仍在豁免名单里的不参与）
    kept_bytes = sum(entry[2] for entry in kept)
    if cap_bytes > 0 and kept_bytes > cap_bytes:
        for entry in sorted(kept, key=lambda item: item[3]):
            if kept_bytes <= cap_bytes:
                break
            kept.remove(entry)
            to_delete.append(entry)
            kept_bytes -= entry[2]

    freed = sum(entry[2] for entry in to_delete)
    if not dry_run:
        for utterance, target, _size, _mtime in to_delete:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                logger.warning("删除音频失败：%s", target)
            utterance.audio_path = None
            utterance.status = "pending"
            utterance.duration_ms = None
            utterance.audio_bytes = 0
        await settings.set(session, "last_cleanup_at", moment.isoformat())
        await session.commit()

    result = {
        "dry_run": dry_run,
        "deleted_files": len(to_delete),
        "freed_bytes": freed,
        "kept_files": len(kept),
        "kept_bytes": kept_bytes,
        "skipped_current": skipped_current,
        "missing_files": missing,
    }
    if not dry_run:
        logger.info(
            "音频清理：删 %d 个（%.1f MB），保留 %d 个，跳过当前章 %d 个",
            len(to_delete),
            freed / 1024 / 1024,
            len(kept),
            skipped_current,
        )
    return result


async def handle_cleanup(session: AsyncSession, job: TaskJob) -> None:
    await report(session, job, progress=10, stage="scan", detail="扫描过期音频")
    result = await cleanup(session)
    await report(
        session,
        job,
        progress=95,
        stage="done",
        detail=f"删除 {result['deleted_files']} 个文件",
    )


def install() -> None:
    register(KIND_CLEANUP, handle_cleanup)
