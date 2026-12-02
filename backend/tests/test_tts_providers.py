"""TTS 适配器：切分、音频拼接、三家协议解析、自定义 HTTP。

全部离线：出站函数用 monkeypatch 替换，只验证「协议 ↔ 字节」的翻译是否正确。
真实连通性靠界面上的体检与试听（会花钱，不放进测试）。
"""

from __future__ import annotations

import base64
import io
import json
import struct
import wave

import pytest

from app.core.errors import AppError, ErrorCode
from app.providers import tts
from app.providers.base import ProviderSpec


def _wav(seconds: float = 0.1, rate: int = 24_000) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(b"\x00\x00" * int(rate * seconds))
    return buffer.getvalue()


def _spec(protocol: str, **extra) -> ProviderSpec:
    return ProviderSpec(
        kind="tts",
        protocol=protocol,
        base_url="https://unit.example/api/v1",
        api_key="unit-key",
        model="unit-model",
        extra=extra,
    )


# --------------------------------------------------------------------------- #
# 纯函数
# --------------------------------------------------------------------------- #
def test_split_text_prefers_punctuation_and_respects_limit():
    text = "第一句话说完了。第二句话还没完，但是被切开了；第三句结束了！"
    chunks = tts.split_text(text, 12)
    assert all(len(chunk) <= 12 for chunk in chunks)
    assert "".join(chunks) == text
    assert chunks[0].endswith("。")


def test_split_text_short_text_is_one_chunk():
    assert tts.split_text("很短", 600) == ["很短"]
    assert tts.split_text("   ", 600) == []


def test_hex_and_base64_decoders():
    payload = b"\x00\x01\x02abc"
    assert tts._decode_hex(payload.hex()) == payload
    assert tts._decode_base64(base64.b64encode(payload).decode()) == payload
    assert (
        tts._decode_base64("data:audio/wav;base64," + base64.b64encode(payload).decode()) == payload
    )
    with pytest.raises(AppError):
        tts._decode_hex("不是十六进制")


def test_wav_concat_and_duration():
    first, second = _wav(0.1), _wav(0.2)
    merged, content_type = tts.concat_audio([(first, "audio/wav"), (second, "audio/wav")])
    assert content_type == "audio/wav"
    assert tts.wav_duration_ms(merged) >= 280
    assert tts.wav_duration_ms(b"not a wav") == 0


def test_render_rejects_unknown_placeholder():
    with pytest.raises(AppError) as exc:
        tts._render({"text": "{text}", "x": "{env}"}, {"text": "hi"})
    assert "不认识的占位符" in exc.value.message


def test_render_fills_whitelisted_placeholders():
    context = {"api_key": "k", "base": "b", "model": "m", "voice": "v", "text": "t"}
    assert tts._render({"a": "{api_key}", "b": ["{model}"]}, context) == {
        "a": "k",
        "b": ["m"],
    }


def test_pick_nested_path():
    payload = {"output": {"audio": {"url": "http://x"}}, "usage": {"chars": 3}}
    assert tts._pick(payload, "output.audio.url") == "http://x"
    assert tts._pick(payload, "usage.chars") == 3
    assert tts._pick(payload, "nope.deep") is None
    assert tts._pick(payload, "") is None


# --------------------------------------------------------------------------- #
# 协议解析
# --------------------------------------------------------------------------- #
async def test_openai_returns_binary(monkeypatch):
    wav = _wav(0.1)

    async def fake_binary(spec, method, url, **kwargs):
        assert url == "https://unit.example/api/v1/audio/speech"
        assert kwargs["json_body"]["input"] == "你好"
        assert kwargs["json_body"]["voice"] == "alloy"
        return wav, "audio/wav"

    monkeypatch.setattr(tts, "request_binary", fake_binary)
    result = await tts.synthesize(_spec("openai"), "你好", "alloy")

    assert result.audio == wav
    assert result.content_type == "audio/wav"
    assert result.estimated_duration is False
    assert result.chars == 2


async def test_minimax_decodes_hex_and_uses_upstream_duration(monkeypatch):
    wav = _wav(0.25)

    async def fake_json(spec, method, url, **kwargs):
        assert url.endswith("/t2a_v2")
        assert kwargs["json"]["output_format"] == "hex"
        assert kwargs["json"]["voice_setting"]["voice_id"] == "voice-1"
        return {
            "data": {"audio": wav.hex()},
            "extra_info": {"audio_length": 250},
            "base_resp": {"status_code": 0},
        }

    monkeypatch.setattr(tts, "request_json", fake_json)
    result = await tts.synthesize(_spec("minimax"), "你好呀", "voice-1")

    assert result.audio == wav
    assert result.duration_ms == 250
    assert result.estimated_duration is False


