"""朗读业务：分句落库、按需合成、音频缓存。

设计要点（docs/01 §8.1）：
- `utterances.idx` 是章内稳定序号，播放进度存它，不存毫秒。
- 音频**按需合成**并缓存：播放到哪句才合成哪句，避免打开一章就等十几秒。
- 合成失败只影响那一句，前端自动退到浏览器朗读。
- M5：每句用哪个音色由 `voice_profiles` 决定（手动 > 说话人绑定 > 旁白），
  合成与记账统一走 `services/tts/voices.py`。
"""

from __future__ import annotations

import logging
from pathlib import Path

from sqlalchemy import delete, select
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

    名字沿用 M2 的 `edge`，但现在它代表「服务端有声」（Edge 或任意 TTS 供应商）。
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


def cached_audio_path(utterance: Utterance, signature: str) -> Path | None:
    """这句在**当前音色指纹**下有可用音频才返回路径。

    `<idx>.mp3` 是旧实现留下的文件名，不知道是哪个音色合成的，一律视为失配。
    """
    if not utterance.audio_path:
        return None
    path = paths.data_dir() / utterance.audio_path
    if path.stem != _audio_stem(utterance, signature):
        return None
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


async def ensure_audio(
    session: AsyncSession,
    utterance: Utterance,
    *,
    profile: VoiceProfile | None = None,
) -> Path:
    """拿到这句在**当前音色**下的音频；没有就合成并缓存。失败抛 PROVIDER_UNAVAILABLE。

    为什么不能只看 `audio_path` 存不存在：音色换过以后，旧文件还是上一个音色合成的。
    之前只判断文件在不在，导致「旁白换成云端克隆音色，播放还是 Edge 男声」——
    音频缓存必须跟着音色作废，否则用户怎么切都听不到新声音。
    """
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
