"""骨架可运行性验证：健康检查真的返回 JSON，且不泄露密钥。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app


def test_health_returns_json():
    with TestClient(app) as client:
        resp = client.get("/api/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["version"] == "0.1.0"
    assert set(body["providers"]) == {"llm", "embed", "rerank", "tts", "image"}


def test_health_never_leaks_secrets():
    with TestClient(app) as client:
        payload = client.get("/api/health").text
    low = payload.lower()
    for forbidden in ("api_key", "apikey", "password", "secret"):
        assert forbidden not in low


def test_root_endpoint():
    with TestClient(app) as client:
        body = client.get("/").json()
    assert body["name"] == "immersive-novel"


def test_openapi_is_served_under_api_prefix():
    with TestClient(app) as client:
        resp = client.get("/api/openapi.json")
    assert resp.status_code == 200
    assert "/api/health" in resp.json()["paths"]
