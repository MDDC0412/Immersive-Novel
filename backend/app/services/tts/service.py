"""朗读业务：分句落库、按需合成、音频缓存。

设计要点（docs/01 §8.1）：
- `utterances.idx` 是章内稳定序号，播放进度存它，不存毫秒。
- 音频**按需合成**并缓存：播放到哪句才合成哪句，避免打开一章就等十几秒。
- 合成失败只影响那一句，前端自动退到浏览器朗读。
"""

from __future__ import annotations

import logging
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import paths
from app.core.errors import AppError, ErrorCode
from app.db.models import Chapter, Segment, Utterance
from app.services.tts import edge
from app.services.tts.split import split_chapter

logger = logging.getLogger("novel.tts")


def mode() -> str:
    """edge = 有真实音频；browser = 前端用 speechSynthesis 兜底。"""
    return "edge" if edge.available() else "browser"


async def list_utterances(session: AsyncSession, chapter_id: int) -> list[Utterance]:
    result = await session.scalars(
        select(Utterance).where(Utterance.chapter_id == chapter_id).order_by(Utterance.idx)
    )
    return list(result)


async def prepare_chapter(
    session: AsyncSession, chapter: Chapter, segments: list[Segment]
) -> list[Utterance]:
    """为该章建立句子行；已存在则直接复用（幂等）。"""
    existing = await list_utterances(session, chapter.id)
    if existing:
        return existing

    rows = split_chapter([(seg.idx, seg.text) for seg in segments])
    if not rows:
        raise AppError(ErrorCode.BAD_REQUEST, "这一章没有可朗读的正文", status_code=400)

    utterances = [
        Utterance(
            book_id=chapter.book_id,
            chapter_id=chapter.id,
            seg_idx=seg_idx,
            idx=idx,
            text=text,
            kind=kind,
            char_start=start,
            char_end=end,
            voice=edge.DEFAULT_VOICE,
            status="pending",
        )
        for idx, (seg_idx, text, start, end, kind) in enumerate(rows)
    ]
    session.add_all(utterances)
    await session.commit()
    return await list_utterances(session, chapter.id)


async def rebuild_chapter(session: AsyncSession, chapter: Chapter) -> None:
    """正文改动后重建句子（目前只有重建章节时会用到）。"""
    await session.execute(delete(Utterance).where(Utterance.chapter_id == chapter.id))
    await session.commit()


async def ensure_audio(session: AsyncSession, utterance: Utterance) -> Path:
    """拿到这句的音频；没有就合成并缓存。失败抛 PROVIDER_UNAVAILABLE。"""
    if utterance.audio_path:
        cached = paths.data_dir() / utterance.audio_path
        if cached.exists():
            return cached

    if not edge.available():
        raise AppError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            "服务端没有可用的 TTS，将使用浏览器朗读",
            detail="安装 edge-tts 或配置 TTS 供应商后可生成音频",
            retryable=False,
            status_code=503,
        )

    try:
        audio, duration_ms = await edge.synthesize(utterance.text, utterance.voice)
    except Exception as exc:  # 网络、服务变更、限流都可能
        utterance.status = "failed"
        await session.commit()
        raise AppError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            "TTS 合成失败，将使用浏览器朗读",
            detail=str(exc)[:200],
            retryable=True,
            status_code=503,
        ) from exc

    target_dir = paths.audio_dir() / str(utterance.book_id) / str(utterance.chapter_id)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{utterance.idx}.mp3"
    target.write_bytes(audio)

    utterance.audio_path = target.relative_to(paths.data_dir()).as_posix()
    utterance.duration_ms = duration_ms or _estimate_ms(utterance.text)
    utterance.status = "ready"
    await session.commit()
    return target


def _estimate_ms(text: str) -> int:
    """兜底时长：中文按每秒 5 字估。只用于进度条，不追求精确。"""
    return max(400, int(len(text) / 5 * 1000))
