"""音色档案：不限数量、用户自定义命名、可绑定角色、可克隆。

为什么不用固定 7 槽（2026-12-01 拍板）：槽位是「实现约束」而不是「产品概念」——
用户想叫「旁白 / 男主 / 女主」还是「老道士 / 小师妹」都行，数量也不该被代码钉死。

绑定关系只存一份：`voice_profiles.entity_id`。角色卡界面读写它，避免两个方向各存一份
然后不同步。
"""

from __future__ import annotations

import hashlib
import logging
import mimetypes
import re
import secrets
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import paths
from app.core.errors import AppError, ErrorCode
from app.db.models import Book, Entity, EntityAlias, Provider, Utterance, VoiceProfile
from app.providers import tts as tts_provider
from app.providers.base import ProviderSpec
from app.services import budget, usage
from app.services import providers as provider_service
from app.services.tts import edge

logger = logging.getLogger("novel.tts.voices")

# Edge 内置音色（免费兜底）。名字只是给界面看的，值是 edge-tts 的 voice id。
EDGE_VOICES: tuple[tuple[str, str], ...] = (
    ("zh-CN-YunxiNeural", "云希 · 青年男声"),
    ("zh-CN-YunjianNeural", "云健 · 浑厚男声"),
    ("zh-CN-YunyangNeural", "云扬 · 播音男声"),
    ("zh-CN-XiaoxiaoNeural", "晓晓 · 温柔女声"),
    ("zh-CN-XiaoyiNeural", "晓伊 · 少女女声"),
    ("zh-CN-liaoning-XiaobeiNeural", "小北 · 东北女声"),
    ("zh-CN-shaanxi-XiaoniNeural", "晓妮 · 陕西女声"),
    # 粤语：浏览器不一定暴露，但服务端 Edge 可用，列表里给一对
    ("zh-HK-WanLungNeural", "雲龍 · 粤语男声"),
    ("zh-HK-HiuMaanNeural", "曉曼 · 粤语女声"),
)
EDGE_VOICE_IDS = {voice_id for voice_id, _ in EDGE_VOICES}

# 克隆样本限制：太短学不出音色，太大没必要
MAX_CLONE_BYTES = 10 * 1024 * 1024
CLONE_MIME = {
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
}

# 试听默认文案（20 字上下，按字符计费时几乎可以忽略）
PREVIEW_TEXT = "你好，我是旁白。这是一段试听，用来确认音色。"


@dataclass(slots=True)
class SynthOut:
    audio: bytes
    content_type: str
    duration_ms: int
    chars: int
    estimated: bool
    provider: Provider | None
    cost: float = 0.0


# 浏览器本机音色的前缀：voice_id 存 `browser:<voiceURI>`。
# 走前缀而不是加一列，是因为它本质仍是「provider_id 为空的本机音色」，
# 只是合成发生在浏览器，服务端只负责把「用哪个音色」传递下去。
BROWSER_PREFIX = "browser:"


def is_browser(profile: VoiceProfile) -> bool:
    return profile.voice_id.startswith(BROWSER_PREFIX)


def browser_voice(profile: VoiceProfile) -> str:
    return profile.voice_id[len(BROWSER_PREFIX) :] if is_browser(profile) else ""


def _edge_spec_voice(profile: VoiceProfile) -> str:
    """provider 为空时走 Edge；voice_id 不是 Edge 音色就退回默认，避免把云音色名传给 Edge。"""
    if profile.voice_id in EDGE_VOICE_IDS:
        return profile.voice_id
    return edge.DEFAULT_VOICE


def effective_voice(profile: VoiceProfile) -> str:
    """这句最终会用的音色 ID（Edge 音色 / 供应商音色 / 浏览器 voiceURI）。"""
    if is_browser(profile):
        return browser_voice(profile)
    if profile.provider_id is None:
        return _edge_spec_voice(profile)
    return profile.voice_id


