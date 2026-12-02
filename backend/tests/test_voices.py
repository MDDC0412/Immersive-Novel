"""音色档案：默认旁白、绑定优先级、说话人识别、试听计费、克隆落库。

全部离线：Edge 与供应商合成都用 monkeypatch 替身。
"""

from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import delete, select

from app.core.errors import AppError, ErrorCode
from app.db.models import Book, Budget, Entity, Provider, UsageEvent, Utterance, VoiceProfile
from app.db.session import SessionLocal, init_db
from app.providers import tts as tts_provider
from app.providers.tts import CloneResult, DesignResult
from app.services import budget
from app.services.tts import voices as voice_service


@pytest.fixture(autouse=True)
async def _clean():
    await init_db()
    async with SessionLocal() as session:
        for model in (Utterance, VoiceProfile, UsageEvent, Entity, Provider, Budget, Book):
            await session.execute(delete(model))
        await session.commit()
    yield


async def _book(session) -> Book:
    book = Book(
        title="音色测试书",
        source_format="txt",
        file_path=f"uploads/{uuid.uuid4().hex}.txt",
        file_sha256=uuid.uuid4().hex,
    )
    session.add(book)
    await session.commit()
    await session.refresh(book)
    return book


async def _entity(session, book_id: int, name: str) -> Entity:
    entity = Entity(book_id=book_id, canonical_name=name, kind="person", in_library=True)
    session.add(entity)
    await session.commit()
    await session.refresh(entity)
    return entity


async def _tts_provider(session, *, pricing: dict | None = None) -> Provider:
    provider = Provider(
        kind="tts",
        name="unit-tts",
        protocol="minimax",
        base_url="https://unit.example/v1",
        model="speech-unit",
        pricing_json=json.dumps(pricing or {}),
        cost_class="paid",
    )
    session.add(provider)
    await session.commit()
    await session.refresh(provider)
    return provider


# --------------------------------------------------------------------------- #
# 档案
# --------------------------------------------------------------------------- #
async def test_ensure_defaults_creates_narrator_once():
    async with SessionLocal() as session:
        book = await _book(session)
        first = await voice_service.ensure_defaults(session, book.id)
        second = await voice_service.ensure_defaults(session, book.id)

    assert len(first) == 1
    assert first[0].role == "narrator"
    assert first[0].is_default is True
    assert [item.id for item in second] == [first[0].id]


async def test_create_bind_and_unique_entity_binding():
    async with SessionLocal() as session:
        book = await _book(session)
        entity = await _entity(session, book.id, "张三")
        first = await voice_service.create_profile(
            session, book.id, name="男主", entity_id=entity.id, voice_id="zh-CN-YunjianNeural"
        )
        second = await voice_service.create_profile(
            session, book.id, name="另一个", entity_id=entity.id, voice_id="zh-CN-YunxiNeural"
        )
        await session.refresh(first)

    assert first.entity_id is None, "同一个角色不该同时绑两个音色"
    assert second.entity_id == entity.id


async def test_custom_count_only_counts_provider_voices():
    async with SessionLocal() as session:
        book = await _book(session)
        provider = await _tts_provider(session)
        await voice_service.ensure_defaults(session, book.id)
        await voice_service.create_profile(
            session, book.id, name="云音色", provider_id=provider.id, voice_id="v1"
        )
        count = await voice_service.custom_count(session, book.id)
        profiles = await voice_service.list_profiles(session, book.id)

    assert count == 1
    assert len(profiles) == 2


async def test_update_refuses_cloud_voice_without_provider():
    async with SessionLocal() as session:
        book = await _book(session)
        narrator = (await voice_service.ensure_defaults(session, book.id))[0]
        with pytest.raises(AppError):
            await voice_service.update_profile(session, narrator, {"voice_id": "cloud-voice"})
        updated = await voice_service.update_profile(
            session, narrator, {"voice_id": "zh-CN-XiaoxiaoNeural"}
        )
    assert updated.voice_id == "zh-CN-XiaoxiaoNeural"


