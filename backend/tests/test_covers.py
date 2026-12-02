"""书籍封面：上传、生成、删除，以及「封面不能被当成孤儿清掉」。"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app.core import paths
from app.db.models import Book, Budget, Provider, UsageEvent
from app.db.session import SessionLocal, init_db
from app.main import app
from app.schemas.providers import ProviderIn
from app.services import assets
from app.services import providers as provider_service

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64
PNG2 = b"\x89PNG\r\n\x1a\n" + b"1" * 64


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture(autouse=True)
async def _clean():
    """每个用例都从「没有图像供应商、没有预算」开始，生成才不会互相影响。"""
    await init_db()
    async with SessionLocal() as session:
        await session.execute(delete(Provider).where(Provider.kind == "image"))
        await session.execute(delete(Budget))
        await session.commit()
    yield
    await init_db()
    async with SessionLocal() as session:
        await session.execute(delete(Provider).where(Provider.kind == "image"))
        await session.commit()


def _make_book(client: TestClient) -> int:
    content = f"第一章 封面\n\n这是一段用来建书的正文。{uuid.uuid4().hex}\n".encode()
    response = client.post("/api/books", files={"file": ("封面测试.txt", content, "text/plain")})
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _cover_path(book_id: int) -> str:
    async with SessionLocal() as session:
        book = await session.get(Book, book_id)
        return book.cover_path if book is not None else ""


def test_upload_serves_and_replaces_old_cover(client: TestClient):
    book_id = _make_book(client)
    first = client.post(f"/api/books/{book_id}/cover", files={"file": ("a.png", PNG, "image/png")})
    assert first.status_code == 200, first.text
    url = first.json()["cover_url"]
    assert url.startswith(f"/api/books/{book_id}/cover/file?v=")

    served = client.get(url)
    assert served.status_code == 200
    assert served.headers["content-type"] == "image/png"

    second = client.post(
        f"/api/books/{book_id}/cover", files={"file": ("b.png", PNG2, "image/png")}
    )
    assert second.status_code == 200, second.text
    # 文件名带随机串：换封面 URL 就变，旧响应不会被浏览器复用
    assert second.json()["cover_url"] != url


def test_upload_rejects_non_image(client: TestClient):
    book_id = _make_book(client)
    response = client.post(
        f"/api/books/{book_id}/cover", files={"file": ("bad.png", b"not-an-image", "image/png")}
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "bad_request"


async def test_delete_cover_clears_file_and_record(client: TestClient):
    book_id = _make_book(client)
    uploaded = client.post(
        f"/api/books/{book_id}/cover", files={"file": ("a.png", PNG, "image/png")}
    ).json()
    relative = await _cover_path(book_id)
    assert relative and (paths.data_dir() / relative).exists()

    removed = client.delete(f"/api/books/{book_id}/cover")
    assert removed.status_code == 200
    assert removed.json()["cover_url"] is None
    assert not (paths.data_dir() / relative).exists()
    assert uploaded["cover_url"] is not None


async def test_generate_uses_image_provider_and_records_usage(client: TestClient, monkeypatch):
    from app.providers import image as image_provider
    from app.providers.image import ImageResult

    async with SessionLocal() as session:
        await provider_service.create_provider(
            session,
            ProviderIn(
                kind="image",
                name="封面测试模型",
                protocol="openai",
                base_url="http://127.0.0.1:8188/v1",
                model="moss-image-sft-turbo",
                api_key="local",
                capabilities={"text_to_image": True},
                is_default=True,
            ),
        )

    captured: dict[str, object] = {}

    async def fake_generate(spec, *, prompt, size, seed=None):
        captured.update(prompt=prompt, size=size)
        return ImageResult(data=PNG, model=spec.model, width=640, height=960)

    monkeypatch.setattr(image_provider, "generate", fake_generate)

    book_id = _make_book(client)
    response = client.post(
        f"/api/books/{book_id}/cover/generate", json={"description": "雨夜古镇，青石巷"}
    )
    assert response.status_code == 200, response.text
    assert response.json()["cover_url"]
    assert captured["size"] == "640x960"
    assert "雨夜古镇" in str(captured["prompt"])
    assert "no text" in str(captured["prompt"])

    async with SessionLocal() as session:
        event = await session.scalar(
            select(UsageEvent).where(
                UsageEvent.kind == "image",
                UsageEvent.ref_type == "book",
                UsageEvent.ref_id == book_id,
            )
        )
    assert event is not None


async def test_generate_without_provider_fails_cleanly(client: TestClient):
    book_id = _make_book(client)
    response = client.post(f"/api/books/{book_id}/cover/generate", json={"description": ""})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "capability_missing"


async def test_cover_is_not_reported_as_orphan(client: TestClient):
    book_id = _make_book(client)
    client.post(f"/api/books/{book_id}/cover", files={"file": ("a.png", PNG, "image/png")})
    relative = await _cover_path(book_id)

    async with SessionLocal() as session:
        result = await assets.scan_orphans(session)

    orphan_paths = {item["path"] for item in result["orphans"]}
    assert relative not in orphan_paths
