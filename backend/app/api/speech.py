"""朗读接口：章节朗读单元、按需合成音频。"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.db.models import Utterance
from app.db.session import get_session
from app.schemas.speech import ChapterSpeech, UtteranceOut
from app.services import library
from app.services.tts import service as tts

router = APIRouter(prefix="/api", tags=["speech"])


def _to_out(item: Utterance) -> UtteranceOut:
    return UtteranceOut(
        id=item.id,
        idx=item.idx,
        seg_idx=item.seg_idx,
        text=item.text,
        kind=item.kind,
        char_start=item.char_start,
        char_end=item.char_end,
        duration_ms=item.duration_ms,
        ready=bool(item.audio_path),
        audio_url=f"/api/utterances/{item.id}/audio" if item.audio_path else None,
    )


def _wrap(chapter_id: int, items: list[Utterance]) -> ChapterSpeech:
    voice = items[0].voice if items else ""
    return ChapterSpeech(
        chapter_id=chapter_id,
        mode=tts.mode(),
        voice=voice,
        utterances=[_to_out(item) for item in items],
    )


@router.post("/books/{book_id}/chapters/{idx}/speech", response_model=ChapterSpeech)
async def prepare_speech(
    book_id: int, idx: int, session: AsyncSession = Depends(get_session)
) -> ChapterSpeech:
    """建立该章的句子表（幂等）。不在这里合成音频，避免开章就卡十几秒。"""
    chapter = await library.get_chapter(session, book_id, idx)
    segments = await library.get_segments(session, chapter.id)
    items = await tts.prepare_chapter(session, chapter, segments)
    return _wrap(chapter.id, items)


@router.get("/books/{book_id}/chapters/{idx}/speech", response_model=ChapterSpeech)
async def get_speech(
    book_id: int, idx: int, session: AsyncSession = Depends(get_session)
) -> ChapterSpeech:
    chapter = await library.get_chapter(session, book_id, idx)
    items = await tts.list_utterances(session, chapter.id)
    return _wrap(chapter.id, items)


@router.get("/utterances/{utterance_id}/audio")
async def get_audio(
    utterance_id: int, session: AsyncSession = Depends(get_session)
) -> FileResponse:
    """按需合成并返回音频；同一句只会合成一次。"""
    item = await session.get(Utterance, utterance_id)
    if item is None:
        raise AppError(ErrorCode.NOT_FOUND, "这句话不存在", status_code=404)

    target = await tts.ensure_audio(session, item)
    return FileResponse(target, media_type="audio/mpeg", filename=f"{item.idx}.mp3")
