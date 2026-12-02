"""对话接口。

流式问答走 `GET/POST /api/chats/{id}/messages` 的 SSE；其余是普通 REST。
"""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.db.models import Book, Chat
from app.db.session import SessionLocal, get_session
from app.schemas.chat import (
    AskIn,
    ChatIn,
    ChatOut,
    ChatPatch,
    CitationOut,
    MessageOut,
    RetrievalConfig,
)
from app.services import budget
from app.services import providers as provider_service
from app.services.chat import service as chat_service

router = APIRouter(prefix="/api/chats", tags=["chat"])


async def _to_chat_out(session: AsyncSession, chat) -> ChatOut:
    title = ""
    if chat.book_id is not None:
        title = await session.scalar(select(Book.title).where(Book.id == chat.book_id)) or ""
    try:
        retrieval = RetrievalConfig.model_validate_json(chat.retrieval_json or "{}")
    except ValueError:
        retrieval = RetrievalConfig()
    return ChatOut(
        id=chat.id,
        book_id=chat.book_id,
        book_title=title,
        title=chat.title,
        mode=chat.mode,
        mem_mode=chat.mem_mode,
        mem_size=chat.mem_size,
        retrieval=retrieval,
        created_at=chat.created_at,
        updated_at=chat.updated_at,
    )


def _to_message_out(message) -> MessageOut:
    try:
        citations = [CitationOut(**item) for item in json.loads(message.citations_json or "[]")]
    except (ValueError, TypeError):
        citations = []
    try:
        steps = json.loads(message.steps_json or "[]")
    except ValueError:
        steps = []
    try:
        degraded = json.loads(message.degraded_json or "[]")
    except ValueError:
        degraded = []
    return MessageOut(
        id=message.id,
        chat_id=message.chat_id,
        role=message.role,
        content=message.content,
        citations=citations,
        steps=steps if isinstance(steps, list) else [],
        degraded=degraded if isinstance(degraded, list) else [],
        tokens_in=message.tokens_in,
        tokens_out=message.tokens_out,
        model=message.model,
        created_at=message.created_at,
    )


@router.post("", response_model=ChatOut, status_code=status.HTTP_201_CREATED)
async def create_chat(payload: ChatIn, session: AsyncSession = Depends(get_session)) -> ChatOut:
    chat = await chat_service.create_chat(
        session,
        book_id=payload.book_id,
        title=payload.title,
        mode=payload.mode,
        mem_mode=payload.mem_mode,
        mem_size=payload.mem_size,
        retrieval=payload.retrieval.model_dump(),
    )
    return await _to_chat_out(session, chat)


@router.get("", response_model=list[ChatOut])
async def list_chats(
    book_id: int | None = None,
    global_only: bool = False,
    session: AsyncSession = Depends(get_session),
) -> list[ChatOut]:
    """列会话。

    `global_only=true` 只返回跨书对话（`book_id` 为空）——书架上的对话入口用它；
    否则按 `book_id` 过滤，不给就是全部。
    """
    if global_only:
        chats = list(
            await session.scalars(
                select(Chat).where(Chat.book_id.is_(None)).order_by(Chat.updated_at.desc())
            )
        )
    else:
        chats = await chat_service.list_chats(session, book_id=book_id)
    return [await _to_chat_out(session, chat) for chat in chats]


@router.get("/{chat_id}", response_model=ChatOut)
async def get_chat(chat_id: int, session: AsyncSession = Depends(get_session)) -> ChatOut:
    chat = await chat_service.get_chat(session, chat_id)
    if chat is None:
        raise AppError(ErrorCode.NOT_FOUND, "这个对话不存在。", status_code=404)
    return await _to_chat_out(session, chat)


@router.patch("/{chat_id}", response_model=ChatOut)
async def patch_chat(
    chat_id: int, payload: ChatPatch, session: AsyncSession = Depends(get_session)
) -> ChatOut:
    chat = await chat_service.get_chat(session, chat_id)
    if chat is None:
        raise AppError(ErrorCode.NOT_FOUND, "这个对话不存在。", status_code=404)
    if payload.title is not None:
        chat.title = payload.title
    if payload.mode is not None:
        chat.mode = payload.mode
    if payload.mem_mode is not None:
        chat.mem_mode = payload.mem_mode
    if payload.mem_size is not None:
        chat.mem_size = payload.mem_size
    if payload.retrieval is not None:
        chat.retrieval_json = payload.retrieval.model_dump_json()
    await session.commit()
    await session.refresh(chat)
    return await _to_chat_out(session, chat)


@router.delete("/{chat_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_chat(chat_id: int, session: AsyncSession = Depends(get_session)) -> None:
    await chat_service.delete_chat(session, chat_id)


@router.get("/{chat_id}/messages", response_model=list[MessageOut])
async def list_messages(
    chat_id: int, session: AsyncSession = Depends(get_session)
) -> list[MessageOut]:
    messages = await chat_service.list_messages(session, chat_id)
    return [_to_message_out(message) for message in messages]


@router.delete("/{chat_id}/messages/{message_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_message(
    chat_id: int, message_id: int, session: AsyncSession = Depends(get_session)
) -> None:
    """删一条消息。用户的问题和 AI 的回答都能删，删完引用与轨迹一起走。"""
    if not await chat_service.delete_message(session, chat_id, message_id):
        raise AppError(ErrorCode.NOT_FOUND, "这条消息不存在。", status_code=404)


@router.post("/{chat_id}/messages")
async def ask(chat_id: int, payload: AskIn) -> StreamingResponse:
    """流式提问。返回 SSE：started → step* → retrieval → delta* → citations → done。

    SSE 生成器活得比请求依赖更长，所以这里**不复用请求级 session**，
    而是自己开一个（与 RAG 项目同样的处理）。
    """
    session = SessionLocal()
    chat = await chat_service.get_chat(session, chat_id)
    if chat is None:
        await session.close()
        raise AppError(ErrorCode.NOT_FOUND, "这个对话不存在。", status_code=404)

    # 预算闸门要在 SSE 开始之前判：一旦已经开始推流，再抛错前端只能看到断流
    try:
        llm_provider = await provider_service.default_provider(session, "llm")
        if llm_provider is not None:
            await budget.ensure_allowed(
                session,
                capability="llm",
                provider=llm_provider,
                book_id=chat.book_id,
                action="chat",
            )
    except Exception:
        await session.close()
        raise

    async def generate():
        try:
            async for chunk in chat_service.stream_answer(
                session, chat=chat, question=payload.question
            ):
                yield chunk
        finally:
            await session.close()

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
