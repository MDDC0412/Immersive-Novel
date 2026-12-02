"""内置提示词模板与读写。

为什么抽出来：提示词是「模型行为的一部分」，改一句话就要改代码、重启、还没法对比，
非常不适合调参。这里把它们变成数据：
- `prompt_templates` 存当前内容与版本；内置默认值始终留在 `BUILTINS` 里，可一键恢复。
- 用户改过的版本 `is_builtin=0`；恢复默认不删历史，只把内容覆盖回去、版本 +1。
- 有占位符的模板（对话、追问改写）在保存时校验占位符，避免一改就把 `.format()` 弄崩。

**改提示词只影响之后新生成的内容**；已生成的摘要/图片不受影响。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.db.models import PromptTemplate


@dataclass(frozen=True, slots=True)
class Builtin:
    key: str
    name: str
    category: str
    content: str


CHAPTER_SUMMARY = (
    "你是小说分析助手。只输出一个 JSON 对象，不要解释，不要 markdown 代码块。\n"
    "JSON 结构：\n"
    "{\n"
    '  "summary": "120 字以内的本章梗概",\n'
    '  "entities": {\n'
    '    "new": [{"name": "人物或组织名", "type": "person|place|org|work|other",\n'
    '             "description": "一句话说明"}],\n'
    '    "aliases": [{"alias": "文中的其他叫法", "canonical": "正式名"}]\n'
    "  },\n"
    '  "scenes": [\n'
    '    {"para_range": [起始段落号, 结束段落号], "beat": "这一幕发生了什么",\n'
    '     "visual_prompt": "用于绘图的英文提示词"}\n'
    "  ]\n"
    "}\n"
    "要求：entities 只列本章新出现或新确认的；type 只能是 person/place/org/work/other 之一，"
    "人物一律 person；aliases 只在正文里确实用了别的称呼时才给；\n"
    "scenes 按剧情转折切 2-5 段；para_range 用下面正文里标注的段落号；没有就输出空数组。"
)

BOOK_SUMMARY = (
    "你在为书库做索引。根据各章梗概写一段 200 字以内的全书梗概，"
    "点明题材、主线、主要人物与故事走向。只输出梗概本身，不要任何解释。"
)

# 轻量摘要：只写梗概，不产出人物/场景。输出 token 大约降到完整版的 1/6，
# 代价是这些章不会有角色卡增量与场景卡（图也就只能靠规则切分）。
CHAPTER_SUMMARY_LITE = (
    "你是小说分析助手。只输出一个 JSON 对象，不要解释，不要 markdown 代码块。\n"
    'JSON 结构：{"summary": "120 字以内的本章梗概"}\n'
    "要求：只写这一章发生了什么、推进了什么；不要列人物、别名或场景。"
)

CHAT_ANSWER = """你是一位陪读助手，帮读者理解他正在读的小说。

规则：
1. **只依据下面给出的原文片段回答**，不要编造。片段里没有的信息，就直说「原文这里没有提到」。
2. 回答用中文，简洁克制，像一位读过这本书的朋友，不要写成论文。
3. 引用出处时在句末标上序号，例如 `……[2]`，序号对应下面片段的编号。
4. 陪读模式下**不要透露读者还没读到的情节**；本次已按读者的进度限制了检索范围。
5. 如果问题是「这本书讲什么」这类全局问题，优先用片段里的概括性描述来回答。