def profile_signature(profile: VoiceProfile, provider: Provider | None = None) -> str:
    """音频缓存指纹：换了音色 / 供应商 / 模型 / 语速音调，旧音频就作废。

    指纹写进音频文件名（`<idx>-<sig>.mp3`），所以**不需要给 utterances 加列**：
    旧文件（`<idx>.mp3`，没有指纹）天然视为失配，下次播放会重新合成。
    Edge 的语速/音调/音量目前不参与合成，因此不进指纹，否则调了也没用却白花合成次数。
    """
    if is_browser(profile):
        return "browser"
    if profile.provider_id is None:
        raw = f"edge|{_edge_spec_voice(profile)}"
    else:
        raw = "|".join(
            (
                f"provider:{profile.provider_id}",
                provider.base_url if provider is not None else "",
                provider.model if provider is not None else "",
                profile.target_model or "",
                profile.voice_id,
                f"{profile.speed:.3f}",
                f"{profile.pitch:.2f}",
                f"{profile.volume:.2f}",
            )
        )
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def edge_fallback_signature() -> str:
    """强制走免费 Edge 兜底时的音频指纹（默认 Edge 旁白，与 `profile_signature` 同算法）。"""
    return hashlib.sha1(f"edge|{edge.DEFAULT_VOICE}".encode()).hexdigest()[:12]


async def list_profiles(session: AsyncSession, book_id: int) -> list[VoiceProfile]:
    rows = await session.scalars(
        select(VoiceProfile)
        .where(VoiceProfile.book_id == book_id)
        .order_by(VoiceProfile.sort, VoiceProfile.id)
    )
    return list(rows)


async def ensure_defaults(session: AsyncSession, book_id: int) -> list[VoiceProfile]:
    """每本书至少有一个旁白档案；第一次打开音色页时自动建。"""
    profiles = await list_profiles(session, book_id)
    if profiles:
        return profiles
    narrator = VoiceProfile(
        book_id=book_id,
        name="旁白",
        role="narrator",
        voice_id=edge.DEFAULT_VOICE,
        is_default=True,
        sort=0,
    )
    session.add(narrator)
    await session.commit()
    await session.refresh(narrator)
    return [narrator]


async def get_profile(session: AsyncSession, voice_id: int) -> VoiceProfile:
    profile = await session.get(VoiceProfile, voice_id)
    if profile is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个音色。", status_code=404)
    return profile


async def custom_count(session: AsyncSession, book_id: int) -> int:
    """「自定义音色」= 不是 Edge 内置的（有供应商）。超过 3 个由前端弹提醒。"""
    rows = await session.scalars(
        select(VoiceProfile.id).where(
            VoiceProfile.book_id == book_id, VoiceProfile.provider_id.is_not(None)
        )
    )
    return len(list(rows))


async def _validate_binding(
    session: AsyncSession, book_id: int, entity_id: int | None, provider_id: int | None
) -> None:
    if entity_id is not None:
        entity = await session.get(Entity, entity_id)
        if entity is None or entity.book_id != book_id:
            raise AppError(ErrorCode.BAD_REQUEST, "这个角色不属于这本书。", status_code=400)
    if provider_id is not None:
        provider = await session.get(Provider, provider_id)
        if provider is None or provider.kind != "tts":
            raise AppError(ErrorCode.BAD_REQUEST, "音色只能绑定 TTS 供应商。", status_code=400)