async def test_minimax_error_body_is_translated(monkeypatch):
    async def fake_json(spec, method, url, **kwargs):
        return {"base_resp": {"status_code": 1004, "status_msg": "invalid api key"}}

    monkeypatch.setattr(tts, "request_json", fake_json)
    with pytest.raises(AppError) as exc:
        await tts.synthesize(_spec("minimax"), "你好", "voice-1")
    assert exc.value.code == ErrorCode.PROVIDER_BAD_RESPONSE
    assert "invalid api key" in exc.value.message


async def test_dashscope_downloads_url_without_auth(monkeypatch):
    wav = _wav(0.2)

    async def fake_json(spec, method, url, **kwargs):
        assert url.endswith("/services/audio/tts/SpeechSynthesizer")
        return {
            "status_code": 200,
            "output": {"audio": {"url": "https://oss.example/a.wav", "data": ""}},
            "usage": {"characters": 2},
        }

    async def fake_bytes(spec, url):
        assert spec.api_key == "", "下载签名 URL 时不该带 Authorization"
        return wav, "audio/wav"

    monkeypatch.setattr(tts, "request_json", fake_json)
    monkeypatch.setattr(tts, "request_bytes", fake_bytes)
    result = await tts.synthesize(_spec("dashscope"), "你好", "Cherry")

    assert result.audio == wav
    assert result.duration_ms > 0
    assert result.estimated_duration is False


async def test_dashscope_long_text_is_split_then_merged(monkeypatch):
    wav = _wav(0.05)
    calls: list[str] = []

    async def fake_json(spec, method, url, **kwargs):
        text = kwargs["json"]["input"]["text"]
        calls.append(text)
        assert len(text) <= tts.DASHSCOPE_CHUNK
        return {"status_code": 200, "output": {"audio": {"url": "https://oss.example/a.wav"}}}

    async def fake_bytes(spec, url):
        return wav, "audio/wav"

    monkeypatch.setattr(tts, "request_json", fake_json)
    monkeypatch.setattr(tts, "request_bytes", fake_bytes)

    long_text = "这句话有标点。" * 100  # 800 字，必须切两段
    result = await tts.synthesize(_spec("dashscope"), long_text, "Cherry")

    assert len(calls) >= 2
    assert "".join(calls) == long_text
    assert tts.wav_duration_ms(result.audio) >= 90
    assert result.duration_ms > 0


async def test_custom_adapter_passes_headers_and_decodes_base64(monkeypatch):
    wav = _wav(0.1)
    captured: dict = {}

    async def fake_json(spec, method, url, **kwargs):
        captured.update({"url": url, "method": method, "kwargs": kwargs})
        return {"data": {"audio": base64.b64encode(wav).decode()}, "usage": {"chars": 5}}

    monkeypatch.setattr(tts, "request_json", fake_json)
    spec = _spec(
        "custom",
        adapter={
            "url": "{base}/tts",
            "method": "POST",
            "headers": {"X-Token": "{api_key}"},
            "body": {"voice": "{voice}", "text": "{text}"},
            "response": {"audio": "data.audio", "encoding": "base64", "chars": "usage.chars"},
        },
    )
    result = await tts.synthesize(spec, "五个字符", "v1")

    assert captured["url"] == "https://unit.example/api/v1/tts"
    assert captured["kwargs"]["headers"] == {"X-Token": "unit-key"}
    assert captured["kwargs"]["json"] == {"voice": "v1", "text": "五个字符"}
    assert result.audio == wav
    assert result.chars == 5


async def test_custom_adapter_without_config_is_rejected():
    with pytest.raises(AppError):
        await tts.synthesize(_spec("custom"), "你好", "v")


# --------------------------------------------------------------------------- #
# 克隆
# --------------------------------------------------------------------------- #
def test_supports_clone_only_for_two_providers():
    assert tts.supports_clone(_spec("dashscope"))
    assert tts.supports_clone(_spec("minimax"))
    assert not tts.supports_clone(_spec("openai"))
    assert not tts.supports_clone(_spec("custom"))


async def test_clone_rejects_unsupported_provider():
    with pytest.raises(AppError) as exc:
        await tts.clone(
            _spec("openai"),
            _wav(),
            mime="audio/wav",
            voice_name="旁白",
            voice_id="v1",
        )
    assert exc.value.code == ErrorCode.VOICE_CLONE_UNSUPPORTED


async def test_dashscope_clone_returns_deploying(monkeypatch):
    calls: list[dict] = []

    async def fake_json(spec, method, url, **kwargs):
        calls.append(kwargs["json"])
        action = kwargs["json"]["input"]["action"]
        if action == "create_voice":
            assert kwargs["json"]["input"]["audio"].startswith("data:audio/wav;base64,")
            assert kwargs["json"]["input"]["target_model"] == "qwen-audio-3.1-tts-plus"
            return {"output": {"voice_id": "qwen-audio-3.1-tts-plus-novel-abcd"}}
        return {"output": {"status": "DEPLOYING"}}

    monkeypatch.setattr(tts, "request_json", fake_json)
    result = await tts.clone(
        _spec("dashscope"),
        _wav(),
        mime="audio/wav",
        voice_name="旁白",
        voice_id="ignored",
        target_model="qwen-audio-3.1-tts-plus",
    )

    assert [call["input"]["action"] for call in calls] == ["create_voice", "query_voice"]
    assert result.status == "deploying"
    assert result.voice_id.startswith("qwen-audio")


