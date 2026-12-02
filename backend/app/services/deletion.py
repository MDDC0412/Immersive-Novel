"""删书后台任务。

为什么改成后台任务（2026-12-01 用户反馈）：
- 删一本 1000+ 章的书要重算 BM25 的 df、删几万行、再 VACUUM，同步接口会让按钮
  「转好几秒」，书却还停在书架上；
- 现在接口立刻返回 `job_id`，书架在书卡下面画进度条，任务中心也能看到；
- 任务本身 `book_id=None`（挂 book_id 会被级联删掉），靠 `ref_id` 指向书，
  `payload.title` 让书删完之后任务名还看得懂。
"""

from __future__ import annotations

import asyncio
import logging

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Book, TaskJob
from app.services import library, maintenance
from app.workers.queue import register, report

logger = logging.getLogger("novel.deletion")

KIND_BOOK_DELETE = "book_delete"
# 等该书的运行中任务结束，避免「一边删书一边还有 worker 在写它的章节」
WAIT_ROUNDS = 30
WAIT_SECONDS = 1.0


async def _wait_running(session: AsyncSession, book_id: int) -> None:
    for _ in range(WAIT_ROUNDS):
        running = int(
            await session.scalar(
                select(func.count(TaskJob.id)).where(
                    TaskJob.book_id == book_id, TaskJob.status == "running"
                )
            )
            or 0
        )
        if not running:
            return
        await asyncio.sleep(WAIT_SECONDS)


async def _restore_status(session: AsyncSession, book_id: int) -> None:
    book = await session.get(Book, book_id)
    if book is not None and book.status == "deleting":
        book.status = "ready"
        await session.commit()


async def handle_book_delete(session: AsyncSession, job: TaskJob) -> None:
    book_id = job.ref_id
    if not book_id:
        return

    await report(session, job, progress=2, stage="wait", detail="等待该书的运行中任务结束")
    await _wait_running(session, book_id)

    async def on_step(progress: int, text: str) -> None:
        await report(session, job, progress=progress, stage="delete", detail=text)

    try:
        await library.delete_book(session, book_id, on_step=on_step)
        await report(session, job, progress=95, stage="vacuum", detail="压缩数据库，回收磁盘")
        await maintenance.vacuum()
    except Exception:
        # 删到一半失败：书还在就恢复成可读，别让它永远卡在 deleting
        await _restore_status(session, book_id)
        raise
    logger.info("书 %s 删除完成（任务 %s）", book_id, job.id)


def install() -> None:
    register(KIND_BOOK_DELETE, handle_book_delete)