async def create_profile(
    session: AsyncSession,
    book_id: int,
    *,
    name: str,
    role: str = "character",
    entity_id: int | None = None,
    provider_id: int | None = None,
    voice_id: str = "",
    target_model: str = "",
    speed: float = 1.0,
    pitch: float = 0.0,
    volume: float = 1.0,
) -> VoiceProfile:
    book = await session.get(Book, book_id)
    if book is None:
        raise AppError(ErrorCode.NOT_FOUND, "这本书不存在。", status_code=404)
    name = name.strip()
    if not name:
        raise AppError(ErrorCode.BAD_REQUEST, "音色名字不能为空。", status_code=400)
    await _validate_binding(session, book_id, entity_id, provider_id)

    if voice_id.startswith(BROWSER_PREFIX):
        # 浏览器音色只能走 provider_id 为空的本机路径
        provider_id = None
        if len(voice_id) <= len(BROWSER_PREFIX):
            raise AppError(ErrorCode.BAD_REQUEST, "浏览器音色不能为空。", status_code=400)
    elif provider_id is None and voice_id and voice_id not in EDGE_VOICE_IDS:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "Edge 音色只能从内置列表里选；要用云端音色请先选一个 TTS 供应商。",
            status_code=400,
        )

    # 一个角色只绑一个音色：新绑定把旧的解绑，避免同一个人两种声音
    if entity_id is not None:
        for other in await list_profiles(session, book_id):
            if other.entity_id == entity_id:
                other.entity_id = None

    profile = VoiceProfile(
        book_id=book_id,
        name=name,
        role=role,
        entity_id=entity_id,
        provider_id=provider_id,
        voice_id=voice_id or (edge.DEFAULT_VOICE if provider_id is None else ""),
        target_model=target_model.strip(),
        speed=max(0.5, min(2.0, speed)),
        pitch=pitch,
        volume=volume,
        sort=len(await list_profiles(session, book_id)),
    )
    session.add(profile)
    await session.commit()
    await session.refresh(profile)
    return profile


async def update_profile(
    session: AsyncSession, profile: VoiceProfile, fields: dict
) -> VoiceProfile:
    book_id = profile.book_id
    if "name" in fields and fields["name"] is not None:
        name = str(fields["name"]).strip()
        if not name:
            raise AppError(ErrorCode.BAD_REQUEST, "音色名字不能为空。", status_code=400)
        profile.name = name[:64]
    if "role" in fields and fields["role"] is not None:
        profile.role = str(fields["role"])
    if "entity_id" in fields:
        await _validate_binding(session, book_id, fields["entity_id"], None)
        if fields["entity_id"] is not None:
            for other in await list_profiles(session, book_id):
                if other.id != profile.id and other.entity_id == fields["entity_id"]:
                    other.entity_id = None
        profile.entity_id = fields["entity_id"]
    if "provider_id" in fields:
        await _validate_binding(session, book_id, None, fields["provider_id"])
        changed = fields["provider_id"] != profile.provider_id
        profile.provider_id = fields["provider_id"]
        # 换供应商后原来的音色 ID 多半失效，清掉更诚实
        if changed:
            profile.voice_id = ""
    if "voice_id" in fields and fields["voice_id"] is not None:
        candidate = str(fields["voice_id"]).strip()
        if candidate.startswith(BROWSER_PREFIX):
            if profile.provider_id is not None:
                raise AppError(
                    ErrorCode.BAD_REQUEST, "云端供应商不能用浏览器音色。", status_code=400
                )
            if len(candidate) <= len(BROWSER_PREFIX):
                raise AppError(ErrorCode.BAD_REQUEST, "浏览器音色不能为空。", status_code=400)
        elif profile.provider_id is None and candidate not in EDGE_VOICE_IDS:
            raise AppError(ErrorCode.BAD_REQUEST, "Edge 音色只能从内置列表里选。", status_code=400)
        profile.voice_id = candidate
    if "target_model" in fields and fields["target_model"] is not None:
        profile.target_model = str(fields["target_model"]).strip()
    for key, low, high in (("speed", 0.5, 2.0), ("pitch", -12.0, 12.0), ("volume", 0.1, 2.0)):
        if key in fields and fields[key] is not None:
            setattr(profile, key, max(low, min(high, float(fields[key]))))
    if fields.get("is_default"):
        for other in await list_profiles(session, book_id):
            other.is_default = other.id == profile.id
        profile.is_default = True
    if "sort" in fields and fields["sort"] is not None:
        profile.sort = int(fields["sort"])

    await session.commit()
    await session.refresh(profile)
    return profile


async def delete_profile(session: AsyncSession, profile: VoiceProfile) -> None:
    if profile.role == "narrator" and profile.is_default:
        remaining = [
            item for item in await list_profiles(session, profile.book_id) if item.id != profile.id
        ]
        if not remaining:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "至少要保留一个旁白音色，不能把最后一个删掉。",
                status_code=409,
            )
    await session.execute(
        Utterance.__table__.update()
        .where(Utterance.voice_profile_id == profile.id)
        .values(voice_profile_id=None)
    )
    await session.delete(profile)
    await session.commit()


