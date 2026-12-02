"""场景行：把 `chapter_summaries.scenes_json` 落成可编辑、可排队、可配图的场景。

LLM 已经在摘要里产出场景（`para_range / beat / visual_prompt`），这里不再重新切分，
只做「落地 + 回填 + 增量同步」：新章摘要跑完调 `sync_chapter`，老数据在启动时跑一遍
`sync_all`（迁移 0006 只建表，回填放在这里，才能被测试直接验证）。
"""

from __future__ import annotations

import json
import logging

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Chapter, ChapterSummary, Scene, Segment

logger = logging.getLogger("novel.images")

# 场景的段落区间来自模型输出，越界或负数一律夹到合法范围
_MAX_SEG = 100_000

# 这两种摘要行**本来就不产出场景**（轻量版只写梗概、导入只写梗概）。
# 它们的空 `scenes_json` 表示「这次没生成」，不是「把场景清空」——
# 混为一谈会把规则切出来的场景连同已画好的图一起删掉。
# `indexer._repair_missing_scenes` 也用这一份，别在两处各写一遍。
SCENELESS_PROMPT_KEYS = ("chapter_summary_lite", "imported")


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

    没有摘要的章（用户没跑摘要 / 摘要失败 / 只索引了前几章）退化为**规则切场景**：
    按段落切成 2–3 幕，给一个通用的英文画面提示词。这是需求 §3.11 的降级路径，
    否则一本 1200 章的书只有做过摘要的几章能配图，体验会非常割裂。
    """
    summary = await session.get(ChapterSummary, chapter_id)
    if summary is None:
        return await _sync_fallback(session, chapter_id)
    drafts = parse_scenes(summary.scenes_json)

    # 轻量摘要 / 只导入梗概：没有场景是正常的，不是「清空」。原样保留已有场景行，
    # 否则下一次场景列表或预生成会把规则场景与已出图一起删掉。
    if not drafts and summary.prompt_key in SCENELESS_PROMPT_KEYS:
        # 场景列表与预生成都会调到这里，用 debug 免得刷屏；这里只有 chapter_id，别当成章号打印
        logger.debug(
            "chapter_id=%s：摘要不产出场景（%s），保留现有场景行",
            chapter_id,
            summary.prompt_key,
        )
        return 0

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


FALLBACK_MIN_CHARS = 500
FALLBACK_PROMPT = (
    "Chinese fantasy novel illustration, cinematic atmosphere, ink-wash and mist, "
    "dramatic lighting, detailed environment, no text, no watermark"
)


def _fallback_buckets(segments: list[Segment]) -> list[list[Segment]]:
    """按字符数把段落均分成 2–3 组，尽量不在一句话中间断开。"""
    usable = [segment for segment in segments if segment.text.strip()]
    if len(usable) < 2:
        return []
    groups = 3 if len(usable) >= 6 else 2
    total = sum(len(segment.text) for segment in usable)
    target = total / groups
    buckets: list[list[Segment]] = []
    current: list[Segment] = []
    used = 0
    for segment in usable:
        current.append(segment)
        used += len(segment.text)
        if used >= target and len(buckets) < groups - 1:
            buckets.append(current)
            current = []
            used = 0
    if current:
        buckets.append(current)
    return buckets


async def _sync_fallback(session: AsyncSession, chapter_id: int) -> int:
    """没有摘要时的规则切场景（降级路径，不花钱）。"""
    existing = await session.scalar(select(Scene.id).where(Scene.chapter_id == chapter_id).limit(1))
    if existing is not None:
        return 0
    chapter = await session.get(Chapter, chapter_id)
    if chapter is None:
        return 0
    segments = list(
        await session.scalars(
            select(Segment).where(Segment.chapter_id == chapter_id).order_by(Segment.idx)
        )
    )
    total = sum(len(segment.text) for segment in segments)
    if max(chapter.char_count or 0, total) < FALLBACK_MIN_CHARS:
        return 0
    buckets = _fallback_buckets(segments)
    for idx, bucket in enumerate(buckets):
        beat = " ".join(bucket[0].text.split())[:80]
        session.add(
            Scene(
                book_id=chapter.book_id,
                chapter_id=chapter.id,
                idx=idx,
                seg_start=bucket[0].idx,
                seg_end=bucket[-1].idx,
                beat=beat,
                prompt=FALLBACK_PROMPT,
                style="rule",
            )
        )
    if not buckets:
        return 0
    await session.commit()
    logger.info("第 %s 章没有摘要，按段落规则切出 %d 幕", chapter.idx, len(buckets))
    return len(buckets)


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
    """启动时调用一次：把此前已经攒下的 scenes_json 全部回填（现有 66 条）。"""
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
