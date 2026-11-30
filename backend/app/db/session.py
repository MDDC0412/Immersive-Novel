"""数据库会话与迁移。

迁移策略（AGENTS.md §4.3）：按文件名顺序执行 `db/migrations/*.sql`，
执行记录写进 `schema_migrations`，每个文件一个事务。
禁止用 `create_all` 作为正式迁移手段。
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core import paths
from app.db.models import Base

logger = logging.getLogger("novel.db")

MIGRATIONS_DIR = Path(__file__).parent / "migrations"

_engine = create_async_engine(
    f"sqlite+aiosqlite:///{paths.db_path()}",
    echo=False,
    pool_pre_ping=True,
)

SessionLocal = async_sessionmaker(_engine, class_=AsyncSession, expire_on_commit=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI 依赖。"""
    async with SessionLocal() as session:
        yield session


def _migration_files() -> list[Path]:
    return sorted(MIGRATIONS_DIR.glob("*.sql"))


async def init_db() -> None:
    """启动时调用：建迁移表 → 按序执行未应用的脚本。"""
    paths.ensure_dirs()
    async with _engine.begin() as conn:
        await conn.execute(
            text(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "version TEXT PRIMARY KEY, applied_at DATETIME NOT NULL)"
            )
        )
        rows = (await conn.execute(text("SELECT version FROM schema_migrations"))).all()
        applied = {row[0] for row in rows}

        for path in _migration_files():
            version = path.stem
            if version in applied:
                continue
            sql = path.read_text(encoding="utf-8")
            # 一个迁移一个事务，失败即整体回滚，不留半截结构
            async with _engine.begin() as conn2:
                for statement in _split_sql(sql):
                    await conn2.execute(text(statement))
                await conn2.execute(
                    text("INSERT INTO schema_migrations (version, applied_at) VALUES (:v, :t)"),
                    {"v": version, "t": _now()},
                )
            logger.info("applied migration %s", version)


def _now() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).isoformat()


def _split_sql(sql: str) -> list[str]:
    """极简 SQL 拆分：去掉整行注释，按分号切。迁移文件里不写存储过程，够用。"""
    lines = []
    for line in sql.splitlines():
        stripped = line.strip()
        if stripped.startswith("--") or not stripped:
            continue
        lines.append(line)
    body = "\n".join(lines)
    return [stmt.strip() for stmt in body.split(";") if stmt.strip()]


async def create_all_for_tests() -> None:
    """仅测试用：直接建表，跳过迁移链。"""
    async with _engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def dispose_engine() -> None:
    await _engine.dispose()
