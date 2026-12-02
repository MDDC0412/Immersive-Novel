"""提示词管理接口：列表 / 修改 / 恢复默认 / 用样章试跑。

「试跑」会真的调一次 LLM 并**计费**：这是用户主动点的，接口要回 tokens，
前端必须提示「会消耗额度」。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.db.session import get_session
from app.schemas.prompts import PromptOut, PromptTestIn, PromptTestOut, PromptUpdate
from app.services import budget, library, prompts, usage
from app.services import providers as provider_service
from app.services.indexing.summarize import summarize_chapter

router = APIRouter(prefix="/api/prompts", tags=["prompts"])


async def _list(session: AsyncSession) -> list[dict[str, object]]:
    return await prompts.list_all(session)


@router.get("", response_model=list[PromptOut])
async def list_prompts(session: AsyncSession = Depends(get_session)) -> list[PromptOut]:
    return [PromptOut(**item) for item in await _list(session)]  # type: ignore[arg-type]


@router.put("/{key}", response_model=PromptOut)
async def save_prompt(
    key: str, payload: PromptUpdate, session: AsyncSession = Depends(get_session)
) -> PromptOut:
    await prompts.save(session, key, payload.content)
    items = {item["key"]: item for item in await _list(session)}
    return PromptOut(**items[key])  # type: ignore[arg-type]


@router.post("/{key}/reset", response_model=PromptOut)
async def reset_prompt(key: str, session: AsyncSession = Depends(get_session)) -> PromptOut:
    await prompts.reset(session, key)
    items = {item["key"]: item for item in await _list(session)}
    return PromptOut(**items[key])  # type: ignore[arg-type]


@router.post("/{key}/test", response_model=PromptTestOut)
async def test_prompt(
    key: str, payload: PromptTestIn, session: AsyncSession = Depends(get_session)
) -> PromptTestOut:
    """用一本书的某一章跑一次当前提示词，验证它还能产出合法 JSON。

    只支持 `chapter_summary`：其他提示词要么需要检索上下文，要么没有可复现的样章。
    """
    if key != "chapter_summary":
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "只有「章节摘要 / 人物 / 场景」支持试跑（其他提示词需要检索上下文，无法单独验证）。",
            status_code=400,
        )

    chapter = await library.get_chapter(session, payload.book_id, payload.chapter_idx)
    segments = await library.get_segments(session, chapter.id)
    if not segments:
        raise AppError(ErrorCode.BAD_REQUEST, "这一章没有正文，换一章试试。", status_code=400)

    provider = await provider_service.default_provider(session, "llm")
    if provider is None:
        raise AppError(
            ErrorCode.CAPABILITY_MISSING,
            "没有配置 LLM，无法试跑提示词。",
            status_code=400,
        )
    await budget.ensure_allowed(
        session,
        capability="llm",
        provider=provider,
        book_id=payload.book_id,
        action="prompt_test",
    )

    content, version = await prompts.get_content(session, key)
    result = await summarize_chapter(
        provider_service.to_spec(provider),
        chapter.title,
        [(segment.idx, segment.text) for segment in segments],
        system_prompt=content,
    )
    await usage.record_llm(
        session,
        provider,
        action="prompt_test",
        tokens_in=result.tokens_in,
        tokens_out=result.tokens_out,
        book_id=payload.book_id,
        ref_type="chapter",
        ref_id=chapter.id,
        note=f"prompt={key} v{version}",
    )
    return PromptTestOut(
        summary=result.summary,
        entities=len(result.entities),
        scenes=len(result.scenes),
        tokens_in=result.tokens_in,
        tokens_out=result.tokens_out,
        truncated=result.truncated,
        prompt_version=version,
    )
