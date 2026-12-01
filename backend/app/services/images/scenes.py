"""场景行：把 `chapter_summaries.scenes_json` 落成可编辑、可排队、可配图的场景。

M3 已经让 LLM 在摘要里产出场景（`para_range / beat / visual_prompt`），M4 不再重新切分，
只做「落地 + 回填 + 增量同步」：新章摘要跑完调 `sync_chapter`，老数据在启动时跑一遍
`sync_all`（迁移 0006 只建表，回填放在这里，才能被测试直接验证）。
"""

from __future__ import annotations

import json
import logging

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Chapter, ChapterSummary, Scene

logger = logging.getLogger("novel.images")

# 场景的段落区间来自模型输出，越界或负数一律夹到合法范围
_MAX_SEG = 100_000


def _as_int(value: object, default: int = 0) -> int:
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return max(0, min(_MAX_SEG, number))


def parse_scenes(raw: str | None) -> list[dict[str, object]]:
    """把 scenes_json 解成安全的结构；坏 JSON 返回空列表，不让阅读器跟着崩。"""
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    result: list[dict[str, object]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        para = item.get("para_range")
        start = end = 0
        if isinstance(para, (list, tuple)) and para:
            start = _as_int(para[0])
            end = _as_int(para[1]) if len(para) > 1 else start
        if end < start:
            start, end = end, start
        beat = str(item.get("beat") or "").strip()
        prompt = str(item.get("visual_prompt") or item.get("prompt") or "").strip()
        if not beat and not prompt:
            continue
        result.append({"seg_start": start, "seg_end": end, "beat": beat, "prompt": prompt})
    return result


async def sync_chapter(session: AsyncSession, chapter_id: int) -> int:
    """按最新摘要同步该章的场景行；返回新增条数。

    已存在的场景只更新文案与区间，**保留已生成的图**——重跑摘要不该把画过的图全废掉。
    模型这次少给了场景，多出来的尾部行删掉（对应的图片记录随外键级联消失）。
    """
    summary = await session.get(ChapterSummary, chapter_id)
    if summary is None:
        return 0
    drafts = parse_scenes(summary.scenes_json)

    existing = {
        scene.idx: scene
        for scene in await session.scalars(select(Scene).where(Scene.chapter_id == chapter_id))
    }
    added = 0
    for idx, draft in enumerate(drafts):
        scene = existing.pop(idx, None)
        if scene is None:
            session.add(
                Scene(
                    book_id=summary.book_id,
                    chapter_id=chapter_id,
                    idx=idx,
                    seg_start=int(draft["seg_start"]),  # type: ignore[arg-type]
                    seg_end=int(draft["seg_end"]),  # type: ignore[arg-type]
                    beat=str(draft["beat"]),
                    prompt=str(draft["prompt"]),
                )
            )
            added += 1
            continue
        scene.seg_start = int(draft["seg_start"])  # type: ignore[arg-type]
        scene.seg_end = int(draft["seg_end"])  # type: ignore[arg-type]
        scene.beat = str(draft["beat"])
        scene.prompt = str(draft["prompt"])

    if existing:
        await session.execute(delete(Scene).where(Scene.id.in_([s.id for s in existing.values()])))

    await session.commit()
    return added


async def sync_book(session: AsyncSession, book_id: int) -> int:
    """一本书全量同步（幂等）。"""
    chapters = await session.scalars(
        select(Chapter.id)
        .join(ChapterSummary, ChapterSummary.chapter_id == Chapter.id)
        .where(Chapter.book_id == book_id)
    )
    added = 0
    for chapter_id in chapters:
        added += await sync_chapter(session, chapter_id)
    return added


async def sync_all(session: AsyncSession) -> int:
    """启动时调用一次：把 M3 已经攒下的 scenes_json 全部回填（现有 66 条）。"""
    book_ids = await session.scalars(select(ChapterSummary.book_id).distinct())
    added = 0
    for book_id in book_ids:
        added += await sync_book(session, book_id)
    if added:
        logger.info("场景回填：新增 %d 条", added)
    return added


async def list_for_chapter(session: AsyncSession, chapter_id: int) -> list[Scene]:
    return list(
        await session.scalars(
            select(Scene).where(Scene.chapter_id == chapter_id).order_by(Scene.idx)
        )
    )


async def get_scene(session: AsyncSession, scene_id: int) -> Scene | None:
    return await session.get(Scene, scene_id)


async def stats(session: AsyncSession, book_id: int) -> dict[str, int]:
    """书的插图进度：按状态计数，前端据此画进度条。"""
    rows = await session.execute(
        select(Scene.image_status, Scene.id).where(Scene.book_id == book_id)
    )
    counts: dict[str, int] = {
        "total": 0,
        "pending": 0,
        "queued": 0,
        "generating": 0,
        "ready": 0,
        "failed": 0,
    }
    for status, _ in rows:
        counts["total"] += 1
        if status in counts:
            counts[status] += 1
    return counts
