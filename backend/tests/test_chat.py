"""对话：会话 CRUD、SSE 事件序列、无模型降级、记忆窗口。

不联网：conftest 已经清空了预置供应商，所以走的是「没配 LLM」这条降级路径。
"""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from app.db.models import Chat, Message
from app.db.session import SessionLocal, init_db
from app.main import app
from app.services.chat import service as chat_service
from app.services.retrieval import service as retrieval

SSE_EVENTS = ("started", "step", "retrieval", "delta", "citations", "done")


def _parse_sse(body: str) -> list[tuple[str, dict]]:
    """把 SSE 文本拆成 [(事件名, 数据)]。"""
    events: list[tuple[str, dict]] = []
    name = ""
    for line in body.splitlines():
        if line.startswith("event:"):
            name = line[6:].strip()
        elif line.startswith("data:"):
            payload = line[5:].strip()
            events.append((name, json.loads(payload) if payload else {}))
    return events


def test_global_mode_searches_across_books():
    """全局模式：跨书检索，不做章号限制（书架上的对话默认用它）。"""
    with TestClient(app) as client:
        chat = client.post("/api/chats", json={"book_id": None, "mode": "global"}).json()
        assert chat["mode"] == "global"

        resp = client.post(f"/api/chats/{chat['id']}/messages", json={"question": "随便问"})
        assert resp.status_code == 200, resp.text
        events = _parse_sse(resp.text)

    retrieval = next(data for name, data in events if name == "retrieval")
    assert retrieval["mode"] == "global"
    assert retrieval["chapter_limit"] is None, "全局模式不该限制章号"


def test_switch_mode_on_existing_chat():
    with TestClient(app) as client:
        chat = client.post("/api/chats", json={"mode": "companion"}).json()
        patched = client.patch(f"/api/chats/{chat['id']}", json={"mode": "global"}).json()
    assert patched["mode"] == "global"


def test_delete_single_message():
    """聊天记录要能逐条删：自己的提问和 AI 的回答都能删。"""
    with TestClient(app) as client:
        chat = client.post("/api/chats", json={"mode": "global"}).json()
        client.post(f"/api/chats/{chat['id']}/messages", json={"question": "问题一"})
        messages = client.get(f"/api/chats/{chat['id']}/messages").json()
        assert len(messages) == 2

        # 删 AI 的回答
        assistant = next(item for item in messages if item["role"] == "assistant")
        assert (
            client.delete(f"/api/chats/{chat['id']}/messages/{assistant['id']}").status_code == 204
        )
        left = client.get(f"/api/chats/{chat['id']}/messages").json()
        assert [item["role"] for item in left] == ["user"]

        # 删用户的提问
        assert client.delete(f"/api/chats/{chat['id']}/messages/{left[0]['id']}").status_code == 204
        assert client.get(f"/api/chats/{chat['id']}/messages").json() == []


def test_delete_message_rejects_unknown_id():
    with TestClient(app) as client:
        chat = client.post("/api/chats", json={"mode": "global"}).json()
        resp = client.delete(f"/api/chats/{chat['id']}/messages/999999")
    assert resp.status_code == 404


def test_delete_chat_removes_its_messages():
    with TestClient(app) as client:
        chat = client.post("/api/chats", json={"mode": "global"}).json()
        client.post(f"/api/chats/{chat['id']}/messages", json={"question": "问题一"})
        assert client.delete(f"/api/chats/{chat['id']}").status_code == 204
        assert client.get(f"/api/chats/{chat['id']}/messages").status_code == 404 or (
            client.get(f"/api/chats/{chat['id']}/messages").json() == []
        )


def test_chat_crud():
    with TestClient(app) as client:
        created = client.post("/api/chats", json={"book_id": None, "mode": "analysis"})
        assert created.status_code == 201, created.text
        chat = created.json()
        assert chat["mode"] == "analysis"
        assert chat["id"] > 0

        listed = client.get("/api/chats").json()
        assert any(item["id"] == chat["id"] for item in listed)

        patched = client.patch(f"/api/chats/{chat['id']}", json={"mode": "companion"})
        assert patched.json()["mode"] == "companion"

        assert client.delete(f"/api/chats/{chat['id']}").status_code == 204
        assert client.get(f"/api/chats/{chat['id']}").status_code == 404


def test_ask_without_llm_returns_retrieval_fallback():
    """没配 LLM 时必须返回检索列表并明说，而不是编一段答案。"""
    with TestClient(app) as client:
        chat = client.post("/api/chats", json={"mode": "analysis"}).json()
        resp = client.post(f"/api/chats/{chat['id']}/messages", json={"question": "随便问一句"})
        assert resp.status_code == 200, resp.text
        events = _parse_sse(resp.text)

    names = [name for name, _ in events]
    for expected in ("started", "retrieval", "delta", "citations", "done"):
        assert expected in names, f"缺少事件 {expected}，实际 {names}"

    done = next(data for name, data in events if name == "done")
    assert done["mode"] == "fallback"
    assert "llm" in done["degraded"]


