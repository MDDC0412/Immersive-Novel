"""供应商体系：加密落库、打码出参、默认项唯一定律、体检失败可观察。

原则：涉及「密钥不许泄露」的断言一律直接查数据库文件，不信接口的自述。
"""

from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.config import settings
from app.core import paths
from app.core.crypto import decrypt, mask
from app.core.errors import AppError
from app.db.models import Provider
from app.db.seed import seed_providers
from app.db.session import SessionLocal, init_db
from app.main import app
from app.providers import llm as llm_provider
from app.providers import rerank as rerank_provider
from app.providers.base import ProviderSpec

SECRET = "sk-test-do-not-leak-0123456789"

LLM_BODY = {
    "kind": "llm",
    "name": "测试 LLM",
    "protocol": "openai",
    "base_url": "http://127.0.0.1:1/v1",
    "api_key": SECRET,
    "model": "test-model",
}


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def _enc_value(provider_id: int) -> str:
    """直接读库文件，拿到密文原值。"""
    with sqlite3.connect(paths.db_path()) as conn:
        row = conn.execute(
            "SELECT api_key_enc FROM providers WHERE id = ?", (provider_id,)
        ).fetchone()
    assert row is not None
    return str(row[0])


def _wipe(client, *kinds: str) -> None:
    """整个模块共用一个临时库，「第一个自动成为默认」这类用例必须先清场。"""
    for row in client.get("/api/providers").json():
        if row["kind"] in kinds:
            client.delete(f"/api/providers/{row['id']}")


# --------------------------------------------------------------------------- #
# 加密与打码
# --------------------------------------------------------------------------- #
def test_mask_hides_middle():
    assert mask("") == ""
    assert mask("short") == "****"
    assert mask(SECRET) == "sk-t****6789"


def test_api_key_never_leaves_in_plaintext(client):
    resp = client.post("/api/providers", json=LLM_BODY)
    assert resp.status_code == 201, resp.text
    assert SECRET not in resp.text
    body = resp.json()
    assert body["api_key_masked"] == mask(SECRET)
    assert body["has_api_key"] is True


def test_api_key_is_encrypted_at_rest(client):
    provider_id = client.post("/api/providers", json=LLM_BODY).json()["id"]
    stored = _enc_value(provider_id)
    assert stored != SECRET
    assert stored.startswith("gAAAAA")  # Fernet token 前缀
    assert decrypt(stored) == SECRET


