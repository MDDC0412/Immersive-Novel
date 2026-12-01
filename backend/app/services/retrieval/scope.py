"""剧透边界：把「模式 + 阅读进度」翻译成检索用的章号上限。

单独放一个模块，是因为检索接口和问答链路都要用它，
放在 `api/search.py` 里会形成 `services → api` 的反向依赖。
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.services import progress as progress_service


async def resolve_chapter_limit(
    session: AsyncSession, *, book_id: int | None, mode: str, override: int | None = None
) -> tuple[int | None, list[str]]:
    """算出这次检索的章号上限，并说明为什么。

    - 显式给了 `override` 就用它（调试用）；
    - `analysis` 模式不限；
    - `companion` 模式读阅读进度：**没有进度时按第 0 章处理**（宁严勿松，
      否则一上来就能问到结局，剧透过滤等于没做）；
    - 全局模式（没有具体书）无从判定进度，不限制。
    """
    if override is not None:
        return override, []
    if mode != "companion" or book_id is None:
        return None, []

    row = await progress_service.get_progress(session, book_id)
    if row is None:
        return 0, ["no_progress"]
    return row.chapter_idx, []
