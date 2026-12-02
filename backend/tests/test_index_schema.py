"""索引层表结构：迁移真的建出来了，级联删除真的能一把清干净。

M1 踩过的坑：`PRAGMA foreign_keys` 是连接级开关，只建表那条连接开了没用，
所以这里坚持用真实 HTTP + 真实 SQLite 验证，而不是只看 DDL 文本。
"""

from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.core import paths
from app.db.session import init_db
from app.main import app

EXPECTED_TABLES = {
    "chunks",
    "chunk_vectors",
    "bm25_terms",
    "bm25_stats",
    "bm25_dict",
    "chapter_summaries",
    "entities",
    "entity_aliases",
    "task_jobs",
    "reading_progress",
    "providers",
    "scenes",
    "image_assets",
    "scene_cast",
}

EXPECTED_BOOK_COLUMNS = {
    "book_summary",
    "book_summary_vec",
    "book_summary_dim",
    "tags_json",
    "chunk_strategy",
}

NOVEL = "第一章 山雨\n\n山道走到尽头，雾就浓了。\n\n韩立把包袱换到左肩。\n"


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def _tables() -> set[str]:
    with sqlite3.connect(paths.db_path()) as conn:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    return {row[0] for row in rows}


def _columns(table: str) -> set[str]:
    with sqlite3.connect(paths.db_path()) as conn:
        rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return {row[1] for row in rows}


async def test_migration_creates_indexing_tables():
    await init_db()
    missing = EXPECTED_TABLES - _tables()
    assert not missing, f"迁移没建出这些表：{sorted(missing)}"


async def test_books_gains_catalog_layer_columns():
    await init_db()
    missing = EXPECTED_BOOK_COLUMNS - _columns("books")
    assert not missing, f"books 缺列：{sorted(missing)}"


async def test_cast_columns_exist():
    """M4 角色卡：entities 多了外貌/seed，scenes 多了「手动锁定」标记。"""
    await init_db()
    assert {"appearance", "image_seed"} <= _columns("entities")
    assert {"kind", "in_library", "locked", "reference_path"} <= _columns("entities")
    assert "cast_locked" in _columns("scenes")


def test_deleting_book_cascades_to_chunks_and_index_rows(client, wait_job):
    book = client.post(
        "/api/books",
        files={"file": ("级联.txt", (NOVEL + "级联专用").encode(), "text/plain")},
    ).json()
    chapter = client.get(f"/api/books/{book['id']}/chapters").json()[0]

    with sqlite3.connect(paths.db_path()) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(
            "INSERT INTO chunks (book_id, chapter_id, idx, text, seg_start, seg_end, char_count) "
            "VALUES (?, ?, 0, '测试块', 0, 1, 3)",
            (book["id"], chapter["id"]),
        )
        chunk_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            "INSERT INTO chunk_vectors (chunk_id, dim, vec, norm) VALUES (?, 2, ?, 1.0)",
            (chunk_id, b"\x00\x00\x80?\x00\x00\x00\x00"),
        )
        conn.execute(
            "INSERT INTO bm25_terms (token, kind, chunk_id, tf) VALUES ('测试', 'word', ?, 1)",
            (chunk_id,),
        )
        conn.execute(
            "INSERT INTO bm25_stats (book_id, kind, chunk_id, length) VALUES (?, 'word', ?, 1)",
            (book["id"], chunk_id),
        )
        conn.execute(
            "INSERT INTO chapter_summaries (chapter_id, book_id, summary) VALUES (?, ?, '梗概')",
            (chapter["id"], book["id"]),
        )
        conn.execute(
            "INSERT INTO reading_progress (book_id, chapter_id, chapter_idx) VALUES (?, ?, 0)",
            (book["id"], chapter["id"]),
        )
        conn.commit()

    response = client.delete(f"/api/books/{book['id']}")
    assert response.status_code == 202
    assert wait_job(client, response.json()["job_id"])["status"] == "done"

    with sqlite3.connect(paths.db_path()) as conn:
        for table, column in (
            ("chunks", "book_id"),
            ("bm25_stats", "book_id"),
            ("chapter_summaries", "book_id"),
            ("reading_progress", "book_id"),
        ):
            left = conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE {column} = ?", (book["id"],)
            ).fetchone()[0]
            assert left == 0, f"{table} 残留 {left} 行"
        # 靠 chunk_id 关联的两张表也要跟着走
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM chunk_vectors WHERE chunk_id = ?", (chunk_id,)
            ).fetchone()[0]
            == 0
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM bm25_terms WHERE chunk_id = ?", (chunk_id,)
            ).fetchone()[0]
            == 0
        )