# --------------------------------------------------------------------------- #
# 解析优先级 + 说话人识别
# --------------------------------------------------------------------------- #
async def test_voice_priority_manual_then_speaker_then_narrator():
    async with SessionLocal() as session:
        book = await _book(session)
        narrator = (await voice_service.ensure_defaults(session, book.id))[0]
        entity = await _entity(session, book.id, "李四")
        bound = await voice_service.create_profile(
            session, book.id, name="李四的声音", entity_id=entity.id
        )
        manual = await voice_service.create_profile(session, book.id, name="临时")

        dialogue = Utterance(
            book_id=book.id, chapter_id=1, seg_idx=0, idx=0, text="「走。」", kind="dialogue"
        )
        dialogue.speaker_id = entity.id
        resolved = await voice_service.resolve_for_utterance(session, dialogue)
        assert resolved.id == bound.id

        dialogue.voice_profile_id = manual.id
        dialogue.voice_manual = True
        resolved = await voice_service.resolve_for_utterance(session, dialogue)
        assert resolved.id == manual.id

        narration = Utterance(
            book_id=book.id, chapter_id=1, seg_idx=0, idx=1, text="夜色很深。", kind="narration"
        )
        resolved = await voice_service.resolve_for_utterance(session, narration)
        assert resolved.id == narrator.id


def test_detect_speaker_from_adjacent_narration():
    rows = [
        {"text": "张三推门进来，说道：", "kind": "narration"},
        {"text": "「你来了。」", "kind": "dialogue"},
        {"text": "李四笑了笑，问道：", "kind": "narration"},
        {"text": "「他是谁？」", "kind": "dialogue"},
    ]
    mapping = {"张三": 1, "李四": 2}
    pattern = voice_service._build_name_pattern(list(mapping))

    assert voice_service.detect_speaker(rows, 1, pattern, mapping) == 1
    assert voice_service.detect_speaker(rows, 3, pattern, mapping) == 2
    assert voice_service.detect_speaker(rows, 0, pattern, mapping) is None


# --------------------------------------------------------------------------- #
# 合成、计费、预算
# --------------------------------------------------------------------------- #
async def test_edge_synthesis_is_free_and_billed_event(monkeypatch):
    async def fake_edge(text, voice_id):
        return b"ID3fake", 900

    monkeypatch.setattr(voice_service.edge, "available", lambda: True)
    monkeypatch.setattr(voice_service.edge, "synthesize", fake_edge)

    async with SessionLocal() as session:
        book = await _book(session)
        narrator = (await voice_service.ensure_defaults(session, book.id))[0]
        result = await voice_service.synthesize(
            session, profile=narrator, text="你好", book_id=book.id, action="tts_preview"
        )
        rows = list(await session.scalars(select(UsageEvent)))

    assert result.provider is None
    assert result.cost == 0.0
    assert result.duration_ms == 900
    assert len(rows) == 1
    assert rows[0].action == "tts_preview"
    assert rows[0].unit == "chars"


async def test_cloud_synthesis_records_cost(monkeypatch):
    async def fake_synth(spec, text, voice, **kwargs):
        return tts_provider.TtsResult(
            audio=b"ID3fake",
            content_type="audio/mpeg",
            duration_ms=1000,
            chars=len(text),
            model="speech-unit",
            estimated_duration=False,
        )

    monkeypatch.setattr(voice_service.tts_provider, "synthesize", fake_synth)

    async with SessionLocal() as session:
        book = await _book(session)
        provider = await _tts_provider(session, pricing={"per_1m_chars": 100.0})
        profile = await voice_service.create_profile(
            session, book.id, name="云端", provider_id=provider.id, voice_id="v1"
        )
        result = await voice_service.synthesize(
            session, profile=profile, text="十个字十个字十个字", book_id=book.id
        )
        event = await session.scalar(select(UsageEvent).order_by(UsageEvent.id.desc()))

    assert result.cost == pytest.approx(len("十个字十个字十个字") / 1_000_000 * 100)
    assert event is not None and event.cost == pytest.approx(result.cost)


