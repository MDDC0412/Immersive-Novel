"""CPU 进程池。

硬约束（AGENTS.md §2.2）：解析、切章、分词这类 CPU 活不能在事件循环里跑，
否则一次入库就能把正在听书的用户一起卡住。

进程池在 lifespan 里创建与销毁；提交的函数必须是**模块级函数**（可 pickle）。
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from typing import Any, TypeVar

logger = logging.getLogger("novel.cpu")

T = TypeVar("T")

_pool: ProcessPoolExecutor | None = None


def init_pool(max_workers: int | None = None) -> None:
    global _pool
    if _pool is not None:
        return
    workers = max_workers or min(4, os.cpu_count() or 2)
    _pool = ProcessPoolExecutor(max_workers=workers)
    logger.info("cpu pool ready: %d workers", workers)


def shutdown_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.shutdown(wait=False, cancel_futures=True)
        _pool = None


async def run_cpu[T](fn: Callable[..., T], *args: Any) -> T:
    """在进程池里执行同步函数；池未初始化时退化为直接调用（测试便利）。"""
    if _pool is None:
        return fn(*args)
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_pool, fn, *args)
