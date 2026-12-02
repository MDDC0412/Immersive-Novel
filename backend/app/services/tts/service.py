"""朗读业务：分句落库、按需合成、音频缓存。

设计要点（docs/01 §8.1）：
- `utterances.idx` 是章内稳定序号，播放进度存它，不存毫秒。
- 音频**按需合成**并缓存：播放到哪句才合成哪句，避免打开一章就等十几秒。
- 合成失败只影响那一句，前端自动退到浏览器朗读。
- 每句用哪个音色由 `voice_profiles` 决定（手动 > 说话人绑定 > 旁白），
  合成与记账统一走 `services/tts/voices.py`。
"""

from __future__ import annotations

import logging
from pathlib import Path

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import paths
from app.core.errors import AppError, ErrorCode
from app.db.models import Chapter, Entity, Segment, Utterance, VoiceProfile
from app.services import providers as provider_service
from app.services.tts import edge, voices
from app.services.tts.split import split_chapter

logger = logging.getLogger("novel.tts")


async def mode(session: AsyncSession) -> str:
    """edge = 服务端能出音频；browser = 前端用 speechSynthesis 兜底。

    名字沿用 `edge`，但它现在代表「服务端有声」（Edge 或任意 TTS 供应商）。
    """
    if edge.available():
        return "edge"
    if await provider_service.default_provider(session, "tts") is not None:
        return "edge"
    return "browser"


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

    split_rows = split_chapter([(seg.idx, seg.text) for seg in segments])
    if not split_rows:
        raise AppError(ErrorCode.BAD_REQUEST, "这一章没有可朗读的正文", status_code=400)

    rows = [
        {
            "seg_idx": seg_idx,
            "text": text,
            "char_start": start,
            "char_end": end,
            "kind": kind,
            "speaker_id": None,
        }
        for seg_idx, text, start, end, kind in split_rows
    ]

    # 说话人识别是尽力而为：识别不到也不影响朗读，用户可以逐句改
    names = await voices.entity_names(session, chapter.book_id)
    pattern = voices._build_name_pattern(list(names))
    for index, row in enumerate(rows):
        row["speaker_id"] = voices.detect_speaker(rows, index, pattern, names)

    utterances = [
        Utterance(
            book_id=chapter.book_id,
            chapter_id=chapter.id,
            seg_idx=row["seg_idx"],
            idx=idx,
            text=row["text"],
            kind=row["kind"],
            char_start=row["char_start"],
            char_end=row["char_end"],
            speaker_id=row["speaker_id"],
            voice=edge.DEFAULT_VOICE,
            status="pending",
        )
        for idx, row in enumerate(rows)
    ]
    session.add_all(utterances)
    await session.commit()
    return await list_utterances(session, chapter.id)


async def rebuild_chapter(session: AsyncSession, chapter: Chapter) -> None:
    """正文改动后重建句子（目前只有重建章节时会用到）。"""
    await session.execute(delete(Utterance).where(Utterance.chapter_id == chapter.id))
    await session.commit()


def _chapter_audio_dir(utterance: Utterance) -> Path:
    return paths.audio_dir() / str(utterance.book_id) / str(utterance.chapter_id)


def _audio_stem(utterance: Utterance, signature: str) -> str:
    """音频文件主名：`<idx>-<音色指纹>`，指纹让「换音色」自动等于「缓存失效」。"""
    return f"{utterance.idx}-{signature}"


def audio_is_current(utterance: Utterance, signature: str) -> bool:
    """这句的音频是不是**当前音色**合成的。

    只比文件名里的指纹，不碰磁盘——目录加粗、批量统计这类场景调用得很频繁，
    每次都 stat 一遍文件会很慢。真实取音频时再用 `cached_audio_path` 验存在性。
    """
    if not utterance.audio_path:
        return False
    return Path(utterance.audio_path).stem == _audio_stem(utterance, signature)


def cached_audio_path(utterance: Utterance, signature: str) -> Path | None:
    """这句在**当前音色指纹**下有可用音频才返回路径。

    `<idx>.mp3` 是旧实现留下的文件名，不知道是哪个音色合成的，一律视为失配。
    """
    if not audio_is_current(utterance, signature):
        return None
    path = paths.data_dir() / (utterance.audio_path or "")
    return path if path.exists() else None