async def test_budget_blocks_preview_for_paid_voice(monkeypatch):
    async def fake_synth(spec, text, voice, **kwargs):  # pragma: no cover - 不该被调用
        raise AssertionError("预算已拦住，不该真的合成")

    monkeypatch.setattr(voice_service.tts_provider, "synthesize", fake_synth)

    async with SessionLocal() as session:
        book = await _book(session)
        provider = await _tts_provider(session)
        profile = await voice_service.create_profile(
            session, book.id, name="云端", provider_id=provider.id, voice_id="v1"
        )
        session.add(
            budget.Budget(
                name="零预算",
                scope="global",
                period="month",
                amount=0.0,
                on_exceed="free_only",
            )
        )
        await session.commit()

        with pytest.raises(AppError) as exc:
            await voice_service.synthesize(
                session, profile=profile, text="试听", book_id=book.id, action="tts_preview"
            )
    assert exc.value.code == ErrorCode.BUDGET_EXCEEDED


# --------------------------------------------------------------------------- #
# 克隆
# --------------------------------------------------------------------------- #
async def test_clone_updates_profile_and_records_usage(monkeypatch):
    async def fake_clone(spec, audio, **kwargs):
        return CloneResult(voice_id="cloned-voice", status="ok", detail="完成")

    monkeypatch.setattr(tts_provider, "clone", fake_clone)

    async with SessionLocal() as session:
        book = await _book(session)
        provider = await _tts_provider(session)
        profile = await voice_service.create_profile(
            session, book.id, name="克隆音色", provider_id=provider.id
        )
        updated = await voice_service.clone(session, profile, data=b"RIFFfakewav", mime="audio/wav")
        event = await session.scalar(select(UsageEvent).order_by(UsageEvent.id.desc()))

    assert updated.clone_status == "ok"
    assert updated.voice_id == "cloned-voice"
    assert updated.clone_voice_id == "cloned-voice"
    assert updated.clone_audio_path.startswith("audio/")
    assert event is not None and event.action == "voice_clone"


async def test_clone_rejects_edge_profile():
    async with SessionLocal() as session:
        book = await _book(session)
        narrator = (await voice_service.ensure_defaults(session, book.id))[0]
        with pytest.raises(AppError) as exc:
            await voice_service.clone(session, narrator, data=b"x", mime="audio/wav")
    assert exc.value.code == ErrorCode.VOICE_CLONE_UNSUPPORTED


# --------------------------------------------------------------------------- #
# 接口
# --------------------------------------------------------------------------- #
async def test_voices_api_roundtrip():
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    async with SessionLocal() as session:
        book = await _book(session)
        book_id = book.id

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://unit") as client:
        listing = await client.get(f"/api/books/{book_id}/voices")
        assert listing.status_code == 200, listing.text
        body = listing.json()
        assert len(body["items"]) == 1
        assert body["items"][0]["role"] == "narrator"
        assert body["custom_count"] == 0

        created = await client.post(
            f"/api/books/{book_id}/voices",
            json={"name": "男主", "voice_id": "zh-CN-YunjianNeural"},
        )
        assert created.status_code == 201, created.text
        voice_id = created.json()["id"]

        patched = await client.patch(f"/api/voices/{voice_id}", json={"name": "男主角"})
        assert patched.status_code == 200
        assert patched.json()["name"] == "男主角"

        deleted = await client.delete(f"/api/voices/{voice_id}")
        assert deleted.status_code == 204