def test_ask_persists_messages_with_citations_steps():
    with TestClient(app) as client:
        chat = client.post("/api/chats", json={"mode": "analysis"}).json()
        client.post(f"/api/chats/{chat['id']}/messages", json={"question": "问题一"})
        messages = client.get(f"/api/chats/{chat['id']}/messages").json()

    assert [item["role"] for item in messages] == ["user", "assistant"]
    assistant = messages[1]
    assert assistant["content"]
    # 轨迹与降级原因都要落库，刷新页面还能复现
    assert isinstance(assistant["steps"], list)
    assert "llm" in assistant["degraded"]


async def test_citations_are_serializable():
    """引用必须能 JSON 化。

    `Citation` 是 slots dataclass，没有 `__dict__`；用 `__dict__` 会抛异常。
    这个用例在空结果时抓不到（列表为空，表达式不求值），所以必须喂真实数据。
    """
    hits = [
        retrieval.RetrievedChunk(
            chunk_id=1,
            book_id=2,
            chapter_idx=0,
            seg_start=0,
            seg_end=3,
            text="汪淼看到了倒计时。",
            score=0.9,
            rrf=0.04,
        )
    ]
    context, citations = chat_service._build_context(hits)
    assert "[1]" in context and "汪淼" in context

    payload = chat_service.citation_payload(citations)
    assert payload[0]["chunk_id"] == 1
    assert json.loads(json.dumps(payload, ensure_ascii=False))[0]["quote"].startswith("汪淼")


async def test_history_window_recent_rounds():
    await init_db()
    async with SessionLocal() as session:
        chat = Chat(book_id=None, mode="analysis", mem_mode="recent", mem_size=2)
        session.add(chat)
        await session.commit()
        await session.refresh(chat)

        for index in range(10):
            session.add(Message(chat_id=chat.id, role="user", content=f"问{index}"))
            session.add(Message(chat_id=chat.id, role="assistant", content=f"答{index}"))
        await session.commit()

        messages = await chat_service.list_messages(session, chat.id)
        window = chat_service._history_window(chat, messages)

    assert len(window) == 4, "mem_size=2 轮 → 4 条消息"
    assert window[-1].content == "答9"


async def test_history_window_by_tokens_budget():
    await init_db()
    async with SessionLocal() as session:
        chat = Chat(book_id=None, mode="analysis", mem_mode="tokens", mem_size=1)
        session.add(chat)
        await session.commit()
        await session.refresh(chat)

        # 先一条超长的，再一条很短的：预算不够，只该留下最近那条短的
        session.add(Message(chat_id=chat.id, role="assistant", content="长" * 800))
        session.add(Message(chat_id=chat.id, role="user", content="短的最近一句"))
        await session.commit()

        messages = await chat_service.list_messages(session, chat.id)
        window = chat_service._history_window(chat, messages)

    assert len(window) == 1, "按 token 预算时，超长的那条不该被塞进来"
    assert window[0].content == "短的最近一句"


async def test_list_messages_returns_latest_window():
    """超过 limit 时必须保留**最近**的，而不是头 200 条。"""
    await init_db()
    async with SessionLocal() as session:
        chat = Chat(book_id=None, mode="analysis", mem_mode="recent", mem_size=5)
        session.add(chat)
        await session.commit()
        await session.refresh(chat)

        for index in range(300):
            session.add(Message(chat_id=chat.id, role="user", content=f"问{index}"))
        await session.commit()

        messages = await chat_service.list_messages(session, chat.id, limit=200)

    assert len(messages) == 200
    assert messages[0].content == "问100", "该留下最近的 200 条"
    assert messages[-1].content == "问299"
    assert [m.id for m in messages] == sorted(m.id for m in messages), "仍要按时间正序返回"


def test_delete_book_cascades_chats(wait_job):
    """删书时挂在它上面的会话必须一起走（AGENTS.md §4.3）。"""
    with TestClient(app) as client:
        book = client.post(
            "/api/books",
            files={"file": ("对话级联.txt", "第一章 山雨\n\n雾浓了。\n".encode(), "text/plain")},
        ).json()
        chat = client.post("/api/chats", json={"book_id": book["id"]}).json()
        resp = client.delete(f"/api/books/{book['id']}")
        assert resp.status_code == 202
        assert wait_job(client, resp.json()["job_id"])["status"] == "done"
        assert client.get(f"/api/chats/{chat['id']}").status_code == 404
