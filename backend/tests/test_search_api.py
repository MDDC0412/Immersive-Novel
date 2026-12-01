"""检索接口与剧透边界。

AGENTS.md §7 必测清单里的「剧透过滤（陪读模式下跨章提问）」在这里。
拆成两组：接口形态走 HTTP，剧透边界直接测 service 的判定逻辑。
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.api.search import resolve_chapter_limit
from app.db.models import Book, Chapter
from app.db.session import SessionLocal, init_db
from app.main import app
from app.services import progress as progress_service


async def _book_with_chapters(session, title: str, chapters: int = 3) -> int:
    book = Book(
        title=title,
        source_format="txt",
        file_path=f"uploads/{title}.txt",
        file_sha256=f"sha-search-{title}",
        chapter_count=chapters,
    )
    session.add(book)
    await session.flush()
    for index in range(chapters):
        session.add(Chapter(book_id=book.id, idx=index, title=f"第{index + 1}章"))
    await session.commit()
    return book.id


# --------------------------------------------------------------------------- #
# 剧透边界
# --------------------------------------------------------------------------- #
async def test_analysis_mode_has_no_limit():
    await init_db()
    async with SessionLocal() as session:
        book_id = await _book_with_chapters(session, "分析模式书")
        limit, notes = await resolve_chapter_limit(
            session, book_id=book_id, mode="analysis", override=None
        )
    assert limit is None
    assert notes == []


async def test_companion_mode_follows_reading_progress():
    await init_db()
    async with SessionLocal() as session:
        book_id = await _book_with_chapters(session, "陪读书")
        await progress_service.save_progress(session, book_id, chapter_idx=1)
        limit, notes = await resolve_chapter_limit(
            session, book_id=book_id, mode="companion", override=None
        )
    assert limit == 1, "陪读模式必须按阅读进度限制章号"
    assert notes == []


async def test_companion_mode_without_progress_is_strict():
    """没有进度时按第 0 章处理：宁严勿松，否则一上来就能问到结局。"""
    await init_db()
    async with SessionLocal() as session:
        book_id = await _book_with_chapters(session, "无进度书")
        limit, notes = await resolve_chapter_limit(
            session, book_id=book_id, mode="companion", override=None
        )
    assert limit == 0
    assert "no_progress" in notes


async def test_explicit_override_wins():
    await init_db()
    async with SessionLocal() as session:
        book_id = await _book_with_chapters(session, "覆盖书")
        await progress_service.save_progress(session, book_id, chapter_idx=1)
        limit, _ = await resolve_chapter_limit(
            session, book_id=book_id, mode="companion", override=2
        )
    assert limit == 2


async def test_global_mode_has_no_limit():
    await init_db()
    async with SessionLocal() as session:
        limit, notes = await resolve_chapter_limit(
            session, book_id=None, mode="companion", override=None
        )
    assert limit is None
    assert notes == []


# --------------------------------------------------------------------------- #
# 接口形态（不依赖索引：没有块时也必须是合法响应，而不是报错）
# --------------------------------------------------------------------------- #
def test_search_endpoint_shape():
    with TestClient(app) as client:
        resp = client.post("/api/search", json={"query": "随便问一句", "mode": "analysis", "k": 3})
        assert resp.status_code == 200, resp.text
        body = resp.json()

    assert body["query"] == "随便问一句"
    assert body["mode"] == "analysis"
    assert isinstance(body["hits"], list)
    assert isinstance(body["steps"], list)
    # 没有配置模型时必须明确标降级，而不是静默给个空结果
    assert "embed" in body["degraded"]


def test_search_rejects_empty_query():
    with TestClient(app) as client:
        resp = client.post("/api/search", json={"query": "", "mode": "analysis"})
    assert resp.status_code == 422
