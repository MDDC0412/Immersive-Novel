"""数据库会话与迁移。

迁移策略（AGENTS.md §4.3）：按文件名顺序执行 `db/migrations/*.sql`，
执行记录写进 `schema_migrations`，每个文件一个事务。
禁止用 `create_all` 作为正式迁移手段。
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from pathlib import Path

from sqlalchemy import event, text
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


@event.listens_for(_engine.sync_engine, "connect")
def _enable_sqlite_foreign_keys(dbapi_connection, connection_record) -> None:
    """每条连接都设好 PRAGMA。

    `PRAGMA foreign_keys` 是**连接级**开关，不是库级设置：只在建表那条连接上执行，
    连接池里的其它连接仍然是关的，于是 DDL 里写的 `ON DELETE CASCADE` 全等于没写。
    删书时索引行留下来就是这个原因（M1/M2 只靠 SQLAlchemy 的 ORM 级联碰巧没出问题）。

    WAL 是为了**并发**：任务队列会同时有几个 worker 读写同一份库，
    默认的 rollback journal 下读会挡住写、写会挡住读，很容易撞上 `database is locked`。
    WAL 允许读写并行，再把 busy_timeout 调大，让偶发冲突自动等待而不是直接报错。
    """
    del connection_record  # 事件签名要求，这里用不到
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.execute("PRAGMA busy_timeout=10000")
    cursor.close()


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
