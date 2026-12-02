"""问答链路：检索 → 拼上下文 → 流式生成，全程推 SSE 事件。

事件顺序（与 RAG 项目的可视化约定一致）：

    started → step* → retrieval → delta* → citations → done
                                       └─ 没配 LLM 时走 fallback（只给检索列表）

设计要点：

- **执行轨迹**：每一步都推一条 `step`，字段与检索层的 `Step` 完全一致，
  前端右侧面板逐条点亮，不需要后端再算一遍。
- **降级不报错**：没配 LLM 就返回检索到的原文列表并明说「未配置模型，不编答案」。
- **引用可跳转**：`citations` 里带 `book_id / chapter_idx / seg_start / seg_end`，
  点角标就能定位到原文段落。
- **记忆窗口**：默认最近 6 轮；按 token 时用「字符数 / 1.5」粗估，够用且不引入分词器。
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Book, Chat, Message
from app.providers import llm as llm_provider
from app.services import prompts, usage
from app.services import providers as provider_service
from app.services.retrieval import service as retrieval
from app.services.retrieval.scope import resolve_chapter_limit

logger = logging.getLogger("novel.chat")

DEFAULT_MAX_TOKENS = 1200
REWRITE_MAX_TOKENS = 120
# 按 token 估算记忆窗口时的粗换算：中文 1 字 ≈ 1.5 token，宁可保守
CHARS_PER_TOKEN = 1.5

SYSTEM_PROMPT = prompts.builtin("chat_answer")


@dataclass(slots=True)
class Citation:
    n: int
    chunk_id: int
    book_id: int
    book_title: str
    chapter_idx: int
    seg_start: int
    seg_end: int
    quote: str


@dataclass(slots=True)
class StreamOutcome:
    """流式生成结束后要落库/回给前端的东西。"""

    text: str = ""
    tokens_in: int = 0
    tokens_out: int = 0
    model: str = ""
    citations: list[Citation] = field(default_factory=list)
    degraded: list[str] = field(default_factory=list)


def citation_payload(citations: list[Citation]) -> list[dict]:
    """引用转成可 JSON 的字典。

    必须用 `asdict` 而不是 `__dict__`：`Citation` 是 `slots=True` 的 dataclass，
    **没有 `__dict__`**（踩过——空列表时表达式不求值，测试没报，真跑时直接崩连接）。
    """
    return [asdict(citation) for citation in citations]


def sse(event: str, data: dict) -> str:
    """拼一条 SSE 消息。`ensure_ascii=False` 是为了中文在浏览器里可读。"""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


# --------------------------------------------------------------------------- #
# 会话 CRUD
# --------------------------------------------------------------------------- #
async def create_chat(
    session: AsyncSession,
    *,
    book_id: int | None,
    title: str = "",
    mode: str = "companion",
    mem_mode: str = "recent",
    mem_size: int = 6,
    retrieval: dict | None = None,
) -> Chat:
    chat = Chat(
        book_id=book_id,
        title=title or "新对话",
        mode=mode,
        mem_mode=mem_mode,
        mem_size=mem_size,
        retrieval_json=json.dumps(retrieval or {}, ensure_ascii=False),
    )
    session.add(chat)
    await session.commit()
    await session.refresh(chat)
    return chat


def retrieval_config(chat: Chat) -> dict[str, int]:
    """读出会话的召回强度；坏数据一律回默认，别让一个脏 JSON 卡死问答。"""
    try:
        data = json.loads(chat.retrieval_json or "{}")
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {
        key: int(value)
        for key, value in data.items()
        if key in {"vector_k", "bm25_k", "rerank_n"} and isinstance(value, int)
    }


async def get_chat(session: AsyncSession, chat_id: int) -> Chat | None:
    return await session.get(Chat, chat_id)


async def list_chats(session: AsyncSession, *, book_id: int | None = None) -> list[Chat]:
    statement = select(Chat).order_by(Chat.updated_at.desc())
    if book_id is not None:
        statement = statement.where(Chat.book_id == book_id)
    return list(await session.scalars(statement))


async def list_messages(session: AsyncSession, chat_id: int, *, limit: int = 200) -> list[Message]:
    # 取**最近** limit 条：按 id 倒序截断再翻回来。正序 + limit 会把长会话的头 200 条
    # 当成上下文，越聊越记不住刚才说了什么。
    rows = await session.scalars(
        select(Message).where(Message.chat_id == chat_id).order_by(Message.id.desc()).limit(limit)
    )
    return list(reversed(list(rows)))


async def delete_chat(session: AsyncSession, chat_id: int) -> None:
    await session.execute(delete(Chat).where(Chat.id == chat_id))
    await session.commit()


async def delete_message(session: AsyncSession, chat_id: int, message_id: int) -> bool:
    """删一条消息（用户的问题或 AI 的回答都行）。返回是否真的删掉了。"""
    row = await session.scalar(
        select(Message.id).where(Message.id == message_id, Message.chat_id == chat_id)
    )
    if row is None:
        return False
    await session.execute(delete(Message).where(Message.id == message_id))
    await session.commit()
    return True


# --------------------------------------------------------------------------- #
# 记忆窗口与上下文
# --------------------------------------------------------------------------- #
def _history_window(chat: Chat, messages: list[Message]) -> list[Message]:
    """取最近若干轮作为记忆。按 token 时用字符数粗估，够用且不引入分词器。"""
    if chat.mem_mode == "tokens":
        budget = max(1, chat.mem_size) * 200  # mem_size 单位是「百 token」，粗粒度
        picked: list[Message] = []
        used = 0.0
        for message in reversed(messages):
            cost = len(message.content) / CHARS_PER_TOKEN
            if used + cost > budget and picked:
                break
            picked.append(message)
            used += cost
        return list(reversed(picked))

    rounds = max(1, chat.mem_size)
    return messages[-rounds * 2 :]


def _build_context(hits: list[retrieval.RetrievedChunk]) -> tuple[str, list[Citation]]:
    """把检索结果拼成提示里的原文片段，同时产出引用表。"""
    blocks: list[str] = []
    citations: list[Citation] = []
    for index, hit in enumerate(hits, start=1):
        blocks.append(
            f"[{index}] 第 {hit.chapter_idx + 1} 章（第 {hit.seg_start}-{hit.seg_end} 段）\n{hit.text}"
        )
        citations.append(
            Citation(
                n=index,
                chunk_id=hit.chunk_id,
                book_id=hit.book_id,
                book_title="",
                chapter_idx=hit.chapter_idx,
                seg_start=hit.seg_start,
                seg_end=hit.seg_end,
                quote=hit.text[:60].strip(),
            )
        )
    return "\n\n".join(blocks), citations


# --------------------------------------------------------------------------- #
# 流式问答
# --------------------------------------------------------------------------- #
async def stream_answer(
    session: AsyncSession,
    *,
    chat: Chat,
    question: str,
) -> AsyncIterator[str]:
    """产出 SSE 文本块。调用方直接把它塞进 StreamingResponse。"""
    started = time.perf_counter()

    user_message = Message(chat_id=chat.id, role="user", content=question)
    session.add(user_message)
    chat.updated_at = datetime.now(UTC)
    await session.commit()
    await session.refresh(user_message)

    yield sse("started", {"chat_id": chat.id, "message_id": user_message.id})

    history = await list_messages(session, chat.id, limit=200)
    window = _history_window(chat, [m for m in history if m.id != user_message.id])

    provider = await provider_service.default_provider(session, "llm")
    spec = provider_service.to_spec(provider) if provider is not None else None
    outcome = StreamOutcome(degraded=[])

    # 提示词从库里读：用户在「管理 → 提示词」里改过的版本立即生效
    answer_prompt, _answer_version = await prompts.get_content(session, "chat_answer")
    rewrite_prompt, _rewrite_version = await prompts.get_content(session, "query_rewrite")

    # ① 追问改写：把「他为什么那样做」补成能独立检索的一句话
    search_query = question
    if window and spec is not None:
        rewrite_started = time.perf_counter()
        try:
            rewritten, rewrite_in, rewrite_out = await _rewrite(
                spec, window, question, rewrite_prompt
            )
            if rewritten:
                search_query = rewritten
            await usage.record_llm(
                session,
                provider,
                action="rewrite",
                tokens_in=rewrite_in,
                tokens_out=rewrite_out,
                book_id=chat.book_id,
                ref_type="message",
                ref_id=user_message.id,
            )
            status, detail = "done", f"检索用：{search_query[:40]}"
        except Exception as exc:
            logger.warning("追问改写失败：%s", exc)
            status, detail = "failed", "改写失败，直接用原问题检索"
        yield sse(
            "step",
            {
                "name": "rewrite",
                "label": "补全追问",
                "status": status,
                "detail": detail,
                "elapsed_ms": int((time.perf_counter() - rewrite_started) * 1000),
            },
        )
    else:
        yield sse(
            "step",
            {
                "name": "rewrite",
                "label": "补全追问",
                "status": "skipped",
                "detail": "没有历史对话" if spec else "未配置 LLM",
                "elapsed_ms": 0,
            },
        )

    # ② 检索（剧透边界在这里生效）
    # 三种模式：
    #   companion = 陪读：只看当前书、只看读到的章
    #   analysis  = 全书：只看当前书、不限章号
    #   global    = 全局：跨书检索（书架上的对话默认用它）
    if chat.mode == "global":
        search_book_ids: list[int] | None = None
        chapter_limit, scope_notes = None, []
    else:
        search_book_ids = [chat.book_id] if chat.book_id is not None else None
        chapter_limit, scope_notes = await resolve_chapter_limit(
            session, book_id=chat.book_id, mode=chat.mode
        )
    config = retrieval_config(chat)
    result = await retrieval.search(
        session,
        search_query,
        book_ids=search_book_ids,
        chapter_idx_max=chapter_limit,
        k=8,
        vector_k=config.get("vector_k", 30),
        bm25_k=config.get("bm25_k", 30),
        rerank_n=config.get("rerank_n", 20),
    )
    outcome.degraded.extend(result.degraded)
    outcome.degraded.extend(scope_notes)

    for step in result.steps:
        yield sse(
            "step",
            {
                "name": step.name,
                "label": step.label,
                "status": step.status,
                "detail": step.detail,
                "elapsed_ms": step.elapsed_ms,
            },
        )

    titles = {
        int(book_id): title for book_id, title in await session.execute(select(Book.id, Book.title))
    }
    chapters_limit_text = "不限" if chapter_limit is None else f"第 {chapter_limit + 1} 章之前"
    yield sse(
        "retrieval",
        {
            "count": len(result.chunks),
            "mode": chat.mode,
            "chapter_limit": chapter_limit,
            "chapter_limit_text": chapters_limit_text,
            "reranked": result.reranked,
            "chapter_layer": result.chapter_layer,
            "degraded": outcome.degraded,
        },
    )

    context, citations = _build_context(result.chunks)
    for citation in citations:
        citation.book_title = titles.get(citation.book_id, "")

    # ③ 没配 LLM：不编答案，只把检索到的原文列出来
    if spec is None:
        outcome.degraded.append("llm")
        text = _fallback_text(result.chunks, titles)
        yield sse("delta", {"text": text})
        yield sse("citations", {"items": citation_payload(citations)})
        await _save_answer(session, chat, text, citations, result, outcome)
        yield sse(
            "done",
            {
                "degraded": outcome.degraded,
                "elapsed_ms": int((time.perf_counter() - started) * 1000),
                "mode": "fallback",
            },
        )
        return

    # ④ 正常生成（流式）
    messages: list[dict] = [
        {
            "role": "system",
            "content": answer_prompt.format(context=context or "（没有检索到相关原文）"),
        }
    ]
    messages.extend({"role": item.role, "content": item.content} for item in window)
    messages.append({"role": "user", "content": question})

    generate_started = time.perf_counter()
    chunk_count = 0
    try:
        async for kind, payload in llm_provider.stream_chat(
            spec, messages, max_tokens=DEFAULT_MAX_TOKENS, reasoning="default"
        ):
            if kind == "delta":
                outcome.text += payload
                chunk_count += 1
                yield sse("delta", {"text": payload})
            else:
                outcome.tokens_in = int(payload.get("prompt_tokens") or 0)
                outcome.tokens_out = int(payload.get("completion_tokens") or 0)
    except Exception as exc:
        logger.warning("生成失败：%s", exc)
        outcome.degraded.append("llm_stream_failed")
        if not outcome.text:
            outcome.text = _fallback_text(result.chunks, titles)
            yield sse("delta", {"text": outcome.text})

    outcome.model = spec.model
    yield sse(
        "step",
        {
            "name": "generate",
            "label": "生成回答",
            "status": "done" if outcome.text else "failed",
            "detail": f"{chunk_count} 段，{outcome.tokens_out} 输出 tokens",
            "elapsed_ms": int((time.perf_counter() - generate_started) * 1000),
        },
    )

    yield sse("citations", {"items": citation_payload(citations)})
    await _save_answer(session, chat, outcome.text, citations, result, outcome)
    if outcome.tokens_in or outcome.tokens_out:
        await usage.record_llm(
            session,
            provider,
            action="chat",
            tokens_in=outcome.tokens_in,
            tokens_out=outcome.tokens_out,
            book_id=chat.book_id,
            ref_type="message",
            ref_id=user_message.id,
        )
    yield sse(
        "done",
        {
            "degraded": outcome.degraded,
            "tokens_in": outcome.tokens_in,
            "tokens_out": outcome.tokens_out,
            "elapsed_ms": int((time.perf_counter() - started) * 1000),
            "mode": "llm",
        },
    )


async def _rewrite(
    spec, window: list[Message], question: str, template: str | None = None
) -> tuple[str, int, int]:
    """把追问补全成可独立检索的问题。失败时抛异常，由调用方降级。"""
    lines = [
        f"{'用户' if item.role == 'user' else '助手'}：{item.content[:200]}" for item in window[-6:]
    ]
    prompt = (template or prompts.builtin("query_rewrite")).format(
        history="\n".join(lines), question=question
    )
    result = await llm_provider.chat(
        spec,
        [{"role": "user", "content": prompt}],
        temperature=0.1,
        max_tokens=REWRITE_MAX_TOKENS,
        reasoning="disabled",
    )
    return result.text.strip().strip("「」\"'"), result.tokens_in, result.tokens_out


def _fallback_text(hits: list[retrieval.RetrievedChunk], titles: dict[int, str]) -> str:
    if not hits:
        return "没有检索到相关原文。可能这本书还没做索引，可以到书架点「索引 / 入库」。"
    lines = ["**未配置对话模型，只能把检索到的原文列给你**（不编答案）：", ""]
    for index, hit in enumerate(hits, start=1):
        book = titles.get(hit.book_id, "")
        lines.append(
            f"[{index}] 《{book}》第 {hit.chapter_idx + 1} 章 · {hit.seg_start}-{hit.seg_end} 段\n"
            f"> {hit.text[:180].strip()}…"
        )
    return "\n\n".join(lines)


async def _save_answer(
    session: AsyncSession,
    chat: Chat,
    text: str,
    citations: list[Citation],
    result: retrieval.RetrievalResult,
    outcome: StreamOutcome,
) -> Message:
    message = Message(
        chat_id=chat.id,
        role="assistant",
        content=text,
        citations_json=json.dumps(citation_payload(citations), ensure_ascii=False),
        steps_json=json.dumps(
            [
                {
                    "name": step.name,
                    "label": step.label,
                    "status": step.status,
                    "detail": step.detail,
                    "elapsed_ms": step.elapsed_ms,
                }
                for step in result.steps
            ],
            ensure_ascii=False,
        ),
        degraded_json=json.dumps(outcome.degraded, ensure_ascii=False),
        tokens_in=outcome.tokens_in,
        tokens_out=outcome.tokens_out,
        model=outcome.model,
    )
    session.add(message)
    chat.updated_at = datetime.now(UTC)
    await session.commit()
    await session.refresh(message)
    return message