原文片段：
{context}"""

QUERY_REWRITE = (
    "把下面这一轮对话里的追问补全成一个可以独立检索的完整问题。\n"
    "只输出改写后的问题本身，不要解释、不要加引号。\n\n"
    "对话历史：\n{history}\n\n用户这一句：{question}"
)

BUILTINS: dict[str, Builtin] = {
    "chapter_summary": Builtin(
        key="chapter_summary",
        name="章节摘要 / 人物 / 场景",
        category="indexing",
        content=CHAPTER_SUMMARY,
    ),
    "chapter_summary_lite": Builtin(
        key="chapter_summary_lite",
        name="章节摘要（轻量：只写梗概）",
        category="indexing",
        content=CHAPTER_SUMMARY_LITE,
    ),
    "book_summary": Builtin(
        key="book_summary", name="全书梗概", category="indexing", content=BOOK_SUMMARY
    ),
    "chat_answer": Builtin(
        key="chat_answer", name="问答回答", category="chat", content=CHAT_ANSWER
    ),
    "query_rewrite": Builtin(
        key="query_rewrite", name="追问改写", category="chat", content=QUERY_REWRITE
    ),
}

# 保存时必须保留的占位符：少一个，运行时 `.format()` 就会抛 KeyError
REQUIRED_PLACEHOLDERS: dict[str, tuple[str, ...]] = {
    "chat_answer": ("{context}",),
    "query_rewrite": ("{history}", "{question}"),
}


def builtin(key: str) -> str:
    spec = BUILTINS.get(key)
    if spec is None:
        raise KeyError(f"未知的提示词 key：{key}")
    return spec.content


async def ensure_seeded(session: AsyncSession) -> None:
    """把缺失的内置项种进表里；已存在的不覆盖（用户可能改过）。"""
    existing = {row.key for row in await session.scalars(select(PromptTemplate))}
    changed = False
    for key, spec in BUILTINS.items():
        if key in existing:
            continue
        session.add(
            PromptTemplate(
                key=key,
                name=spec.name,
                category=spec.category,
                content=spec.content,
                is_builtin=True,
                version=1,
                updated_at=datetime.now(UTC),
            )
        )
        changed = True
    if changed:
        await session.commit()


async def get_content(session: AsyncSession, key: str) -> tuple[str, int]:
    """取当前内容与版本。表里没有就用内置默认。"""
    row = await session.get(PromptTemplate, key)
    if row is None:
        return builtin(key), 0
    return row.content, row.version


async def list_all(session: AsyncSession) -> list[dict[str, object]]:
    rows = {row.key: row for row in await session.scalars(select(PromptTemplate))}
    items: list[dict[str, object]] = []
    for key, spec in BUILTINS.items():
        row = rows.get(key)
        content = row.content if row is not None else spec.content
        items.append(
            {
                "key": key,
                "name": spec.name,
                "category": spec.category,
                "content": content,
                "default_content": spec.content,
                "is_builtin": bool(row.is_builtin) if row is not None else True,
                "version": int(row.version) if row is not None else 1,
                "updated_at": row.updated_at.isoformat() if row is not None else "",
            }
        )
    return items


def _validate(key: str, content: str) -> str:
    if key not in BUILTINS:
        raise AppError(
            ErrorCode.NOT_FOUND,
            f"没有这个提示词：{key}。可用：{'、'.join(BUILTINS)}。",
            status_code=404,
        )
    text = (content or "").strip()
    if not text:
        raise AppError(ErrorCode.BAD_REQUEST, "提示词内容不能为空。", status_code=400)
    for placeholder in REQUIRED_PLACEHOLDERS.get(key, ()):
        if placeholder not in text:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                f"这个提示词必须保留占位符 {placeholder}，否则运行时无法填充内容。",
                status_code=400,
            )
    return text


async def save(session: AsyncSession, key: str, content: str) -> PromptTemplate:
    text = _validate(key, content)
    row = await session.get(PromptTemplate, key)
    if row is None:
        spec = BUILTINS[key]
        row = PromptTemplate(
            key=key,
            name=spec.name,
            category=spec.category,
            content=text,
            is_builtin=False,
            version=1,
            updated_at=datetime.now(UTC),
        )
        session.add(row)
    else:
        row.content = text
        row.is_builtin = False
        row.version += 1
        row.updated_at = datetime.now(UTC)
    await session.commit()
    await session.refresh(row)
    return row


async def reset(session: AsyncSession, key: str) -> PromptTemplate:
    if key not in BUILTINS:
        raise AppError(ErrorCode.NOT_FOUND, f"没有这个提示词：{key}。", status_code=404)
    spec = BUILTINS[key]
    row = await session.get(PromptTemplate, key)
    if row is None:
        row = PromptTemplate(
            key=key,
            name=spec.name,
            category=spec.category,
            content=spec.content,
            is_builtin=True,
            version=1,
            updated_at=datetime.now(UTC),
        )
        session.add(row)
    else:
        row.content = spec.content
        row.is_builtin = True
        row.version += 1
        row.updated_at = datetime.now(UTC)
    await session.commit()
    await session.refresh(row)
    return row
