"""分句与朗读接口。分句规则是本项目的地基，必须表驱动覆盖（AGENTS.md §7）。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.tts import edge
from app.services.tts.split import classify, split_sentences

NOVEL = (
    "第一章 山雨\n\n山道走到尽头，雾就浓了。\n\n"
    "「来者何人。」声音从雾里传出来——不高，却把雨声压住了。\n\n"
    "第二章 夜灯\n\n两盏灯笼浮在半空。\n"
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("他走了。她没动。", ["他走了。", "她没动。"]),
        ("你说呢？我不知道！", ["你说呢？", "我不知道！"]),
        # 省略号是一个整体，不能被拆成两句
        ("等等……", ["等等……"]),
        # 破折号不是句末
        ("他没有说话——只是看着她。", ["他没有说话——只是看着她。"]),
        # 结尾没有标点也要自成一句
        ("最后一句没有句号", ["最后一句没有句号"]),
        # 引号收尾要粘在句子里
        ("「走吧。」他说。", ["「走吧。」", "他说。"]),
    ],
)
def test_split_sentences(text, expected):
    assert [s.text for s in split_sentences(text)] == expected


def test_sentence_ranges_point_back_to_text():
    text = "他走了。她没动！"
    for sentence in split_sentences(text):
        assert text[sentence.start : sentence.end] == sentence.text


def test_classify_dialogue_vs_narration():
    assert classify("「来者何人。」") == "dialogue"
    assert classify("“hello”") == "dialogue"
    assert classify("山道走到尽头。") == "narration"


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def _upload(client, tag: str) -> int:
    """每本书内容唯一，避开 SHA-256 去重。"""
    payload = f"{NOVEL}\n{tag}"
    resp = client.post(
        "/api/books",
        files={"file": (f"朗读书-{tag}.txt", payload.encode("utf-8"), "text/plain")},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def test_prepare_speech_creates_utterances(client):
    book_id = _upload(client, "prepare")
    resp = client.post(f"/api/books/{book_id}/chapters/0/speech")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["mode"] in {"edge", "browser"}
    assert len(body["utterances"]) >= 2
    # idx 必须从 0 连续递增，进度就靠它
    assert [u["idx"] for u in body["utterances"]] == list(range(len(body["utterances"])))
    # 句子区间必须落在段落内
    detail = client.get(f"/api/books/{book_id}/chapters/0").json()
    first = body["utterances"][0]
    segment = detail["segments"][first["seg_idx"]]
    assert segment["text"][first["char_start"] : first["char_end"]] == first["text"]


def test_prepare_speech_gives_on_demand_audio_url(client, monkeypatch):
    """即使还没合成，也要给前端按需合成地址；否则会退回浏览器系统女声。"""
    monkeypatch.setattr(edge, "available", lambda: True)
    book_id = _upload(client, "ondemand")
    body = client.post(f"/api/books/{book_id}/chapters/0/speech").json()
    assert body["mode"] == "edge"
    first = body["utterances"][0]
    assert first["ready"] is False
    # 地址带音色指纹：换音色后 URL 会变，浏览器不会拿旧音频顶包
    prefix = f"/api/utterances/{first['id']}/audio?v="
    assert first["audio_url"].startswith(prefix)
    assert len(first["audio_url"][len(prefix) :]) == 12


def test_prepare_speech_is_idempotent(client):
    book_id = _upload(client, "idem")
    first = client.post(f"/api/books/{book_id}/chapters/0/speech").json()
    second = client.post(f"/api/books/{book_id}/chapters/0/speech").json()
    assert [u["id"] for u in first["utterances"]] == [u["id"] for u in second["utterances"]]


def test_audio_is_synthesized_once_and_cached(client, monkeypatch):
    calls = {"n": 0}

    async def fake_synth(text: str, voice: str = "", rate: str = "+0%"):
        calls["n"] += 1
        return b"ID3-fake-mp3", 1234

    monkeypatch.setattr(edge, "available", lambda: True)
    monkeypatch.setattr(edge, "synthesize", fake_synth)

    book_id = _upload(client, "cache")
    speech = client.post(f"/api/books/{book_id}/chapters/0/speech").json()
    first = speech["utterances"][0]

    resp = client.get(f"/api/utterances/{first['id']}/audio")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("audio/mpeg")

    again = client.get(f"/api/utterances/{first['id']}/audio")
    assert again.status_code == 200
    assert calls["n"] == 1, "第二次应命中缓存，不应再合成"


def test_changing_voice_makes_cached_audio_stale(client, monkeypatch):
    """换音色后必须重合成：旧实现只看 audio_path 在不在，于是永远播上一个音色的声音。"""
    calls: list[str] = []

    async def fake_synth(text: str, voice: str = "", rate: str = "+0%"):
        calls.append(voice)
        return b"ID3-fake-mp3", 1234

    monkeypatch.setattr(edge, "available", lambda: True)
    monkeypatch.setattr(edge, "synthesize", fake_synth)

    book_id = _upload(client, "switch")
    first = client.post(f"/api/books/{book_id}/chapters/0/speech").json()["utterances"][0]
    assert client.get(first["audio_url"]).status_code == 200
    assert calls == [edge.DEFAULT_VOICE]

    # 同一句：现在应报告 ready，并且 URL 上的指纹不变（缓存有效）
    cached = client.post(f"/api/books/{book_id}/chapters/0/speech").json()["utterances"][0]
    assert cached["ready"] is True
    assert cached["audio_url"] == first["audio_url"]

    # 换旁白音色 → 旧音频作废，URL 的指纹跟着变，播放时才不会继续放旧声音
    narrator = client.get(f"/api/books/{book_id}/voices").json()["items"][0]
    resp = client.patch(f"/api/voices/{narrator['id']}", json={"voice_id": "zh-CN-XiaoxiaoNeural"})
    assert resp.status_code == 200, resp.text

    changed = client.post(f"/api/books/{book_id}/chapters/0/speech").json()["utterances"][0]
    assert changed["ready"] is False
    assert changed["audio_url"] != first["audio_url"]

    assert client.get(changed["audio_url"]).status_code == 200
    assert calls == [edge.DEFAULT_VOICE, "zh-CN-XiaoxiaoNeural"]


def test_speech_stats_reports_ready_sentences(client, monkeypatch):
    """目录加粗靠它：ready 必须是「当前音色已合成」，不是「有文件」。"""

    async def fake_synth(text: str, voice: str = "", rate: str = "+0%"):
        return b"ID3-fake-mp3", 1234

    monkeypatch.setattr(edge, "available", lambda: True)
    monkeypatch.setattr(edge, "synthesize", fake_synth)

    book_id = _upload(client, "stats")
    chapter_id = client.get(f"/api/books/{book_id}/chapters/0").json()["id"]
    first = client.post(f"/api/books/{book_id}/chapters/0/speech").json()["utterances"][0]

    before = client.get(f"/api/books/{book_id}/speech/stats").json()
    row = next(item for item in before if item["chapter_id"] == chapter_id)
    assert row["total"] >= 1
    assert row["ready"] == 0

    assert client.get(first["audio_url"]).status_code == 200

    after = client.get(f"/api/books/{book_id}/speech/stats").json()
    row = next(item for item in after if item["chapter_id"] == chapter_id)
    assert row["ready"] == 1


def test_audio_without_tts_returns_503(client, monkeypatch):
    monkeypatch.setattr(edge, "available", lambda: False)
    book_id = _upload(client, "notts")
    speech = client.post(f"/api/books/{book_id}/chapters/0/speech").json()
    target = speech["utterances"][0]

    resp = client.get(f"/api/utterances/{target['id']}/audio")
    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "provider_unavailable"


def test_audio_unknown_utterance(client):
    assert client.get("/api/utterances/999999/audio").status_code == 404


def test_tts_policy_is_per_book_and_inheritable(client):
    """朗读策略存在书里；inherit 表示清除覆盖、跟随全局。"""
    book_id = _upload(client, "policy")
    assert client.get(f"/api/books/{book_id}").json()["tts_policy"] is None

    resp = client.patch(f"/api/books/{book_id}/tts-policy", json={"policy": "edge"})
    assert resp.status_code == 200
    assert resp.json()["tts_policy"] == "edge"

    cleared = client.patch(f"/api/books/{book_id}/tts-policy", json={"policy": "inherit"})
    assert cleared.json()["tts_policy"] is None


def test_global_tts_policy_setting_roundtrip(client):
    before = client.get("/api/settings").json()["tts_playback_policy"]
    assert before in {"ask", "browser", "edge", "cloud"}

    updated = client.put("/api/settings", json={"tts_playback_policy": "browser"}).json()
    assert updated["tts_playback_policy"] == "browser"
    client.put("/api/settings", json={"tts_playback_policy": before})


def test_speech_engine_override_browser_and_edge(client, monkeypatch):
    """降级两条路：browser 不走服务端、也不计入待生成；edge 指向免费兜底端点。"""
    monkeypatch.setattr(edge, "available", lambda: True)
    book_id = _upload(client, "engine")

    browser = client.post(f"/api/books/{book_id}/chapters/0/speech?engine=browser").json()
    assert browser["utterances"]
    # 章节级 mode 必须跟着覆盖走：前端按它决定要不要去 /audio 取音频，
    # 若这里还写 edge，就会出现「浏览器音起头、两句话后转云端」。
    assert browser["mode"] == "browser"
    assert all(u["engine"] == "browser" and u["audio_url"] is None for u in browser["utterances"])
    assert browser["pending_count"] == 0
    assert browser["pending_chars"] == 0

    edge_body = client.post(f"/api/books/{book_id}/chapters/0/speech?engine=edge").json()
    assert edge_body["mode"] == "edge"
    assert all(u["engine"] == "edge" for u in edge_body["utterances"])
    assert all("engine=edge" in u["audio_url"] for u in edge_body["utterances"])
    # 一句都还没合成：整个章节都算「待预生成」
    assert edge_body["pending_count"] == len(edge_body["utterances"])
    assert edge_body["pending_chars"] == sum(len(u["text"]) for u in edge_body["utterances"])


def test_auto_engine_reports_pending_chars(client, monkeypatch):
    """默认档位下也要如实报「本章还差多少字没合成」，播放前弹窗靠它估价。"""
    monkeypatch.setattr(edge, "available", lambda: True)
    book_id = _upload(client, "pending")
    body = client.post(f"/api/books/{book_id}/chapters/0/speech").json()

    not_ready = [u for u in body["utterances"] if not u["ready"] and u["engine"] != "browser"]
    assert body["pending_count"] == len(not_ready)
    assert body["pending_chars"] == sum(len(u["text"]) for u in not_ready)
