"""TTS 出站适配：OpenAI 兼容 / 千问 DashScope / MiniMax / 自定义 HTTP。

设计口径见 `docs/01-design.md` §3.3.1：

- 只做「协议 ↔ 字节」的翻译，不判断业务（AGENTS.md §4.1）。
- 所有请求走 `providers/base.py` 的统一出口，密钥只在请求时注入。
- **千问单次 ≤600 字**、**MiniMax 返回 hex**、**OpenAI 返回二进制**——这三个差异是硬约束，
  不要试图用一个通用解析器糊过去。
- 自定义 HTTP 只允许白名单占位符，不执行任何表达式（AI 生成的配置也走这里校验）。
- 克隆只做千问与 MiniMax：前者要 `voice-enrollment` + Data URI + 异步审核，
  后者要「先上传文件拿 file_id，再 voice_clone」。
"""

from __future__ import annotations

import base64
import binascii
import io
import re
import wave
from dataclasses import dataclass, replace
from typing import Any

from app.core.errors import AppError, ErrorCode
from app.providers.base import (
    ProviderSpec,
    request_binary,
    request_bytes,
    request_json,
    request_multipart,
)

# 千问非实时合成单次上限 600 字（官方文档），留 50 字余量防边界。
DASHSCOPE_CHUNK = 550
# MiniMax t2a_v2 单次上限很宽（1 万字），这里不用切
MINIMAX_CHUNK = 9_000
OPENAI_CHUNK = 3_000
TTS_TIMEOUT = 180.0

CLONE_PROTOCOLS = ("dashscope", "minimax")
TTS_PROTOCOLS = ("openai", "dashscope", "minimax", "custom")

# 自定义适配器允许的占位符。白名单而不是任意模板：不执行表达式，也不允许读环境变量。
_PLACEHOLDERS = ("api_key", "base", "model", "voice", "text", "speed", "pitch", "volume")
_PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z_]+)\}")


@dataclass(slots=True)
class TtsResult:
    audio: bytes
    content_type: str
    duration_ms: int
    chars: int
    model: str
    # 时长是算出来的（不是上游给的）时置 True，UI 上要标明
    estimated_duration: bool = True


@dataclass(slots=True)
class CloneResult:
    voice_id: str
    status: str  # ok | deploying | failed
    detail: str = ""


@dataclass(slots=True)
class DesignResult:
    """文生音色（voice design）返回：音色 ID + 预览音频。"""

    voice_id: str
    audio: bytes
    content_type: str
    target_model: str = ""
    detail: str = ""


# --------------------------------------------------------------------------- #
# 文本切分 / 音频拼接 / 时长
# --------------------------------------------------------------------------- #
_PUNCT = "。！？；，、,.!?;:… \n"


