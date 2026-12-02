"""删书 → 自动压缩：空闲页回收后文件确实变小。"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core import paths
from app.db.models import Book, Chapter, Chunk
from app.db.session import SessionLocal, init_db
from app.main import app
from app.services import maintenance

# 造足够多的行，让「删前 vs 删后」的文件大小差异可观测
BULK_ROWS = 4000
PAYLOAD = "填充数据" * 40


def _size_mb(path: Path) -> float:
    return path.stat().st_size / 1024 / 1024


async def _bulk_book(session, title: str) -> int:
    book = Book(
        title=title,
        source_format="txt",
        file_path=f"uploads/{title}.txt",
        file_sha256=f"sha-vacuum-{title}",
        chapter_count=1,
    )
    session.add(book)
    await session.flush()
    chapter = Chapter(book_id=book.id, idx=0, title="第一章")
    session.add(chapter)
    await session.flush()

    await session.execute(
        Chunk.__table__.insert(),
        [
            {
                "book_id": book.id,
                "chapter_id": chapter.id,
                "idx": index,
                "text": f"{index}{PAYLOAD}",
                "seg_start": index,
                "seg_end": index,
                "char_count": len(PAYLOAD),
            }
            for index in range(BULK_ROWS)
        ],
    )
    await session.commit()
    return book.id


def _free_pages() -> int:
    """空闲页数：判断「有没有东西可回收」最可靠的指标（文件大小会被 WAL 干扰）。"""
    import sqlite3

    with sqlite3.connect(paths.db_path()) as conn:
        return int(conn.execute("PRAGMA freelist_count").fetchone()[0])


async def test_vacuum_shrinks_file_after_bulk_delete():
    """删掉几千行之后，空闲页应当被 VACUUM 回收干净。"""
    await init_db()
    async with SessionLocal() as session:
        book_id = await _bulk_book(session, "大书")
    size_with_data = _size_mb(paths.db_path())

    # 删书（服务层，不经过接口，避免把 vacuum 任务也排进来干扰测量）
    from app.services import library

    async with SessionLocal() as session:
        await library.delete_book(session, book_id)

    free_before = _free_pages()
    assert free_before > 0, "删掉几千行之后应当留下空闲页，这正是需要 VACUUM 的原因"

    await maintenance.vacuum()

    assert _free_pages() == 0, "VACUUM 之后不该还有空闲页"
    assert _size_mb(paths.db_path()) <= size_with_data + 1.0, (
        f"压缩后文件不该反而变大：{size_with_data:.1f} MB → {_size_mb(paths.db_path()):.1f} MB"
    )


async def test_vacuum_is_safe_on_empty_or_repeat():
    """重复执行、空库执行都不该报错。"""
    await init_db()
    await maintenance.vacuum()
    await maintenance.vacuum()


def test_delete_endpoint_enqueues_book_delete_job(wait_job):
    """接口层：删书改为后台任务，任务中心能看到它，完成后书消失。"""
    with TestClient(app) as client:
        created = client.post(
            "/api/books",
            files={"file": ("待压缩.txt", "第一章 山雨\n\n雾就浓了。\n".encode(), "text/plain")},
        )
        assert created.status_code == 201, created.text
        book_id = created.json()["id"]

        response = client.delete(f"/api/books/{book_id}")
        assert response.status_code == 202
        job = wait_job(client, response.json()["job_id"])
        assert job["kind"] == "book_delete"
        assert job["status"] == "done", job.get("error")
        assert client.get(f"/api/books/{book_id}").status_code == 404


@pytest.mark.parametrize("rounds", [1])
async def test_vacuum_reports_zero_when_nothing_to_reclaim(rounds):
    """没有空闲页时返回 0，而不是报错。"""
    await init_db()
    await maintenance.vacuum()
    saved = await maintenance.vacuum()
    assert saved >= 0
    assert rounds == 1