async def resolve_for_utterance(
    session: AsyncSession, utterance: Utterance, profiles: list[VoiceProfile] | None = None
) -> VoiceProfile:
    """一句用哪个音色：手动指定 > 说话人绑定 > 旁白 > 第一个。"""
    rows = profiles if profiles is not None else await list_profiles(session, utterance.book_id)
    if not rows:
        rows = await ensure_defaults(session, utterance.book_id)

    if utterance.voice_profile_id and utterance.voice_manual:
        for profile in rows:
            if profile.id == utterance.voice_profile_id:
                return profile

    if utterance.speaker_id:
        for profile in rows:
            if profile.entity_id == utterance.speaker_id:
                return profile

    if utterance.kind == "narration":
        narrators = [profile for profile in rows if profile.role == "narrator"]
        # 多个旁白档案时，先认「默认旁白」，别按 id 顺序随便拿一个
        for profile in narrators:
            if profile.is_default:
                return profile
        if narrators:
            return narrators[0]
    for profile in rows:
        if profile.is_default:
            return profile
    return rows[0]


async def provider_of(session: AsyncSession, profile: VoiceProfile) -> Provider | None:
    if profile.provider_id is None:
        return None
    return await session.get(Provider, profile.provider_id)


def spec_of(provider: Provider) -> ProviderSpec:
    return provider_service.to_spec(provider)


async def synthesize(
    session: AsyncSession,
    *,
    profile: VoiceProfile,
    text: str,
    book_id: int,
    action: str = "tts",
    ref_type: str = "utterance",
    ref_id: int | None = None,
) -> SynthOut:
    """按音色档案合成一段文本；扣预算 + 记账都在这。"""
    text = (text or "").strip()
    if not text:
        raise AppError(ErrorCode.BAD_REQUEST, "要合成的文本是空的。", status_code=400)
    if is_browser(profile):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "这是浏览器本机音色，只能由浏览器朗读，服务端不能合成。",
            retryable=False,
            status_code=400,
        )

    provider = await provider_of(session, profile)
    await budget.ensure_allowed(
        session, capability="tts", provider=provider, book_id=book_id, action=action
    )

    if provider is None:
        if not edge.available():
            raise AppError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                "服务端没有可用的 TTS（未安装 edge-tts，也没配供应商），将使用浏览器朗读。",
                detail="安装 edge-tts 或配置 TTS 供应商后可生成音频",
                status_code=503,
            )
        try:
            audio, duration = await edge.synthesize(text, _edge_spec_voice(profile))
        except Exception as exc:  # 网络、服务变更都可能
            raise AppError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                "Edge-TTS 合成失败，将使用浏览器朗读。",
                detail=str(exc)[:200],
                retryable=True,
                status_code=503,
            ) from exc
        result = SynthOut(
            audio=audio,
            content_type="audio/mpeg",
            duration_ms=duration or edge_estimate(len(text)),
            chars=len(text),
            estimated=not duration,
            provider=None,
        )
    else:
        spec = spec_of(provider)
        try:
            synth = await tts_provider.synthesize(
                spec,
                text,
                profile.voice_id,
                model=profile.target_model or None,
                speed=profile.speed,
                pitch=profile.pitch,
                volume=profile.volume,
            )
        except AppError:
            raise
        result = SynthOut(
            audio=synth.audio,
            content_type=synth.content_type,
            duration_ms=synth.duration_ms,
            chars=synth.chars,
            estimated=synth.estimated_duration,
            provider=provider,
        )

    event = await usage.record_tts(
        session,
        provider,
        chars=result.chars,
        action=action,
        book_id=book_id,
        ref_type=ref_type,
        ref_id=ref_id,
        free=provider is None,
    )
    result.cost = event.cost
    return result


def edge_estimate(chars: int) -> int:
    return max(400, int(chars / 5 * 1000))