def split_text(text: str, limit: int) -> list[str]:
    """按标点把长文本切成 ≤ limit 的段，尽量不切断句子。"""
    text = text.strip()
    if not text:
        return []
    if limit <= 0 or len(text) <= limit:
        return [text]

    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + limit)
        if end < len(text):
            floor = start + max(1, limit // 2)
            for index in range(end - 1, floor - 1, -1):
                if text[index] in _PUNCT:
                    end = index + 1
                    break
        piece = text[start:end].strip()
        if piece:
            chunks.append(piece)
        start = end
    return chunks


def wav_duration_ms(data: bytes) -> int:
    """读 WAV 头算真实时长；不是 WAV 就返 0。

    Qwen-Audio-TTS 的 WAV 头有时把 `data` 长度写成 0x3FFFFFFD（流式占位），
    `wave` 读出来会是几万秒。这里用实际字节数兜底，避免进度条/拖动被带偏。
    """
    try:
        with wave.open(io.BytesIO(data)) as reader:
            rate = reader.getframerate()
            frame_size = reader.getnchannels() * reader.getsampwidth()
            if not rate or not frame_size:
                return 0
            frames = reader.getnframes()
            actual = max(0, len(data) // frame_size)
            if frames <= 0 or (actual and frames > actual):
                frames = actual
            return int(frames / rate * 1000)
    except (wave.Error, EOFError, OSError):
        return 0


def estimate_duration_ms(chars: int) -> int:
    """中文按每秒 5 字估。只用于进度条，不追求精确（设计文档 §8.1 要求标 estimated）。"""
    return max(400, int(chars / 5 * 1000))


def _is_wav(data: bytes, content_type: str = "") -> bool:
    return (data[:4] == b"RIFF" and b"WAVE" in data[:16]) or "wav" in content_type.lower()


def _media_type(data: bytes, content_type: str = "") -> str:
    lowered = (content_type or "").lower()
    if _is_wav(data, lowered):
        return "audio/wav"
    if "mpeg" in lowered or "mp3" in lowered:
        return "audio/mpeg"
    if data[:3] == b"ID3" or data[:2] == b"\xff\xfb":
        return "audio/mpeg"
    return "audio/mpeg"


def _merge_wav(chunks: list[bytes]) -> bytes:
    """把同一组参数的 WAV 段拼起来（千问长文本切段后需要）。"""
    out = io.BytesIO()
    with wave.open(io.BytesIO(chunks[0])) as first:
        params = first.getparams()
    with wave.open(out, "wb") as writer:
        writer.setparams(params)
        for chunk in chunks:
            with wave.open(io.BytesIO(chunk)) as reader:
                writer.writeframes(reader.readframes(reader.getnframes()))
    return out.getvalue()


def concat_audio(parts: list[tuple[bytes, str]]) -> tuple[bytes, str]:
    """拼接多段音频。WAV 重写头，MP3 直接字节拼接（主流播放器都认）。"""
    if not parts:
        raise AppError(ErrorCode.PROVIDER_BAD_RESPONSE, "TTS 没有返回任何音频。", status_code=502)
    if len(parts) == 1:
        data, content_type = parts[0]
        return data, _media_type(data, content_type)

    if all(_is_wav(data, content_type) for data, content_type in parts):
        return _merge_wav([data for data, _ in parts]), "audio/wav"
    return b"".join(data for data, _ in parts), _media_type(parts[0][0], parts[0][1])


def _decode_base64(value: str) -> bytes:
    raw = value.strip()
    if raw.startswith("data:") and "," in raw:
        raw = raw.split(",", 1)[1]
    try:
        return base64.b64decode(raw, validate=False)
    except (binascii.Error, ValueError) as exc:
        raise AppError(
            ErrorCode.PROVIDER_BAD_RESPONSE, "TTS 返回的 base64 音频解不开。", status_code=502
        ) from exc


def _decode_hex(value: str) -> bytes:
    raw = value.strip()
    if raw.startswith("data:") and "," in raw:
        raw = raw.split(",", 1)[1]
    try:
        return bytes.fromhex(raw)
    except ValueError as exc:
        raise AppError(
            ErrorCode.PROVIDER_BAD_RESPONSE,
            "TTS 返回的十六进制音频解不开（MiniMax 的 data.audio 是 hex，不是 base64）。",
            status_code=502,
        ) from exc


# --------------------------------------------------------------------------- #
# 各协议
# --------------------------------------------------------------------------- #
def _model_of(spec: ProviderSpec, override: str | None) -> str:
    model = (override or spec.model or "").strip()
    # 自定义 HTTP 适配器允许不填模型（body 里可以完全不带 model 字段）
    if not model and spec.protocol != "custom":
        raise AppError(
            ErrorCode.PROVIDER_INVALID,
            "TTS 供应商没填模型名，无法合成。请到「模型供应商」补一个。",
            status_code=400,
        )
    return model


async def _openai(
    spec: ProviderSpec, text: str, voice: str, model: str, speed: float
) -> tuple[bytes, str, int]:
    body: dict[str, Any] = {
        "model": model,
        "input": text,
        "voice": voice or "alloy",
        "response_format": "mp3",
        "speed": min(4.0, max(0.25, speed)),
    }
    data, content_type = await request_binary(
        replace(spec, timeout=TTS_TIMEOUT),
        "POST",
        f"{spec.root}/audio/speech",
        json_body=body,
        attempts=1,
    )
    return data, _media_type(data, content_type), 0


async def _dashscope(
    spec: ProviderSpec, text: str, voice: str, model: str
) -> tuple[bytes, str, int]:
    payload = await request_json(
        replace(spec, timeout=TTS_TIMEOUT),
        "POST",
        f"{_dashscope_root(spec)}/services/audio/tts/SpeechSynthesizer",
        json={
            "model": model,
            "input": {
                "text": text,
                # Qwen-Audio-TTS 的系统音色形如 longanhuan_v3.1；克隆/设计返回的 voice_id 直接传
                "voice": voice or str(spec.extra.get("default_voice") or "longanhuan_v3.1"),
                "format": "wav",
                "sample_rate": 24000,
            },
        },
        attempts=1,
    )
    if not isinstance(payload, dict):
        raise AppError(
            ErrorCode.PROVIDER_BAD_RESPONSE, "千问 TTS 返回结构看不懂。", status_code=502
        )
    if int(payload.get("status_code") or 200) >= 400 or payload.get("code"):
        raise AppError(
            ErrorCode.PROVIDER_BAD_RESPONSE,
            f"千问 TTS 拒绝了这次请求：{payload.get('message') or payload.get('code')}",
            status_code=502,
        )

    audio = (payload.get("output") or {}).get("audio") or {}
    if isinstance(audio.get("data"), str) and audio["data"]:
        data = _decode_base64(audio["data"])
    elif isinstance(audio.get("url"), str) and audio["url"].startswith(("http://", "https://")):
        # 下载签名 URL 时不要带 Authorization：多一个头反而可能被 OSS 拒
        data, content_type = await request_bytes(replace(spec, api_key=""), audio["url"])
        return data, _media_type(data, content_type), 0
    else:
        raise AppError(
            ErrorCode.PROVIDER_BAD_RESPONSE,
            "千问 TTS 既没返回音频数据也没返回下载地址。",
            status_code=502,
        )
    return data, _media_type(data), 0


async def _minimax(
    spec: ProviderSpec, text: str, voice: str, model: str, speed: float, pitch: float, volume: float
) -> tuple[bytes, str, int]:
    output_format = str(spec.extra.get("output_format") or "hex")
    body: dict[str, Any] = {
        "model": model,
        "text": text,
        "stream": False,
        "output_format": output_format,
        "voice_setting": {
            "voice_id": voice,
            "speed": min(4.0, max(0.25, speed)),
            "vol": min(10.0, max(0.1, volume)),
            "pitch": int(max(-12, min(12, round(pitch)))),
        },
        "audio_setting": {
            "sample_rate": int(spec.extra.get("sample_rate") or 32000),
            "bitrate": int(spec.extra.get("bitrate") or 128000),
            "format": str(spec.extra.get("format") or "mp3"),
            "channel": 1,
        },
    }
    params = {}
    group_id = spec.extra.get("group_id")
    if group_id:
        params["GroupId"] = str(group_id)

    payload = await request_json(
        replace(spec, timeout=TTS_TIMEOUT),
        "POST",
        f"{spec.root}/t2a_v2",
        json=body,
        params=params or None,
        attempts=1,
    )
    if not isinstance(payload, dict):
        raise AppError(ErrorCode.PROVIDER_BAD_RESPONSE, "MiniMax 返回结构看不懂。", status_code=502)
    base_resp = payload.get("base_resp") or {}
    if int(base_resp.get("status_code") or 0) != 0:
        raise AppError(
            ErrorCode.PROVIDER_BAD_RESPONSE,
            f"MiniMax TTS 拒绝了这次请求：{base_resp.get('status_msg') or base_resp.get('status_code')}",
            status_code=502,
        )

    data_obj = payload.get("data") or {}
    audio_value = data_obj.get("audio")
    if not isinstance(audio_value, str) or not audio_value:
        raise AppError(ErrorCode.PROVIDER_BAD_RESPONSE, "MiniMax 没返回音频。", status_code=502)

    if output_format == "url":
        data, content_type = await request_bytes(replace(spec, api_key=""), audio_value)
    else:
        data, content_type = _decode_hex(audio_value), ""

    duration = int((payload.get("extra_info") or {}).get("audio_length") or 0)
    return data, _media_type(data, content_type), duration


def _render(value: Any, context: dict[str, Any]) -> Any:
    """渲染自定义适配器里的占位符。只认白名单，遇到未知占位符直接报错。"""
    if isinstance(value, str):
        for name in _PLACEHOLDER_RE.findall(value):
            if name not in _PLACEHOLDERS:
                raise AppError(
                    ErrorCode.PROVIDER_INVALID,
                    f"自定义 TTS 配置里有不认识的占位符 {{{name}}}，"
                    f"只支持：{'、'.join(_PLACEHOLDERS)}。",
                    status_code=400,
                )
        return _PLACEHOLDER_RE.sub(lambda match: str(context.get(match.group(1), "")), value)
    if isinstance(value, dict):
        return {key: _render(item, context) for key, item in value.items()}
    if isinstance(value, list):
        return [_render(item, context) for item in value]
    return value


def _pick(payload: Any, path: str) -> Any:
    """按 `a.b.c` 取字段；空路径返回 None（表示没配，交给调用方兜底）。"""
    if not path:
        return None
    current = payload
    for part in path.split("."):
        if not isinstance(current, dict):
            return None
        current = current.get(part)
    return current


async def _custom(
    spec: ProviderSpec,
    text: str,
    voice: str,
    model: str,
    speed: float,
    pitch: float,
    volume: float,
) -> tuple[bytes, str, int, int]:
    adapter = spec.extra.get("adapter")
    if not isinstance(adapter, dict) or not adapter.get("url"):
        raise AppError(
            ErrorCode.PROVIDER_INVALID,
            "自定义 TTS 还没有配置接口地址。请先在供应商里填适配器 JSON。",
            status_code=400,
        )

    context = {
        "api_key": spec.api_key,
        "base": spec.root,
        "model": model,
        "voice": voice,
        "text": text,
        "speed": speed,
        "pitch": pitch,
        "volume": volume,
    }
    url = str(_render(adapter["url"], context))
    if url.startswith("/"):
        url = f"{spec.root}{url}"
    method = str(adapter.get("method") or "POST").upper()
    headers = {
        str(key): str(_render(value, context))
        for key, value in (adapter.get("headers") or {}).items()
    }
    body = _render(adapter.get("body") or {}, context)
    response = adapter.get("response") or {}
    encoding = str(response.get("encoding") or "base64")
    limits = adapter.get("limits") or {}
    timeout = float(limits.get("timeout_s") or TTS_TIMEOUT)
    effective = replace(spec, timeout=timeout)

    if encoding == "binary":
        data, content_type = await request_binary(
            effective,
            method,
            url,
            json_body=body if method != "GET" else None,
            headers=headers,
            attempts=1,
        )
        return data, _media_type(data, content_type), 0, len(text)

    payload = await request_json(
        effective,
        method,
        url,
        json=body if method != "GET" else None,
        headers=headers,
        attempts=1,
    )
    audio_value = _pick(payload, str(response.get("audio") or ""))
    if not isinstance(audio_value, str) or not audio_value:
        raise AppError(
            ErrorCode.PROVIDER_BAD_RESPONSE,
            "自定义 TTS 返回里找不到音频字段。请检查适配器的 response.audio 路径。",
            status_code=502,
        )
    if encoding == "hex":
        data = _decode_hex(audio_value)
    elif encoding == "url":
        data, content_type = await request_bytes(replace(spec, api_key=""), audio_value)
        return data, _media_type(data, content_type), 0, len(text)
    else:
        data = _decode_base64(audio_value)

    duration = int(_pick(payload, str(response.get("duration_ms") or "")) or 0)
    chars = int(_pick(payload, str(response.get("chars") or "")) or len(text))
    return data, _media_type(data), duration, chars


# --------------------------------------------------------------------------- #
# 对外入口
# --------------------------------------------------------------------------- #
async def synthesize(
    spec: ProviderSpec,
    text: str,
    voice: str = "",
    *,
    model: str | None = None,
    speed: float = 1.0,
    pitch: float = 0.0,
    volume: float = 1.0,
) -> TtsResult:
    """合成一段文本。长文本按协议上限切段，再拼接成一段音频。"""
    text = (text or "").strip()
    if not text:
        raise AppError(ErrorCode.BAD_REQUEST, "要合成的文本是空的。", status_code=400)

    chosen_model = _model_of(spec, model)
    protocol = spec.protocol
    if protocol not in TTS_PROTOCOLS:
        raise AppError(
            ErrorCode.PROVIDER_INVALID,
            f"TTS 不支持协议 `{protocol}`，可选：{'、'.join(TTS_PROTOCOLS)}。",
            status_code=400,
        )

    if protocol == "dashscope":
        chunks = split_text(text, DASHSCOPE_CHUNK)
    elif protocol == "minimax":
        chunks = split_text(text, MINIMAX_CHUNK)
    elif protocol == "openai":
        chunks = split_text(text, OPENAI_CHUNK)
    else:
        adapter = spec.extra.get("adapter") or {}
        limit = int((adapter.get("limits") or {}).get("max_chars_per_request") or 0)
        chunks = split_text(text, limit) if limit else [text]

    parts: list[tuple[bytes, str]] = []
    upstream_ms = 0
    complete = True
    custom_chars = 0

    for chunk in chunks:
        if protocol == "openai":
            audio, content_type, duration = await _openai(spec, chunk, voice, chosen_model, speed)
        elif protocol == "dashscope":
            audio, content_type, duration = await _dashscope(spec, chunk, voice, chosen_model)
        elif protocol == "minimax":
            audio, content_type, duration = await _minimax(
                spec, chunk, voice, chosen_model, speed, pitch, volume
            )
        else:
            audio, content_type, duration, custom_chars = await _custom(
                spec, chunk, voice, chosen_model, speed, pitch, volume
            )
        if not audio:
            raise AppError(ErrorCode.PROVIDER_BAD_RESPONSE, "TTS 返回了空音频。", status_code=502)
        parts.append((audio, content_type))
        if duration > 0:
            upstream_ms += duration
        else:
            complete = False

    audio, content_type = concat_audio(parts)
    if complete and upstream_ms:
        duration_ms, estimated = upstream_ms, False
    else:
        # 上游没给时长：WAV 能从头里算出来；MP3 只能按字数估，并如实标注 estimated
        exact = wav_duration_ms(audio)
        duration_ms, estimated = (
            (exact, False) if exact else (estimate_duration_ms(len(text)), True)
        )

    return TtsResult(
        audio=audio,
        content_type=content_type,
        duration_ms=max(1, duration_ms),
        chars=custom_chars or len(text),
        model=chosen_model,
        estimated_duration=estimated,
    )


def supports_clone(spec: ProviderSpec) -> bool:
    return spec.protocol in CLONE_PROTOCOLS


def supports_design(spec: ProviderSpec) -> bool:
    """文生音色：千问 voice-enrollment / MiniMax voice_design。"""
    return spec.protocol in ("dashscope", "minimax")


def _dashscope_root(spec: ProviderSpec) -> str:
    """用户常把 Base URL 填成完整的 SpeechSynthesizer/customization 地址。

    DashScope 的接口都在 `.../api/v1/services/...` 下；这里统一裁到 `/api/v1`，
    避免再拼一次 `/services/...` 变成双路径。
    """
    base = spec.root
    marker = "/api/v1"
    if marker in base:
        base = base.split(marker, 1)[0] + marker
    elif "/services/" in base:
        base = base.split("/services/", 1)[0]
    return base.rstrip("/")


def _sanitize_prefix(name: str) -> str:
    """千问的 prefix 只允许数字与字母，≤10 个字符。"""
    cleaned = re.sub(r"[^0-9a-zA-Z]", "", name or "")
    return (cleaned or "novel")[:10]


async def _dashscope_design(
    spec: ProviderSpec,
    *,
    prompt: str,
    preview_text: str,
    prefix: str,
    target_model: str,
    language: str,
) -> DesignResult:
    payload = await request_json(
        replace(spec, timeout=TTS_TIMEOUT),
        "POST",
        f"{_dashscope_root(spec)}/services/audio/tts/customization",
        json={
            "model": "voice-enrollment",
            "input": {
                "action": "create_voice",
                "target_model": target_model,
                "voice_prompt": prompt,
                "preview_text": preview_text,
                "prefix": prefix,
                "language_hints": [language or "zh"],
            },
            "parameters": {"sample_rate": 24000, "response_format": "wav"},
        },
        attempts=1,
    )
    if not isinstance(payload, dict):
        raise AppError(
            ErrorCode.PROVIDER_BAD_RESPONSE,
            "千问音色设计返回结构看不懂。",
            status_code=502,
        )
    if int(payload.get("status_code") or 200) >= 400 or payload.get("code"):
        raise AppError(
            ErrorCode.PROVIDER_BAD_RESPONSE,
            f"千问音色设计被拒绝：{payload.get('message') or payload.get('code')}",
            status_code=502,
            detail={"response": str(payload)[:300]},
        )
    output = payload.get("output") or {}
    voice_id = output.get("voice_id")
    preview = output.get("preview_audio") or {}
    data = preview.get("data")
    if not isinstance(voice_id, str) or not voice_id or not isinstance(data, str) or not data:
        raise AppError(
            ErrorCode.PROVIDER_BAD_RESPONSE,
            "千问音色设计没有返回音色 ID 或预览音频。",
            status_code=502,
            detail={"response": str(payload)[:300]},
        )
    audio = _decode_base64(data)
    fmt = str(preview.get("response_format") or "wav").lower()
    content_type = "audio/wav" if fmt == "wav" else "audio/mpeg" if fmt == "mp3" else "audio/wav"
    return DesignResult(
        voice_id=voice_id,
        audio=audio,
        content_type=content_type,
        target_model=str(output.get("target_model") or target_model),
        detail="预览已生成，创建音色本身不收费",
    )


async def _minimax_design(
    spec: ProviderSpec,
    *,
    prompt: str,
    preview_text: str,
) -> DesignResult:
    payload = await request_json(
        replace(spec, timeout=TTS_TIMEOUT),
        "POST",
        f"{spec.root}/voice_design",
        json={"prompt": prompt, "preview_text": preview_text},
        attempts=1,
    )
    if not isinstance(payload, dict):
        raise AppError(
            ErrorCode.PROVIDER_BAD_RESPONSE,
            "MiniMax 音色设计返回结构看不懂。",
            status_code=502,
        )
    base_resp = payload.get("base_resp") or {}
    if int(base_resp.get("status_code") or 0) != 0:
        raise AppError(
            ErrorCode.PROVIDER_BAD_RESPONSE,
            f"MiniMax 音色设计被拒绝：{base_resp.get('status_msg') or base_resp.get('status_code')}",
            status_code=502,
            detail={"response": str(payload)[:300]},
        )
    voice_id = payload.get("voice_id")
    trial = payload.get("trial_audio")
    if not isinstance(voice_id, str) or not voice_id or not isinstance(trial, str) or not trial:
        raise AppError(
            ErrorCode.PROVIDER_BAD_RESPONSE,
            "MiniMax 音色设计没有返回音色 ID 或试听音频。",
            status_code=502,
            detail={"response": str(payload)[:300]},
        )
    try:
        audio = binascii.unhexlify(trial)
    except (binascii.Error, ValueError) as exc:
        raise AppError(
            ErrorCode.PROVIDER_BAD_RESPONSE,
            "MiniMax 试听音频不是合法的 hex。",
            status_code=502,
        ) from exc
    return DesignResult(
        voice_id=voice_id,
        audio=audio,
        content_type=_media_type(audio),
        target_model=spec.model,
        detail="预览已生成；试听按字符计费",
    )


async def design(
    spec: ProviderSpec,
    *,
    prompt: str,
    preview_text: str,
    prefix: str,
    target_model: str = "",
    language: str = "zh",
) -> DesignResult:
    """用自然语言描述生成音色（不是克隆）。只支持千问 / MiniMax。"""
    prompt = (prompt or "").strip()
    preview_text = (preview_text or "").strip()
    if not supports_design(spec):
        raise AppError(
            ErrorCode.VOICE_DESIGN_UNSUPPORTED,
            "这家 TTS 不支持提示词设计音色（目前只有千问与 MiniMax）。",
            status_code=400,
        )
    if not prompt:
        raise AppError(ErrorCode.BAD_REQUEST, "声音描述不能为空。", status_code=400)
    if not preview_text:
        raise AppError(ErrorCode.BAD_REQUEST, "试听文本不能为空。", status_code=400)
    if spec.protocol == "dashscope":
        if len(prompt) > 500:
            raise AppError(ErrorCode.BAD_REQUEST, "千问声音描述最多 500 字。", status_code=400)
        if not 15 <= len(preview_text) <= 200:
            raise AppError(ErrorCode.BAD_REQUEST, "千问试听文本要 15–200 字。", status_code=400)
        return await _dashscope_design(
            spec,
            prompt=prompt,
            preview_text=preview_text,
            prefix=_sanitize_prefix(prefix),
            target_model=(target_model or spec.model).strip(),
            language=language,
        )
    if len(preview_text) > 500:
        raise AppError(ErrorCode.BAD_REQUEST, "MiniMax 试听文本最多 500 字。", status_code=400)
    return await _minimax_design(spec, prompt=prompt, preview_text=preview_text)


async def _dashscope_clone(
    spec: ProviderSpec,
    audio: bytes,
    mime: str,
    voice_name: str,
    target_model: str,
) -> CloneResult:
    prefix = _sanitize_prefix(voice_name)
    data_uri = f"data:{mime or 'audio/wav'};base64," + base64.b64encode(audio).decode("ascii")
    payload = await request_json(
        replace(spec, timeout=TTS_TIMEOUT),
        "POST",
        f"{_dashscope_root(spec)}/services/audio/tts/customization",
        json={
            "model": "voice-enrollment",
            "input": {
                "action": "create_voice",
                "target_model": target_model,
                "prefix": prefix,
                "audio": data_uri,
                "language_hints": [str(spec.extra.get("language_hints") or "zh")],
            },
        },
        attempts=1,
    )
    voice_id = (
        ((payload or {}).get("output") or {}).get("voice_id") if isinstance(payload, dict) else None
    )
    if not isinstance(voice_id, str) or not voice_id:
        raise AppError(
            ErrorCode.PROVIDER_BAD_RESPONSE,
            "千问没有返回克隆后的音色 ID。",
            status_code=502,
            detail={"response": str(payload)[:300]},
        )

    status = "deploying"
    detail = "已提交，审核通过后可用"
    try:
        info = await clone_status(spec, voice_id, target_model)
        status = info.status
        detail = info.detail
    except AppError as exc:  # 查询失败不影响创建成功，UI 可以稍后重试
        detail = f"已提交，但查询状态失败：{exc.message}"
    return CloneResult(voice_id=voice_id, status=status, detail=detail)


async def _minimax_clone(
    spec: ProviderSpec,
    audio: bytes,
    mime: str,
    voice_id: str,
    ref_text: str,
) -> CloneResult:
    upload = await request_multipart(
        replace(spec, timeout=TTS_TIMEOUT),
        f"{spec.root}/files/upload",
        data={"purpose": "voice_clone"},
        files={"file": ("sample.wav", audio, mime or "audio/wav")},
        attempts=2,
    )
    file_id = (
        ((upload or {}).get("file") or {}).get("file_id") if isinstance(upload, dict) else None
    )
    if not isinstance(file_id, str) or not file_id:
        raise AppError(
            ErrorCode.PROVIDER_BAD_RESPONSE,
            "MiniMax 上传参考音频失败，没拿到 file_id。",
            status_code=502,
            detail={"response": str(upload)[:300]},
        )

    body: dict[str, Any] = {"file_id": file_id, "voice_id": voice_id}
    payload = await request_json(
        replace(spec, timeout=TTS_TIMEOUT),
        "POST",
        f"{spec.root}/voice_clone",
        json=body,
        attempts=1,
    )
    base_resp = (payload or {}).get("base_resp") if isinstance(payload, dict) else None
    if base_resp and int(base_resp.get("status_code") or 0) != 0:
        raise AppError(
            ErrorCode.PROVIDER_BAD_RESPONSE,
            f"MiniMax 克隆被拒绝：{base_resp.get('status_msg') or base_resp.get('status_code')}",
            status_code=502,
        )
    returned = (payload or {}).get("voice_id") if isinstance(payload, dict) else None
    return CloneResult(
        voice_id=str(returned or voice_id),
        status="ok",
        detail="克隆完成，可直接使用",
    )


async def clone(
    spec: ProviderSpec,
    audio: bytes,
    *,
    mime: str,
    voice_name: str,
    voice_id: str,
    target_model: str | None = None,
    ref_text: str = "",
) -> CloneResult:
    """克隆音色（仅千问 / MiniMax）。失败抛 AppError，由上层落 `clone_status=failed`。"""
    if not audio:
        raise AppError(ErrorCode.BAD_REQUEST, "参考音频是空的。", status_code=400)
    if not supports_clone(spec):
        raise AppError(
            ErrorCode.VOICE_CLONE_UNSUPPORTED,
            "这家 TTS 不支持内置克隆。目前只内置了千问与 MiniMax；"
            "其他供应商请用自定义 HTTP 适配器或手动填音色 ID。",
            status_code=400,
        )
    if spec.protocol == "dashscope":
        return await _dashscope_clone(
            spec, audio, mime, voice_name, (target_model or spec.model).strip()
        )
    return await _minimax_clone(spec, audio, mime, voice_id, ref_text)


async def clone_status(
    spec: ProviderSpec, voice_id: str, target_model: str | None = None
) -> CloneResult:
    """查询克隆状态。千问是异步审核（DEPLOYING → OK / UNDEPLOYED），MiniMax 同步完成。"""
    if spec.protocol != "dashscope":
        return CloneResult(voice_id=voice_id, status="ok", detail="这家供应商克隆是同步完成的")

    payload = await request_json(
        replace(spec, timeout=TTS_TIMEOUT),
        "POST",
        f"{_dashscope_root(spec)}/services/audio/tts/customization",
        json={
            "model": "voice-enrollment",
            "input": {"action": "query_voice", "voice_id": voice_id},
        },
        attempts=2,
    )
    output = (payload or {}).get("output") if isinstance(payload, dict) else None
    raw = str((output or {}).get("status") or "").upper()
    if raw == "OK":
        return CloneResult(voice_id=voice_id, status="ok", detail="审核通过，可用")
    if raw in ("DEPLOYING", "PROCESSING", "", "PENDING"):
        return CloneResult(voice_id=voice_id, status="deploying", detail="审核中，稍后可用")
    return CloneResult(
        voice_id=voice_id,
        status="failed",
        detail=f"审核未通过（{raw or '未知状态'}），请换一段更清晰的参考音频",
    )