def _drop_audio_files(utterance: Utterance, keep: Path | None = None) -> None:
    """删掉这句在磁盘上的所有音频变体（旧命名与其它音色指纹都算）。"""
    directory = _chapter_audio_dir(utterance)
    if not directory.exists():
        return
    prefix = f"{utterance.idx}-"
    for candidate in directory.glob(f"{utterance.idx}*"):
        if keep is not None and candidate == keep:
            continue
        if candidate.stem == str(utterance.idx) or candidate.stem.startswith(prefix):
            candidate.unlink(missing_ok=True)


async def ensure_edge_audio(session: AsyncSession, utterance: Utterance) -> Path:
    """强制用内置 Edge 音色合成这一句 —— 云端 TTS 的**免费降级**路径。

    不走 `voice_profiles`、不计费：用户明确选择「降级」时，不该再碰供应商。
    """
    signature = voices.edge_fallback_signature()
    cached = cached_audio_path(utterance, signature)
    if cached is not None:
        return cached
    if not edge.available():
        raise AppError(
            ErrorCode.CAPABILITY_MISSING,
            "服务端没有可用的 Edge 音色，请改用浏览器朗读。",
            detail="安装 edge-tts 后可免费合成",
            retryable=False,
        )
    _drop_audio(utterance)
    audio, duration = await edge.synthesize(utterance.text, edge.DEFAULT_VOICE)
    target_dir = _chapter_audio_dir(utterance)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{_audio_stem(utterance, signature)}.mp3"
    target.write_bytes(audio)
    _drop_audio_files(utterance, keep=target)
    utterance.audio_path = paths.rel_to_data(target)
    utterance.audio_format = "mp3"
    utterance.audio_bytes = len(audio)
    utterance.duration_ms = duration or voices.edge_estimate(len(utterance.text))
    utterance.voice = edge.DEFAULT_VOICE
    utterance.status = "ready"
    await session.commit()
    return target


async def ensure_audio(
    session: AsyncSession,
    utterance: Utterance,
    *,
    profile: VoiceProfile | None = None,
    engine: str = "auto",
) -> Path:
    """拿到这句在**当前音色**下的音频；没有就合成并缓存。失败抛 PROVIDER_UNAVAILABLE。

    为什么不能只看 `audio_path` 存不存在：音色换过以后，旧文件还是上一个音色合成的。
    之前只判断文件在不在，导致「旁白换成云端克隆音色，播放还是 Edge 男声」——
    音频缓存必须跟着音色作废，否则用户怎么切都听不到新声音。
    """
    if engine == "edge":
        return await ensure_edge_audio(session, utterance)
    if profile is None:
        profile = await voices.resolve_for_utterance(session, utterance)
    if voices.is_browser(profile):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "这句用的是浏览器本机音色，不需要服务端合成。",
            retryable=False,
            status_code=400,
        )

    provider = await voices.provider_of(session, profile)
    signature = voices.profile_signature(profile, provider)
    cached = cached_audio_path(utterance, signature)
    if cached is not None:
        return cached

    # 指纹不匹配 = 旧音频是别的音色/模型/语速合成的：先作废，再去请求
    _drop_audio(utterance)
    try:
        result = await voices.synthesize(
            session,
            profile=profile,
            text=utterance.text,
            book_id=utterance.book_id,
            action="tts",
            ref_type="utterance",
            ref_id=utterance.id,
        )
    except AppError:
        utterance.status = "failed"
        await session.commit()
        raise

    target_dir = _chapter_audio_dir(utterance)
    target_dir.mkdir(parents=True, exist_ok=True)
    extension = voices.media_extension(result.content_type)
    target = target_dir / f"{_audio_stem(utterance, signature)}{extension}"
    target.write_bytes(result.audio)
    # 换音色后扩展名可能从 mp3 变 wav：把同 idx 的其它文件删掉，别留两份
    _drop_audio_files(utterance, keep=target)

    utterance.audio_path = paths.rel_to_data(target)
    utterance.audio_format = extension.lstrip(".")
    utterance.audio_bytes = len(result.audio)
    utterance.duration_ms = result.duration_ms
    # 不把「自动解析出的音色」写成强制绑定：换默认旁白后，老句子要能跟着换
    if utterance.voice_manual:
        utterance.voice_profile_id = profile.id
    utterance.voice = voices.effective_voice(profile)
    utterance.status = "ready"
    await session.commit()
    return target


