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
    assert first["audio_url"] == f"/api/utterances/{first['id']}/audio"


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
