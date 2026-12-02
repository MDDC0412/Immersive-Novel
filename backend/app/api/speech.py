"""朗读接口：章节朗读单元、按需合成音频、逐句纠正。"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.db.models import Entity, Provider, Utterance, VoiceProfile
from app.db.session import get_session
from app.schemas.speech import (
    ChapterSpeech,
    ChapterSpeechStats,
    SpeechPrefetchIn,
    SpeechPrefetchOut,
    UtteranceOut,
)
from app.schemas.voices import UtteranceUpdate
from app.services import library
from app.services.tts import prefetch as tts_prefetch
from app.services.tts import service as tts
from app.services.tts import voices as voice_service

router = APIRouter(prefix="/api", tags=["speech"])

_MEDIA = {"mp3": "audio/mpeg", "wav": "audio/wav", "m4a": "audio/mp4"}

# auto/cloud = 按配置的音色走（云端会计费）；edge = 强制免费 Edge；browser = 交给浏览器本地朗读
EngineOverride = Literal["auto", "browser", "edge", "cloud"]


async def _name_maps(session: AsyncSession, book_id: int) -> tuple[dict[int, str], dict[int, str]]:
    speaker_rows = await session.execute(
        select(Entity.id, Entity.canonical_name).where(Entity.book_id == book_id)
    )
    voice_rows = await session.execute(
        select(VoiceProfile.id, VoiceProfile.name).where(VoiceProfile.book_id == book_id)
    )
    return dict(speaker_rows.all()), dict(voice_rows.all())


async def _providers(session: AsyncSession) -> dict[int, Provider]:
    """一次把供应商查出来：每句都要算音色指纹，别在循环里逐条查。"""
    rows = await session.scalars(select(Provider))
    return {row.id: row for row in rows}


def _to_out(
    item: Utterance,
    speakers: dict[int, str],
    profile: VoiceProfile,
    *,
    mode: str,
    provider: Provider | None = None,
    override: str = "auto",
) -> UtteranceOut:
    if override == "browser":
        # 用户选择「降级为浏览器」：一律不走服务端，也不谈就绪
        return UtteranceOut(
            id=item.id,
            idx=item.idx,
            seg_idx=item.seg_idx,
            text=item.text,
            kind=item.kind,
            char_start=item.char_start,
            char_end=item.char_end,
            duration_ms=item.duration_ms,
            ready=False,
            audio_url=None,
            speaker_id=item.speaker_id,
            speaker_name=speakers.get(item.speaker_id or -1, ""),
            voice_profile_id=profile.id,
            voice_name="浏览器朗读",
            engine="browser",
            browser_voice=voice_service.browser_voice(profile),
        )

    if override == "edge":
        # 用户选择「降级为 Edge」：指纹换成免费 Edge，就绪与地址都按它算
        signature = voice_service.edge_fallback_signature()
        return UtteranceOut(
            id=item.id,
            idx=item.idx,
            seg_idx=item.seg_idx,
            text=item.text,
            kind=item.kind,
            char_start=item.char_start,
            char_end=item.char_end,
            duration_ms=item.duration_ms,
            ready=tts.cached_audio_path(item, signature) is not None,
            audio_url=(
                f"/api/utterances/{item.id}/audio?engine=edge&v={signature}" if item.id else None
            ),
            speaker_id=item.speaker_id,
            speaker_name=speakers.get(item.speaker_id or -1, ""),
            voice_profile_id=profile.id,
            voice_name="Edge 朗读",
            engine="edge",
            browser_voice="",
        )

    engine = (
        "browser"
        if voice_service.is_browser(profile)
        else ("provider" if profile.provider_id else "edge")
    )
    signature = voice_service.profile_signature(profile, provider)
    # `ready` 必须是「当前音色已经有音频」，不能只看 audio_path：
    # 换过音色以后旧文件还在，但那已经是上一个音色的声音了。
    ready = engine != "browser" and tts.cached_audio_path(item, signature) is not None
    # 浏览器音色只能由浏览器朗读，绝不给服务端按需合成地址。
    # 服务端音色即使还没合成，也要给地址，否则前端会退回系统默认女声。
    # `?v=` 是音色指纹：换音色后 URL 跟着变，绕过浏览器对旧音频的 HTTP 缓存。
    audio_url = (
        f"/api/utterances/{item.id}/audio?v={signature}"
        if item.id and mode == "edge" and engine != "browser"
        else None
    )
    return UtteranceOut(
        id=item.id,
        idx=item.idx,
        seg_idx=item.seg_idx,
        text=item.text,
        kind=item.kind,
        char_start=item.char_start,
        char_end=item.char_end,
        duration_ms=item.duration_ms,
        ready=ready,
        audio_url=audio_url,
        speaker_id=item.speaker_id,
        speaker_name=speakers.get(item.speaker_id or -1, ""),
        voice_profile_id=profile.id,
        voice_name=profile.name,
        engine=engine,
        browser_voice=voice_service.browser_voice(profile),
    )


async def _wrap(
    session: AsyncSession,
    book_id: int,
    chapter_id: int,
    items: list[Utterance],
    override: str = "auto",
) -> ChapterSpeech:
    speakers, _voices = await _name_maps(session, book_id)
    providers = await _providers(session)
    mode = await tts.mode(session)
    profiles = await voice_service.ensure_defaults(session, book_id)
    resolved = {
        item.id: await voice_service.resolve_for_utterance(session, item, profiles)
        for item in items
    }
    out = [
        _to_out(
            item,
            speakers,
            resolved[item.id],
            mode=mode,
            provider=providers.get(resolved[item.id].provider_id or -1),
            override=override,
        )
        for item in items
    ]
    # 待生成 = 当前模式下「还需要服务端合成」的句子（浏览器模式不需要，不算）
    pending = [u for u in out if not u.ready and u.engine != "browser"]
    # 章节级 mode 必须跟着覆盖走：前端多处按 mode 判断要不要去 /audio 取音频，
    # 若覆盖成 browser 了 mode 还写着 edge，就会「用浏览器音起头、两句话后转云端」。
    chapter_mode = mode
    if override == "browser":
        chapter_mode = "browser"
    elif override in ("edge", "cloud"):
        chapter_mode = "edge"
    first = resolved[items[0].id] if items else None
    return ChapterSpeech(
        chapter_id=chapter_id,
        # 章的 voice 只说「第一句实际用的音色」，不要拿 utterances.voice 的旧值
        mode=chapter_mode,
        voice=voice_service.effective_voice(first) if first is not None else "",
        utterances=out,
        pending_count=len(pending),
        pending_chars=sum(len(u.text) for u in pending),
    )


@router.get("/books/{book_id}/speech/stats", response_model=list[ChapterSpeechStats])
async def speech_stats(
    book_id: int, session: AsyncSession = Depends(get_session)
) -> list[ChapterSpeechStats]:
    """每章朗读就绪情况（当前音色已合成句数 / 总句数），目录用它加粗。"""
    await library.get_book(session, book_id)
    stats = await tts.audio_stats_by_chapter(session, book_id)
    return [
        ChapterSpeechStats(chapter_id=chapter_id, ready=ready, total=total)
        for chapter_id, (ready, total) in sorted(stats.items())
    ]


@router.post("/books/{book_id}/chapters/{idx}/speech", response_model=ChapterSpeech)
async def prepare_speech(
    book_id: int,
    idx: int,
    engine: EngineOverride = Query(
        default="auto", description="auto/cloud=按音色配置；edge=免费 Edge；browser=浏览器本地"
    ),
    session: AsyncSession = Depends(get_session),
) -> ChapterSpeech:
    """建立该章的句子表（幂等）。不在这里合成音频，避免开章就卡十几秒。"""
    chapter = await library.get_chapter(session, book_id, idx)
    segments = await library.get_segments(session, chapter.id)
    items = await tts.prepare_chapter(session, chapter, segments)
    return await _wrap(session, book_id, chapter.id, items, engine)


@router.get("/books/{book_id}/chapters/{idx}/speech", response_model=ChapterSpeech)
async def get_speech(
    book_id: int,
    idx: int,
    engine: EngineOverride = Query(default="auto"),
    session: AsyncSession = Depends(get_session),
) -> ChapterSpeech:
    chapter = await library.get_chapter(session, book_id, idx)
    items = await tts.list_utterances(session, chapter.id)
    return await _wrap(session, book_id, chapter.id, items, engine)


@router.get("/utterances/{utterance_id}/audio")
async def get_audio(
    utterance_id: int,
    engine: Literal["auto", "edge"] = Query(default="auto", description="edge = 免费 Edge 兜底"),
    session: AsyncSession = Depends(get_session),
) -> FileResponse:
    """按需合成并返回音频；同一句只会合成一次。

    `engine=edge` 是**免费降级**路径：不碰云端供应商、不计费。
    """
    item = await session.get(Utterance, utterance_id)
    if item is None:
        raise AppError(ErrorCode.NOT_FOUND, "这句话不存在", status_code=404)

    target = await tts.ensure_audio(session, item, engine=engine)
    media = _MEDIA.get(item.audio_format, "audio/mpeg")
    # URL 里带音色指纹，同一句换音色后地址就变了；因此这里的缓存可以放心长留
    return FileResponse(
        target,
        media_type=media,
        filename=f"{item.idx}.{item.audio_format}",
        headers={"Cache-Control": "private, max-age=604800"},
    )


@router.patch("/utterances/{utterance_id}", response_model=UtteranceOut)
async def patch_utterance(
    utterance_id: int,
    payload: UtteranceUpdate,
    session: AsyncSession = Depends(get_session),
) -> UtteranceOut:
    """手动纠正某句的说话人 / 音色；改完这句的缓存音频会作废，下次播放重合成。"""
    item = await session.get(Utterance, utterance_id)
    if item is None:
        raise AppError(ErrorCode.NOT_FOUND, "这句话不存在。", status_code=404)
    fields = payload.model_dump(exclude_unset=True)
    if not fields:
        raise AppError(ErrorCode.BAD_REQUEST, "没有要改的字段。", status_code=400)

    await tts.correct_utterance(session, item, fields=fields)
    speakers, _voices = await _name_maps(session, item.book_id)
    providers = await _providers(session)
    profiles = await voice_service.ensure_defaults(session, item.book_id)
    profile = await voice_service.resolve_for_utterance(session, item, profiles)
    return _to_out(
        item,
        speakers,
        profile,
        mode=await tts.mode(session),
        provider=providers.get(profile.provider_id or -1),
    )


@router.post("/books/{book_id}/speech/prefetch", response_model=SpeechPrefetchOut)
async def prefetch_speech(
    book_id: int,
    payload: SpeechPrefetchIn,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> SpeechPrefetchOut:
    """按范围把整章朗读任务排进队列。

    超过 5 章必须带 `risk_ack="我已知晓风险"`，否则 409：前端强确认只是第一道，
    后端也得挡住直接调接口的误操作。
    """
    queue = getattr(request.app.state, "jobs", None)
    if queue is None:
        raise AppError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            "任务队列还没启动，稍后再试。",
            status_code=503,
        )
    result = await tts_prefetch.prefetch(
        session,
        queue,
        book_id,
        scope=payload.scope,
        next_n=payload.next_n,
        chapter_from=payload.chapter_from,
        chapter_to=payload.chapter_to,
        risk_ack=payload.risk_ack,
        concurrency=payload.concurrency,
    )
    return SpeechPrefetchOut(**result)