def media_extension(content_type: str) -> str:
    if "wav" in content_type:
        return ".wav"
    if "mpeg" in content_type or "mp3" in content_type:
        return ".mp3"
    return ".mp3"


# --------------------------------------------------------------------------- #
# 克隆
# --------------------------------------------------------------------------- #
def save_clone_audio(book_id: int, data: bytes, mime: str) -> str:
    if not data:
        raise AppError(ErrorCode.BAD_REQUEST, "参考音频是空的。", status_code=400)
    if len(data) > MAX_CLONE_BYTES:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"参考音频最大 {MAX_CLONE_BYTES // 1024 // 1024} MB，这个文件太大了。",
            status_code=400,
        )
    ext = CLONE_MIME.get(mime.lower())
    if ext is None:
        guessed = mimetypes.guess_extension(mime.split(";")[0].strip()) or ""
        if guessed not in (".mp3", ".wav", ".m4a"):
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "参考音频只支持 MP3 / WAV / M4A。",
                status_code=400,
            )
        ext = guessed

    target_dir = paths.audio_dir() / str(book_id) / "voice"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{secrets.token_hex(8)}{ext}"
    target.write_bytes(data)
    return paths.rel_to_data(target)


async def clone(
    session: AsyncSession,
    profile: VoiceProfile,
    *,
    data: bytes,
    mime: str,
    ref_text: str = "",
) -> VoiceProfile:
    """调用供应商克隆音色，并把结果写回档案。失败落 `clone_status=failed` 但不删档案。"""
    provider = await provider_of(session, profile)
    if provider is None:
        raise AppError(
            ErrorCode.VOICE_CLONE_UNSUPPORTED,
            "Edge 是免费兜底音色，不支持克隆。请先给这个音色选一个 TTS 供应商。",
            status_code=400,
        )
    spec = spec_of(provider)
    if not tts_provider.supports_clone(spec):
        raise AppError(
            ErrorCode.VOICE_CLONE_UNSUPPORTED,
            "这家 TTS 不支持内置克隆（目前只有千问与 MiniMax）。",
            status_code=400,
        )

    await budget.ensure_allowed(
        session, capability="tts", provider=provider, book_id=profile.book_id, action="clone"
    )
    sample_path = save_clone_audio(profile.book_id, data, mime)
    profile.clone_audio_path = sample_path
    profile.clone_ref_text = ref_text[:500]
    profile.clone_status = "deploying"
    await session.commit()

    target_model = (profile.target_model or spec.model).strip()
    # MiniMax 需要用户自定义 voice_id；提前生成一个稳定的（重试也不会变）
    custom_voice_id = profile.clone_voice_id or f"novel{profile.id:06d}{secrets.token_hex(4)}"
    profile.clone_voice_id = custom_voice_id

    try:
        result = await tts_provider.clone(
            spec,
            data,
            mime=mime,
            voice_name=profile.name,
            voice_id=custom_voice_id,
            target_model=target_model,
            ref_text=ref_text,
        )
    except AppError as exc:
        profile.clone_status = "failed"
        profile.clone_ref_text = f"{profile.clone_ref_text}\n失败：{exc.message}"[:500]
        await session.commit()
        raise

    profile.clone_status = result.status
    profile.clone_voice_id = result.voice_id
    profile.voice_id = result.voice_id
    profile.target_model = target_model
    await session.commit()
    await session.refresh(profile)
    await usage.record_clone(
        session, provider, book_id=profile.book_id, ref_id=profile.id, note=result.detail
    )
    return profile


async def refresh_clone_status(session: AsyncSession, profile: VoiceProfile) -> VoiceProfile:
    """千问的克隆是异步审核：点「查询状态」时再问一次。"""
    if profile.clone_status in ("", "ok", "failed") and profile.clone_voice_id:
        return profile
    provider = await provider_of(session, profile)
    if provider is None or not profile.clone_voice_id:
        return profile
    try:
        result = await tts_provider.clone_status(
            spec_of(provider), profile.clone_voice_id, profile.target_model
        )
    except AppError as exc:
        profile.clone_status = "deploying"
        profile.clone_ref_text = f"{profile.clone_ref_text}\n查询失败：{exc.message}"[:500]
        await session.commit()
        return profile
    profile.clone_status = result.status
    if result.status == "ok":
        profile.voice_id = result.voice_id
    await session.commit()
    await session.refresh(profile)
    return profile