def test_update_without_api_key_keeps_existing(client):
    provider_id = client.post("/api/providers", json=LLM_BODY).json()["id"]
    resp = client.patch(f"/api/providers/{provider_id}", json={"name": "改个名"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["name"] == "改个名"
    assert decrypt(_enc_value(provider_id)) == SECRET


def test_update_with_empty_api_key_clears(client):
    provider_id = client.post("/api/providers", json=LLM_BODY).json()["id"]
    resp = client.patch(f"/api/providers/{provider_id}", json={"api_key": ""})
    assert resp.status_code == 200
    assert resp.json()["has_api_key"] is False
    assert _enc_value(provider_id) == ""


# --------------------------------------------------------------------------- #
# 默认项
# --------------------------------------------------------------------------- #
def test_first_provider_becomes_default_and_only_one_stays(client):
    _wipe(client, "llm")
    first = client.post("/api/providers", json={**LLM_BODY, "name": "第一"}).json()
    second = client.post("/api/providers", json={**LLM_BODY, "name": "第二"}).json()
    assert first["is_default"] is True
    assert second["is_default"] is False

    moved = client.patch(f"/api/providers/{second['id']}", json={"is_default": True}).json()
    assert moved["is_default"] is True

    listed = client.get("/api/providers").json()
    defaults = [row for row in listed if row["kind"] == "llm" and row["is_default"]]
    assert len(defaults) == 1
    assert defaults[0]["id"] == second["id"]


def test_delete_default_promotes_heir(client):
    _wipe(client, "llm")
    a = client.post("/api/providers", json={**LLM_BODY, "name": "A"}).json()
    b = client.post("/api/providers", json={**LLM_BODY, "name": "B"}).json()
    assert a["is_default"] is True
    assert b["is_default"] is False

    assert client.delete(f"/api/providers/{a['id']}").status_code == 204
    listed = {row["id"]: row for row in client.get("/api/providers").json()}
    assert listed[b["id"]]["is_default"] is True


# --------------------------------------------------------------------------- #
# 校验
# --------------------------------------------------------------------------- #
def test_unknown_rerank_protocol_rejected(client):
    resp = client.post(
        "/api/providers",
        json={
            "kind": "rerank",
            "protocol": "bogus",
            "base_url": "https://example.com/v1",
            "model": "any",
        },
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "provider_invalid"


def test_llm_requires_model_name(client):
    resp = client.post(
        "/api/providers",
        json={"kind": "llm", "base_url": "http://127.0.0.1:1/v1", "model": "  "},
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "provider_invalid"


def test_base_url_must_be_http(client):
    resp = client.post(
        "/api/providers",
        json={"kind": "embed", "base_url": "ftp://x", "model": "m"},
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "provider_invalid"


def test_missing_provider_returns_404(client):
    resp = client.get("/api/providers/999999")
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "provider_not_found"


# --------------------------------------------------------------------------- #
# 体检
# --------------------------------------------------------------------------- #
def test_check_records_failure_and_degrades_capability(client):
    _wipe(client, "llm")
    # 必须让它成为默认项：能力总览看的是「默认供应商」的体检结果
    created = client.post(
        "/api/providers", json={**LLM_BODY, "name": "连不上", "is_default": True}
    ).json()
    assert created["is_default"] is True
    resp = client.post(f"/api/providers/{created['id']}/check")
    assert resp.status_code == 200, resp.text
    check = resp.json()["last_check"]
    assert check["ok"] is False
    assert check["error_code"] == "provider_unavailable"
    assert check["latency_ms"] is not None

    state = client.get("/api/capability").json()["providers"]["llm"]
    assert state["state"] == "degraded"
    assert "体检未通过" in state["detail"]


# --------------------------------------------------------------------------- #
# 重排四种协议：纯函数，不联网
# --------------------------------------------------------------------------- #
def _spec(protocol: str, base_url: str, kind: str = "rerank") -> ProviderSpec:
    return ProviderSpec(
        kind=kind, protocol=protocol, base_url=base_url, api_key="k", model="rerank-model"
    )


@pytest.mark.parametrize(
    ("protocol", "base_url", "expected_url", "flat"),
    [
        ("openai", "https://h/compatible-api/v1", "https://h/compatible-api/v1/reranks", True),
        ("siliconflow", "https://h/v1", "https://h/v1/rerank", True),
        ("cohere", "https://h/v1", "https://h/v1/rerank", True),
        (
            "dashscope",
            "https://h/api/v1",
            "https://h/api/v1/services/rerank/text-rerank/text-rerank",
            False,
        ),
    ],
)
def test_rerank_endpoint_per_protocol(protocol, base_url, expected_url, flat):
    spec = _spec(protocol, base_url)
    assert rerank_provider.endpoint(spec) == expected_url

    body = rerank_provider.build_body(spec, "问", ["一", "二"], top_n=2)
    if flat:
        assert body["query"] == "问"
        assert body["documents"] == ["一", "二"]
        assert body["top_n"] == 2
    else:
        assert body["input"] == {"query": "问", "documents": ["一", "二"]}
        assert body["parameters"]["top_n"] == 2
        assert body["parameters"]["return_documents"] is False


def test_rerank_parses_both_response_shapes():
    flat = {"results": [{"index": 1, "relevance_score": 0.2}, {"index": 0, "relevance_score": 0.9}]}
    native = {"output": {"results": [{"index": 0, "relevance_score": 0.9}]}}
    hits_flat, _ = rerank_provider.parse_rerank(flat)
    hits_native, _ = rerank_provider.parse_rerank(native)
    assert [hit.index for hit in hits_flat] == [0, 1]  # 按分数降序
    assert hits_native[0].score == pytest.approx(0.9)


def test_rerank_unknown_protocol_reports_clear_error():
    with pytest.raises(AppError) as exc:
        rerank_provider.endpoint(_spec("nope", "https://h/v1"))
    assert "不认识的重排协议" in exc.value.message


# --------------------------------------------------------------------------- #
# 模型能力上限：能识别就自动取，识别不到就留空让人填
# --------------------------------------------------------------------------- #
def test_parse_model_infos_reads_limits_when_present():
    infos = llm_provider.parse_model_infos(
        {
            "data": [
                {"id": "a", "context_length": 131072, "max_output_tokens": 8192},
                {
                    "id": "b",
                    "context_window": "32768",
                    "max_completion_tokens": "4096",
                },
                {"id": "c"},  # 网关只给 id 的情况
            ]
        }
    )
    by_id = {info.id: info for info in infos}
    assert by_id["a"].context_window == 131072
    assert by_id["a"].max_output_tokens == 8192
    assert by_id["b"].context_window == 32768
    assert by_id["b"].max_output_tokens == 4096
    assert by_id["c"].context_window is None
    assert by_id["c"].max_output_tokens is None


def test_limits_round_trip_through_api(client):
    """用户手填的上限要能存下、改掉、读回来。"""
    created = client.post(
        "/api/providers",
        json={**LLM_BODY, "name": "限长", "context_window": 131072, "max_output_tokens": 8192},
    ).json()
    assert created["context_window"] == 131072
    assert created["max_output_tokens"] == 8192

    updated = client.patch(
        f"/api/providers/{created['id']}", json={"max_output_tokens": 16384}
    ).json()
    assert updated["max_output_tokens"] == 16384
    assert updated["context_window"] == 131072  # 没传的那个不能被清掉

    fetched = client.get(f"/api/providers/{created['id']}").json()
    assert fetched["max_output_tokens"] == 16384


def test_limits_absent_means_unknown(client):
    created = client.post("/api/providers", json={**LLM_BODY, "name": "没填限长"}).json()
    assert created["context_window"] is None
    assert created["max_output_tokens"] is None


# --------------------------------------------------------------------------- #
# LLM 解析
# --------------------------------------------------------------------------- #
def test_parse_chat_reads_text_and_usage():
    spec = _spec("openai", "https://h/v1", kind="llm")
    result = llm_provider.parse_chat(
        {
            "model": "m1",
            "choices": [{"message": {"content": "可用"}}],
            "usage": {"prompt_tokens": 7, "completion_tokens": 3},
        },
        spec,
    )
    assert result.text == "可用"
    assert (result.tokens_in, result.tokens_out) == (7, 3)


def test_parse_chat_rejects_empty_content():
    spec = _spec("openai", "https://h/v1", kind="llm")
    with pytest.raises(Exception) as exc:
        llm_provider.parse_chat({"choices": [{"message": {"content": "   "}}]}, spec)
    assert "空内容" in str(exc.value)


def test_parse_chat_rejects_unknown_shape():
    spec = _spec("openai", "https://h/v1", kind="llm")
    with pytest.raises(AppError) as exc:
        llm_provider.parse_chat({"unexpected": True}, spec)
    assert exc.value.code == "provider_bad_response"


# --------------------------------------------------------------------------- #
# 思考模式控制：两套字段，别混着发
# --------------------------------------------------------------------------- #
def _llm_body(reasoning):
    spec = _spec("openai", "https://h/v1", kind="llm")
    return llm_provider.build_body(spec, [{"role": "user", "content": "hi"}], reasoning=reasoning)


def test_reasoning_disabled_uses_thinking_field():
    body = _llm_body("disabled")
    assert body["thinking"] == {"type": "disabled"}
    assert "reasoning_effort" not in body


@pytest.mark.parametrize("level", ["low", "high", "max"])
def test_reasoning_effort_levels(level):
    body = _llm_body(level)
    assert body["reasoning_effort"] == level
    assert "thinking" not in body


def test_reasoning_default_sends_neither_field():
    body = _llm_body("default")
    assert "thinking" not in body
    assert "reasoning_effort" not in body


def test_parse_chat_surfaces_reasoning_tokens():
    """用量里要能看见思考花了多少 token——成本预估与调参都靠它。"""
    spec = _spec("openai", "https://h/v1", kind="llm")
    result = llm_provider.parse_chat(
        {
            "choices": [{"message": {"content": "可用"}}],
            "usage": {
                "prompt_tokens": 7,
                "completion_tokens": 40,
                "completion_tokens_details": {"reasoning_tokens": 32},
            },
        },
        spec,
    )
    assert result.reasoning_tokens == 32


# --------------------------------------------------------------------------- #
# Embedding 分批：条数与字符数都要管
# --------------------------------------------------------------------------- #
def test_embed_batches_respect_item_limit():
    from app.providers import embed as embed_provider

    texts = ["短文本"] * 40
    batches = embed_provider.make_batches(texts)
    assert all(len(batch) <= embed_provider.MAX_BATCH_ITEMS for batch in batches)
    assert sum(len(batch) for batch in batches) == 40


def test_embed_batches_respect_char_limit():
    """一次发 64 个 400 字的块会被上游 400 掉（实测），必须按字符数也切。"""
    from app.providers import embed as embed_provider

    texts = ["字" * 400] * 32
    batches = embed_provider.make_batches(texts)
    for batch in batches:
        assert sum(len(text) for text in batch) <= embed_provider.MAX_BATCH_CHARS
    assert sum(len(batch) for batch in batches) == 32


def test_embed_batches_keep_single_huge_text_whole():
    from app.providers import embed as embed_provider

    huge = "字" * (embed_provider.MAX_BATCH_CHARS * 2)
    batches = embed_provider.make_batches([huge, "短文"])
    assert batches[0] == [huge], "超长单条自己成一批，不能切碎（切了语义就毁了）"
    assert sum(len(batch) for batch in batches) == 2


# --------------------------------------------------------------------------- #
# 首启种子（用 image / tts 这两类，避免和上面 llm 用例互相污染）
# --------------------------------------------------------------------------- #
async def test_seed_writes_once_and_encrypts(monkeypatch):
    await init_db()
    monkeypatch.setattr(settings, "seed_image_base_url", "http://127.0.0.1:1/v1")
    monkeypatch.setattr(settings, "seed_image_api_key", SECRET)
    monkeypatch.setattr(settings, "seed_image_model", "seed-image-model")

    async with SessionLocal() as session:
        await seed_providers(session)
        await seed_providers(session)  # 再来一次不该重复写
        rows = (
            await session.execute(
                text(
                    "SELECT model, api_key_enc FROM providers "
                    "WHERE kind = 'image' AND model = 'seed-image-model'"
                )
            )
        ).all()

    assert len(rows) == 1
    assert decrypt(rows[0][1]) == SECRET


async def test_seed_does_not_override_manual_config(monkeypatch):
    await init_db()
    async with SessionLocal() as session:
        session.add(
            Provider(
                kind="tts",
                name="手工配置",
                protocol="openai",
                base_url="https://manual.example/v1",
                model="hand-made",
                is_default=True,
            )
        )
        await session.commit()

    monkeypatch.setattr(settings, "seed_tts_base_url", "https://from-env.example/v1")
    monkeypatch.setattr(settings, "seed_tts_model", "from-env")
    monkeypatch.setattr(settings, "seed_tts_api_key", SECRET)

    async with SessionLocal() as session:
        await seed_providers(session)
        models = list(await session.scalars(select(Provider.model).where(Provider.kind == "tts")))

    assert "hand-made" in models
    assert "from-env" not in models