async def audio_stats_by_chapter(session: AsyncSession, book_id: int) -> dict[int, tuple[int, int]]:
    """每章「当前音色已就绪句数 / 总句数」，供目录加粗与预生成判定。

    只对**已经有音频文件**的句子算指纹，成本与预生成量成正比，不是与全书句数成正比。
    """
    totals = {
        int(chapter_id): int(count)
        for chapter_id, count in (
            await session.execute(
                select(Utterance.chapter_id, func.count())
                .where(Utterance.book_id == book_id)
                .group_by(Utterance.chapter_id)
            )
        ).all()
    }
    ready = {chapter_id: 0 for chapter_id in totals}
    rows = await session.scalars(
        select(Utterance).where(Utterance.book_id == book_id, Utterance.audio_path.is_not(None))
    )
    profiles = await voices.ensure_defaults(session, book_id)
    providers: dict[int, object] = {}
    for item in rows:
        profile = await voices.resolve_for_utterance(session, item, profiles)
        if voices.is_browser(profile):
            continue
        key = profile.provider_id or 0
        if key not in providers:
            providers[key] = await voices.provider_of(session, profile)
        signature = voices.profile_signature(profile, providers[key])  # type: ignore[arg-type]
        if audio_is_current(item, signature):
            ready[item.chapter_id] = ready.get(item.chapter_id, 0) + 1
    return {chapter_id: (ready[chapter_id], total) for chapter_id, total in totals.items()}


async def chapter_needs_audio(session: AsyncSession, chapter: Chapter) -> bool:
    """这一章在当前音色下还有没有句子缺音频（含旧音色留下的缓存）。"""
    items = await list_utterances(session, chapter.id)
    if not items:
        return True  # 句子表还没建，预生成要先建表
    profiles = await voices.ensure_defaults(session, chapter.book_id)
    providers: dict[int, object] = {}
    for item in items:
        profile = await voices.resolve_for_utterance(session, item, profiles)
        if voices.is_browser(profile):
            continue
        key = profile.provider_id or 0
        if key not in providers:
            providers[key] = await voices.provider_of(session, profile)
        signature = voices.profile_signature(profile, providers[key])  # type: ignore[arg-type]
        if not audio_is_current(item, signature):
            return True
    return False


async def correct_utterance(
    session: AsyncSession,
    utterance: Utterance,
    *,
    fields: dict,
) -> Utterance:
    """逐句纠正说话人 / 音色。改完把这句已合成的音频删掉，下次播放重新合成。

    `fields` 用 `model_dump(exclude_unset=True)` 的语义：键存在就改，值为 None 就清空。
    """
    changed = False
    if "voice_profile_id" in fields:
        profile_id = fields["voice_profile_id"]
        if profile_id is None:
            utterance.voice_profile_id = None
            utterance.voice_manual = False
        else:
            profile = await session.get(VoiceProfile, profile_id)
            if profile is None or profile.book_id != utterance.book_id:
                raise AppError(ErrorCode.BAD_REQUEST, "这个音色不属于这本书。", status_code=400)
            utterance.voice_profile_id = profile.id
            utterance.voice_manual = True
            utterance.voice = profile.voice_id
        changed = True

    if "speaker_id" in fields:
        speaker_id = fields["speaker_id"]
        if speaker_id is not None:
            entity = await session.get(Entity, speaker_id)
            if entity is None or entity.book_id != utterance.book_id:
                raise AppError(ErrorCode.BAD_REQUEST, "这个角色不属于这本书。", status_code=400)
        utterance.speaker_id = speaker_id or None
        # 改说话人后旧的手动音色绑定不再成立，交回「说话人绑定/默认旁白」解析
        if "voice_profile_id" not in fields:
            utterance.voice_profile_id = None
            utterance.voice_manual = False
        changed = True

    if changed:
        _drop_audio(utterance)
    await session.commit()
    await session.refresh(utterance)
    return utterance


def _drop_audio(utterance: Utterance) -> None:
    """作废这句的音频：磁盘文件与数据库字段一起清，避免「文件没了路径还在」。"""
    _drop_audio_files(utterance)
    utterance.audio_path = None
    utterance.audio_format = "mp3"
    utterance.audio_bytes = 0
    utterance.duration_ms = None
    utterance.status = "pending"