async def test_preview_api_returns_cost(monkeypatch):
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    async def fake_synth(spec, text, voice, **kwargs):
        return tts_provider.TtsResult(
            audio=b"ID3fake",
            content_type="audio/mpeg",
            duration_ms=1000,
            chars=len(text),
            model="speech-unit",
            estimated_duration=False,
        )

    monkeypatch.setattr(voice_service.tts_provider, "synthesize", fake_synth)

    async with SessionLocal() as session:
        book = await _book(session)
        provider = await _tts_provider(session, pricing={"per_1m_chars": 1000.0})
        profile = await voice_service.create_profile(
            session, book.id, name="云端", provider_id=provider.id, voice_id="v1"
        )
        voice_id = profile.id

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://unit") as client:
        response = await client.post(f"/api/voices/{voice_id}/preview", json={"text": "试听一句话"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["billed"] is True
    assert body["cost"] > 0
    assert body["chars"] == 5


def test_edge_voice_list_has_cantonese_pair():
    """浏览器不一定暴露粤语，但服务端 Edge 必须给出一对可用的粤语音色。"""
    from app.services.tts.voices import EDGE_VOICES

    ids = {voice_id for voice_id, _ in EDGE_VOICES}
    assert {"zh-HK-WanLungNeural", "zh-HK-HiuMaanNeural"} <= ids


async def test_design_updates_profile_and_preview(monkeypatch):
    await init_db()
    async with SessionLocal() as session:
        book = await _book(session)
        provider = await _tts_provider(session)
        profile = await voice_service.create_profile(
            session,
            book.id,
            name="设计音色",
            role="narrator",
            provider_id=provider.id,
            voice_id="",
        )

        async def fake_design(
            spec, *, prompt, preview_text, prefix, target_model="", language="zh"
        ):
            del spec, prompt, preview_text, prefix, target_model, language
            return DesignResult(
                voice_id="ttv-designed-1",
                audio=b"ID3-fake-mp3",
                content_type="audio/mpeg",
                target_model="speech-unit",
                detail="预览已生成",
            )

        monkeypatch.setattr(tts_provider, "design", fake_design)
        updated = await voice_service.design(
            session,
            profile,
            prompt="低沉有磁性的中年男声",
            preview_text="各位听众朋友，大家好，欢迎收听本期节目。",
        )

        assert updated.voice_id == "ttv-designed-1"
        assert updated.design_status == "ok"
        assert updated.design_prompt == "低沉有磁性的中年男声"
        assert updated.preview_path


async def test_browser_voice_profile_never_goes_to_server_synthesis():
    """浏览器音色存在 provider_id=null + browser: 前缀里，服务端只能拒绝合成。"""
    await init_db()
    async with SessionLocal() as session:
        book = await _book(session)
        profile = await voice_service.create_profile(
            session,
            book.id,
            name="浏览器康康",
            role="narrator",
            voice_id="browser:Microsoft Kangkang - Chinese (Simplified, PRC)",
        )
        assert voice_service.is_browser(profile)
        assert voice_service.browser_voice(profile).startswith("Microsoft Kangkang")

        with pytest.raises(AppError) as exc:
            await voice_service.synthesize(
                session, profile=profile, text="测试一句", book_id=book.id
            )
        assert exc.value.code == ErrorCode.BAD_REQUEST


async def test_auto_bound_voice_does_not_override_new_default():
    """合成时自动记下的 profile 不能锁死句子；换默认旁白后要跟着换。"""
    await init_db()
    async with SessionLocal() as session:
        book = await _book(session)
        old = (await voice_service.ensure_defaults(session, book.id))[0]
        browser = await voice_service.create_profile(
            session,
            book.id,
            name="浏览器康康",
            role="narrator",
            voice_id="browser:Microsoft Kangkang - Chinese (Simplified, PRC)",
        )
        utterance = Utterance(
            book_id=book.id,
            chapter_id=1,
            seg_idx=0,
            idx=0,
            text="这是旁白。",
            kind="narration",
            voice_profile_id=old.id,
            voice_manual=False,
        )
        await voice_service.update_profile(session, browser, {"is_default": True})
        resolved = await voice_service.resolve_for_utterance(session, utterance)
        assert resolved.id == browser.id
