"""书架全链路：上传 → 列表 → 章节 → 删除，走真实 HTTP 与真实 SQLite。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app

NOVEL = (
    "第一章 山雨\n\n山道走到尽头，雾就浓了。\n\n韩立把包袱换到左肩。\n\n"
    "第二章 夜灯\n\n两盏灯笼浮在半空。\n\n第三章 山门\n\n「来者何人。」\n"
)


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def _upload(client, name: str, text: str, ext: str = "txt"):
    return client.post(
        "/api/books",
        files={"file": (name, text.encode("utf-8"), "text/plain")},
    )


def test_upload_returns_book_with_chapters(client):
    resp = _upload(client, "凡人修仙传.txt", NOVEL)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["chapter_count"] == 3
    assert body["source_format"] == "txt"
    assert body["total_chars"] > 0
    assert body["title"] == "第一章 山雨"


def test_duplicate_upload_is_rejected(client):
    _upload(client, "重复.txt", NOVEL + "尾巴")
    resp = _upload(client, "重复.txt", NOVEL + "尾巴")
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "duplicate_book"


def test_list_and_get(client):
    _upload(client, "列表书.txt", NOVEL + "列表")
    listed = client.get("/api/books").json()
    assert len(listed) >= 1
    book = listed[0]
    detail = client.get(f"/api/books/{book['id']}")
    assert detail.status_code == 200
    assert detail.json()["id"] == book["id"]


def test_chapters_and_segments_have_anchors(client):
    book = _upload(client, "章节书.txt", NOVEL + "章节").json()
    chapters = client.get(f"/api/books/{book['id']}/chapters").json()
    assert [c["idx"] for c in chapters] == list(range(len(chapters)))

    detail = client.get(f"/api/books/{book['id']}/chapters/0").json()
    assert detail["segments"], "章节应有段落"
    # 锚点必须单调递增且指向文本内部
    offsets = [s["char_offset"] for s in detail["segments"]]
    assert offsets == sorted(offsets)
    assert all(seg["text"] for seg in detail["segments"])


def test_rename_chapter(client):
    book = _upload(client, "改名书.txt", NOVEL + "改名").json()
    resp = client.patch(f"/api/books/{book['id']}/chapters/0", json={"title": "改过的标题"})
    assert resp.status_code == 200
    assert resp.json()["title"] == "改过的标题"
    assert resp.json()["split_source"] == "manual"


def test_rebuild_chapters_merges(client):
    book = _upload(client, "合并书.txt", NOVEL + "合并").json()
    chapters = client.get(f"/api/books/{book['id']}/chapters").json()
    merged = client.put(
        f"/api/books/{book['id']}/chapters",
        json={"ranges": [{"title": "合章", "start": 0, "end": 10_000}]},
    )
    assert merged.status_code == 200
    assert merged.json()["chapter_count"] == 1
    assert chapters, "重建前应有原始章节"


def test_delete_cascades(client, wait_job):
    book = _upload(client, "待删书.txt", NOVEL + "待删").json()
    resp = client.delete(f"/api/books/{book['id']}")
    assert resp.status_code == 202
    job = wait_job(client, resp.json()["job_id"])
    assert job["status"] == "done"
    assert job["progress"] == 100
    assert job["ref_label"] == f"删除《{book['title']}》"
    assert client.get(f"/api/books/{book['id']}").status_code == 404
    assert client.get(f"/api/books/{book['id']}/chapters").status_code == 404


def test_unsupported_format_is_actionable(client):
    resp = client.post("/api/books", files={"file": ("book.pdf", b"%PDF-1.4", "application/pdf")})
    assert resp.status_code == 400
    body = resp.json()["error"]
    assert body["code"] == "unsupported_format"
    assert "txt" in body["detail"]


def test_empty_file_rejected(client):
    resp = client.post("/api/books", files={"file": ("empty.txt", b"", "text/plain")})
    assert resp.status_code == 400


def test_capability_endpoint(client):
    body = client.get("/api/capability").json()
    assert set(body["providers"]) == {"llm", "embed", "rerank", "tts", "image"}
    assert "txt" in body["parsing"]["formats"]
    assert body["parsing"]["doc_state"] in {"ready", "missing"}