async def design(
    session: AsyncSession,
    profile: VoiceProfile,
    *,
    prompt: str,
    preview_text: str,
) -> VoiceProfile:
    """用提示词设计音色（千问 voice-enrollment / MiniMax voice_design）。"""
    provider = await provider_of(session, profile)
    if provider is None:
        raise AppError(
            ErrorCode.VOICE_DESIGN_UNSUPPORTED,
            "Edge 音色不支持提示词设计，请先选一个千问 / MiniMax 供应商。",
            status_code=400,
        )
    spec = spec_of(provider)
    if not tts_provider.supports_design(spec):
        raise AppError(
            ErrorCode.VOICE_DESIGN_UNSUPPORTED,
            "这家 TTS 不支持提示词设计音色（目前只有千问与 MiniMax）。",
            status_code=400,
        )
    await budget.ensure_allowed(
        session, capability="tts", provider=provider, book_id=profile.book_id, action="voice_design"
    )

    target_model = (profile.target_model or spec.model).strip()
    result = await tts_provider.design(
        spec,
        prompt=prompt,
        preview_text=preview_text,
        prefix=profile.name,
        target_model=target_model,
    )

    target_dir = paths.audio_dir() / str(profile.book_id) / "voice"
    target_dir.mkdir(parents=True, exist_ok=True)
    extension = media_extension(result.content_type)
    target = target_dir / f"design-{profile.id}{extension}"
    target.write_bytes(result.audio)

    profile.voice_id = result.voice_id
    profile.target_model = result.target_model or target_model
    profile.design_prompt = prompt[:2000]
    profile.design_status = "ok"
    profile.preview_path = paths.rel_to_data(target)
    await session.commit()
    await session.refresh(profile)
    await usage.record_tts(
        session,
        provider,
        chars=len(preview_text),
        action="voice_design_preview",
        book_id=profile.book_id,
        ref_type="voice",
        ref_id=profile.id,
        note=result.detail or "音色设计预览",
    )
    return profile


# 说话人识别（尽力而为，可逐句手动纠正）
# --------------------------------------------------------------------------- #
_SPEECH_VERBS = "说道问答喊叫笑骂嘟囔低声道"


def _build_name_pattern(names: list[str]):
    if not names:
        return None
    ordered = sorted(set(names), key=len, reverse=True)
    return re.compile("|".join(re.escape(name) for name in ordered))


async def entity_names(session: AsyncSession, book_id: int) -> dict[str, int]:
    """别名/本名 → 实体 id。只看人物类，避免把地名当说话人。"""
    mapping: dict[str, int] = {}
    entities = await session.scalars(
        select(Entity).where(Entity.book_id == book_id, Entity.kind.in_(("person", "", "other")))
    )
    for entity in entities:
        mapping[entity.canonical_name] = entity.id
    aliases = await session.execute(
        select(EntityAlias.alias, EntityAlias.entity_id).where(EntityAlias.book_id == book_id)
    )
    for alias, entity_id in aliases:
        if alias not in mapping:
            mapping[alias] = entity_id
    return mapping


def detect_speaker(
    rows: list[dict],
    index: int,
    pattern,
    mapping: dict[str, int],
) -> int | None:
    """对白找说话人：优先看前一句旁白里的「某某说/道/问」，其次看后一句旁白。"""
    if pattern is None:
        return None
    row = rows[index]
    if row.get("kind") != "dialogue":
        return None

    def _search(text: str) -> int | None:
        for match in pattern.finditer(text):
            tail = text[match.end() : match.end() + 6]
            if any(verb in tail for verb in _SPEECH_VERBS):
                return mapping.get(match.group(0))
        return None

    if index > 0:
        found = _search(rows[index - 1]["text"][-120:])
        if found:
            return found
    if index + 1 < len(rows):
        found = _search(rows[index + 1]["text"][:60])
        if found:
            return found
    return None
