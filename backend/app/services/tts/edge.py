"""Edge-TTS 适配：免费、无需 key、中文音色齐全。

它走的是微软的公开朗读接口，不是官方 API——可能失效。失效时由上层降级到
浏览器 speechSynthesis（前端），所以这里只负责「尽力合成」。
"""

from __future__ import annotations

import logging

logger = logging.getLogger("novel.tts.edge")

# 与视觉样张里的旁白音色保持一致
DEFAULT_VOICE = "zh-CN-YunxiNeural"


def available() -> bool:
    try:
        import edge_tts  # noqa: F401
    except ImportError:
        return False
    return True


async def synthesize(text: str, voice: str = DEFAULT_VOICE, rate: str = "+0%") -> tuple[bytes, int]:
    """合成一段文本，返回 (mp3 字节, 时长毫秒)。

    时长来自 WordBoundary 事件的最后一个偏移——比自己解 mp3 帧靠谱，
    也避免为此引入音频解码依赖。
    """
    import edge_tts

    communicate = edge_tts.Communicate(text, voice, rate=rate)
    audio = bytearray()
    last_ms = 0

    async for chunk in communicate.stream():
        kind = chunk.get("type")
        if kind == "audio":
            audio.extend(chunk["data"])
        elif kind == "WordBoundary":
            # offset / duration 单位是 100 纳秒
            last_ms = max(last_ms, (chunk["offset"] + chunk["duration"]) // 10_000)

    if not audio:
        raise RuntimeError("edge-tts 没有返回音频")

    return bytes(audio), last_ms
