"""逐章结构化调用：**一次** LLM 调用同时产出摘要 + 人物/别名增量 + 场景 + 画面提示词。

为什么是一次调用（docs/00-requirements.md §3.3）：拆成四次会让同一章文本被反复计费，
而且四次之间的人物一致性只能靠再传上下文，反而更贵。

这里的职责只有三件：拼提示词、解析 JSON、把结果规整成结构化对象。
发请求走 `providers/llm.py`，写库在 `services/indexing/indexer.py`。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from typing import Any

from app.core.errors import AppError, ErrorCode
from app.providers.base import ProviderSpec
from app.providers.llm import ChatResult, ReasoningLevel, chat

# 一章最多喂这么多字。超长章（三体2 有 14 万字的「章」）先截断并告警，
# 而不是硬塞进去——上下文一爆，整章的钱都白花。
MAX_CHAPTER_CHARS = 12000

# 思考型模型要留足输出额度：JSON 写到一半被截断比失败更糟（会静默丢字段）
SUMMARY_MAX_TOKENS = 3000

# 单章 12K 字 + 思考型模型，实测能跑到 40s 以上；默认 60s 会误杀（踩过：重试 3 次全超时）
SUMMARY_TIMEOUT_SECONDS = 240.0

SYSTEM_PROMPT = (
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


@dataclass(slots=True)
class SceneDraft:
    seg_start: int
    seg_end: int
    beat: str
    visual_prompt: str


@dataclass(slots=True)
class SummaryResult:
    summary: str
    entities: list[dict[str, str]] = field(default_factory=list)
    aliases: list[dict[str, str]] = field(default_factory=list)
    scenes: list[SceneDraft] = field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0
    model: str = ""
    truncated: bool = False


def build_user_prompt(chapter_title: str, paragraphs: list[tuple[int, str]]) -> str:
    """把段落拼成「[段号] 正文」，让模型能直接引用段落区间。"""
    body = "\n".join(f"[{idx}] {text}" for idx, text in paragraphs)
    return f"章节标题：{chapter_title}\n\n正文：\n{body}"


def _strip_fence(text: str) -> str:
    """有些模型仍会套 ```json，剥掉再解析。"""
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```[a-zA-Z]*\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped)
    return stripped.strip()


def _as_pairs(value: Any) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    if not isinstance(value, list) or len(value) < 2:
        return out
    try:
        start, end = int(value[0]), int(value[1])
    except (TypeError, ValueError):
        return out
    return [(min(start, end), max(start, end))]


def parse_summary(text: str, *, seg_min: int, seg_max: int) -> SummaryResult:
    """解析模型输出。**宁可丢字段也不抛异常**——一章解析失败不该毁掉整本书的索引。"""
    payload = _strip_fence(text)
    try:
        data = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise AppError(
            ErrorCode.PROVIDER_BAD_RESPONSE,
            "模型返回的不是合法 JSON，这一章的摘要没能生成。",
            status_code=502,
            detail=str(exc)[:200],
        ) from exc

    if not isinstance(data, dict):
        raise AppError(
            ErrorCode.PROVIDER_BAD_RESPONSE, "模型返回的 JSON 不是对象。", status_code=502
        )

    summary = str(data.get("summary") or "").strip()

    entities_raw = data.get("entities")
    entities: list[dict[str, str]] = []
    aliases: list[dict[str, str]] = []
    if isinstance(entities_raw, dict):
        for item in entities_raw.get("new") or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if name:
                kind = str(item.get("type") or "").strip().lower()
                if kind not in {"person", "place", "org", "work", "other"}:
                    kind = ""
                entities.append(
                    {
                        "name": name,
                        "kind": kind,
                        "description": str(item.get("description") or ""),
                    }
                )
        for item in entities_raw.get("aliases") or []:
            if not isinstance(item, dict):
                continue
            alias = str(item.get("alias") or "").strip()
            canonical = str(item.get("canonical") or "").strip()
            if alias and canonical and alias != canonical:
                aliases.append({"alias": alias, "canonical": canonical})

    scenes: list[SceneDraft] = []
    for item in data.get("scenes") or []:
        if not isinstance(item, dict):
            continue
        for start, end in _as_pairs(item.get("para_range")):
            # 夹到本章段落范围内：模型偶尔会数错，别让它写出越界的引用
            start = max(seg_min, min(start, seg_max))
            end = max(start, min(end, seg_max))
            scenes.append(
                SceneDraft(
                    seg_start=start,
                    seg_end=end,
                    beat=str(item.get("beat") or "").strip(),
                    visual_prompt=str(item.get("visual_prompt") or "").strip(),
                )
            )

    return SummaryResult(summary=summary, entities=entities, aliases=aliases, scenes=scenes)


async def summarize_chapter(
    spec: ProviderSpec,
    chapter_title: str,
    paragraphs: list[tuple[int, str]],
    *,
    max_chars: int = MAX_CHAPTER_CHARS,
    reasoning: ReasoningLevel = "disabled",
) -> SummaryResult:
    """对一章做一次结构化调用。超长章截断并在结果里标记 `truncated`。

    `reasoning`：结构化抽取默认压低思考（实测耗时砍半）；用户想让它多想一会儿可以传
    `"default"` 或 `"high"`——但它是**混合思考**模型，压到 0 是不可能的。
    """
    if not paragraphs:
        return SummaryResult(summary="")

    seg_min = min(idx for idx, _ in paragraphs)
    seg_max = max(idx for idx, _ in paragraphs)

    kept: list[tuple[int, str]] = []
    total = 0
    truncated = False
    for idx, text in paragraphs:
        if total + len(text) > max_chars:
            truncated = True
            break
        kept.append((idx, text))
        total += len(text)

    result = await chat(
        # 结构化调用比普通对话慢得多，给足超时；ProviderSpec 是冻结的，用 replace 派生
        replace(spec, timeout=SUMMARY_TIMEOUT_SECONDS),
        [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": build_user_prompt(chapter_title, kept)},
        ],
        temperature=0.2,
        max_tokens=SUMMARY_MAX_TOKENS,
        # 默认压低思考（实测耗时砍半）；用户可以在界面上改成 default / high
        reasoning=reasoning,
    )
    parsed = parse_summary(result.text, seg_min=seg_min, seg_max=seg_max)
    parsed.tokens_in = result.tokens_in
    parsed.tokens_out = result.tokens_out
    parsed.model = result.model
    parsed.truncated = truncated
    return parsed


async def summarize_book(
    spec: ProviderSpec,
    book_title: str,
    chapter_summaries: list[tuple[int, str]],
    *,
    max_chars: int = 8000,
    reasoning: ReasoningLevel = "disabled",
) -> tuple[str, ChatResult]:
    """书目层：把各章摘要压成一段全书梗概，供全局模式做书级路由。"""
    lines: list[str] = []
    total = 0
    for idx, summary in chapter_summaries:
        text = f"第{idx + 1}章：{summary}"
        if total + len(text) > max_chars:
            break
        lines.append(text)
        total += len(text)

    result = await chat(
        replace(spec, timeout=SUMMARY_TIMEOUT_SECONDS),
        [
            {
                "role": "system",
                "content": "你在为书库做索引。根据各章梗概写一段 200 字以内的全书梗概，"
                "点明题材、主线、主要人物与故事走向。只输出梗概本身，不要任何解释。",
            },
            {"role": "user", "content": f"书名：{book_title}\n\n各章梗概：\n" + "\n".join(lines)},
        ],
        temperature=0.3,
        max_tokens=800,
        reasoning=reasoning,
    )
    return result.text.strip(), result
