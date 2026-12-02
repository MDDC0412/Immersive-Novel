"""数据库维护：删书之后把空出来的磁盘空间还回去。

为什么需要：SQLite 删行只是把页面标成「可复用」，**文件不会变小**。
删掉一本 40 MB 的书，`app.db` 还是 40 MB 那么大——单用户本地应用里这很容易越攒越大。

为什么不用 `PRAGMA auto_vacuum = FULL`：
它会在**每次提交**时搬页面，索引 2000 个块那种批量写入会被明显拖慢。
`INCREMENTAL` 只能回收文件末尾的空闲页，且必须在建表前开启（或先整库 VACUUM 一次才能切换）。
删书是低频操作，所以选了「删完跑一次 VACUUM」这条：**低频、一次到位、不拖累平时写入**。

为什么放在后台任务里而不是删书接口里同步执行：
VACUUUM 要重写整个文件，121 MB 约一两秒，几个 GB 的书库就是十几秒，而且临时需要约两倍磁盘。
让 `DELETE /api/books/{id}` 立刻返回、压缩随后在队列里跑，界面上不会「点了删除转圈十秒」。
"""

from __future__ import annotations

import asyncio
import logging

import aiosqlite

from app.core import paths
from app.db.models import TaskJob
from app.workers.queue import register, report

logger = logging.getLogger("novel.maintenance")

KIND_VACUUM = "vacuum"

# VACUUM 需要独占访问；并发写入时可能撞锁，重试几次即可
RETRY_ROUNDS = 5
RETRY_SLEEP = 1.0


def _db_bytes() -> int:
    """数据库实际占用 = 主库 + WAL。WAL 模式下只量 app.db 会漏掉未 checkpoint 的部分。"""
    total = 0
    for suffix in ("", "-wal"):
        candidate = paths.db_path().with_name(paths.db_path().name + suffix)
        if candidate.exists():
            total += candidate.stat().st_size
    return total


async def vacuum() -> int:
    """压缩数据库文件，返回回收的字节数。

    用独立的 aiosqlite 连接（不经过 SQLAlchemy 连接池）：VACUUM 不能在事务里跑，
    而 ORM 会话默认处在事务中，绕开它最省事。

    WAL 模式下还要再 checkpoint 一次：VACUUM 的新内容先进 `-wal`，
    不做 checkpoint 的话主库文件看起来一点没小（实测踩到）。
    """
    before = _db_bytes()
    path = paths.db_path()

    for attempt in range(1, RETRY_ROUNDS + 1):
        try:
            async with aiosqlite.connect(path) as db:
                # 游标必须显式关掉：aiosqlite 上一条语句的游标没释放时，
                # VACUUM 会报 "cannot VACUUM - SQL statements in progress"（实测踩到）
                await (await db.execute("PRAGMA busy_timeout=10000")).close()
                await (await db.execute("VACUUM")).close()
                await (await db.execute("PRAGMA wal_checkpoint(TRUNCATE)")).close()
                await db.commit()
            break
        except aiosqlite.OperationalError as exc:
            if attempt >= RETRY_ROUNDS:
                logger.warning("数据库压缩放弃（重试 %d 次仍失败）：%s", attempt, exc)
                return 0
            await asyncio.sleep(RETRY_SLEEP)

    after = _db_bytes()
    saved = max(0, before - after)
    logger.info(
        "数据库压缩完成：%.1f MB → %.1f MB（回收 %.1f MB）",
        before / 1024 / 1024,
        after / 1024 / 1024,
        saved / 1024 / 1024,
    )
    return saved


async def handle_vacuum(session, job: TaskJob) -> None:
    """队列里的 vacuum 任务。删书时自动排入，也可以手动触发。"""
    await report(session, job, progress=10, stage="vacuum", detail="重写数据库文件")
    await vacuum()
    await report(session, job, progress=95, stage="checkpoint", detail="WAL checkpoint")


async def enqueue_vacuum(request, session) -> None:
    """删书后排队压缩。**失败不影响删书本身**——空间早晚能回收，删书不能因此失败。"""
    queue = getattr(request.app.state, "jobs", None)
    if queue is None:  # 没走 lifespan（例如测试里直接调 service）
        return
    try:
        await queue.enqueue(session, KIND_VACUUM, priority=2)
    except Exception as exc:
        logger.warning("压缩任务入队失败（不影响删书）：%s", exc)


def install() -> None:
    """注册维护类任务。由 lifespan 在 queue.start() 之前调用。"""
    register(KIND_VACUUM, handle_vacuum)