def test_wav_duration_clamps_placeholder_header():
    data = bytearray(_wav(1.0))
    struct.pack_into("<I", data, 4, 0x3FFFFFFD)
    struct.pack_into("<I", data, 40, 0x3FFFFFFD)
    duration = tts.wav_duration_ms(bytes(data))
    assert 900 <= duration <= 1100


def test_dashscope_root_strips_full_endpoint():
    spec = ProviderSpec(
        kind="tts",
        protocol="dashscope",
        base_url="https://unit.example/api/v1/services/audio/tts/SpeechSynthesizer",
        api_key="k",
        model="m",
    )
    assert tts._dashscope_root(spec) == "https://unit.example/api/v1"


async def test_dashscope_design_returns_voice_and_preview(monkeypatch):
    audio = _wav()
    seen: dict = {}

    async def fake_json(spec, method, url, **kwargs):
        seen["url"] = url
        seen["json"] = kwargs["json"]
        return {
            "output": {
                "voice_id": "qwen-audio-3.1-tts-flash-vd-demo-abc",
                "target_model": "qwen-audio-3.1-tts-flash",
                "preview_audio": {
                    "data": base64.b64encode(audio).decode(),
                    "response_format": "wav",
                },
            }
        }

    monkeypatch.setattr(tts, "request_json", fake_json)
    result = await tts.design(
        _spec("dashscope"),
        prompt="低沉有磁性的中年男声",
        preview_text="各位听众朋友，大家好，欢迎收听本期节目。",
        prefix="demo",
        target_model="qwen-audio-3.1-tts-flash",
    )

    assert result.voice_id.endswith("-vd-demo-abc")
    assert result.audio == audio
    assert result.content_type == "audio/wav"
    assert seen["url"].endswith("/services/audio/tts/customization")
    assert seen["json"]["input"]["action"] == "create_voice"
    assert seen["json"]["input"]["voice_prompt"] == "低沉有磁性的中年男声"


async def test_minimax_design_decodes_hex_preview(monkeypatch):
    audio = _wav()

    async def fake_json(spec, method, url, **kwargs):
        assert url.endswith("/voice_design")
        assert kwargs["json"]["prompt"] == "温暖的成年女声"
        return {
            "voice_id": "ttv-voice-20261202-abc",
            "trial_audio": audio.hex(),
            "base_resp": {"status_code": 0, "status_msg": "success"},
        }

    monkeypatch.setattr(tts, "request_json", fake_json)
    result = await tts.design(
        _spec("minimax"),
        prompt="温暖的成年女声",
        preview_text="欢迎收听今天的节目。",
        prefix="demo",
    )
    assert result.voice_id == "ttv-voice-20261202-abc"
    assert result.audio == audio
    assert result.target_model == "unit-model"


async def test_minimax_clone_uploads_then_binds(monkeypatch):
    uploaded: dict = {}

    async def fake_multipart(spec, url, **kwargs):
        uploaded["url"] = url
        uploaded["purpose"] = kwargs["data"]["purpose"]
        return {"file": {"file_id": "file-123"}}

    async def fake_json(spec, method, url, **kwargs):
        uploaded["clone_url"] = url
        uploaded["body"] = kwargs["json"]
        return {"voice_id": "novel-voice", "base_resp": {"status_code": 0}}

    monkeypatch.setattr(tts, "request_multipart", fake_multipart)
    monkeypatch.setattr(tts, "request_json", fake_json)
    result = await tts.clone(
        _spec("minimax"),
        _wav(),
        mime="audio/wav",
        voice_name="旁白",
        voice_id="novel-voice",
    )

    assert uploaded["purpose"] == "voice_clone"
    assert uploaded["clone_url"].endswith("/voice_clone")
    assert uploaded["body"] == {"file_id": "file-123", "voice_id": "novel-voice"}
    assert result.status == "ok"
    assert result.voice_id == "novel-voice"


def test_custom_config_json_is_loadable():
    """提示词给用户之后，产出的 JSON 至少要能原样解析（schema 由 Pydantic 再校验）。"""
    config = json.dumps(
        {
            "method": "POST",
            "url": "https://api.example.com/v1/tts",
            "headers": {"Authorization": "Bearer {api_key}"},
            "body": {"model": "{model}", "text": "{text}", "voice": "{voice}"},
            "response": {"audio": "data.audio", "encoding": "hex"},
            "limits": {"max_chars_per_request": 2000},
        }
    )
    assert json.loads(config)["response"]["encoding"] == "hex"
