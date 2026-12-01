"""文本切章：三层降级，保证「永远有输出」。

设计依据 docs/00-requirements.md §3.2：
- 第一层：结构信号（md 的 `#`、docx/epub 的标题样式、txt 的「第X章/回/卷」正则）
- 第二层：弱信号（短行独立、无句末标点、后接大段正文）
- 第三层：死方案（按字数硬切）

任何一层失败都不会抛异常，只会降级。调用方拿到的永远是非空列表。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

SplitSource = Literal["heading", "regex", "weak", "fallback", "manual"]

# 中文数字（含大写与「两」）与阿拉伯数字
_CN_NUM = "零〇一二三四五六七八九十百千万两壹贰叁肆伍陆柒捌玖拾佰仟"

# 「第X章 / 第X回 / 第三卷 / 第五节」，允许「第 十 二 章」这种数字之间带空格的写法
_CHAPTER_LINE = re.compile(rf"^第\s*(?:[{_CN_NUM}\d]\s*){{1,12}}[章回节卷集部篇幕]\s*.*$")

# 「楔子 / 序章 / 尾声 / 番外」这类独立命名的章节
_SPECIAL_LINE = re.compile(r"^(序章|楔子|引子|前言|序言|后记|尾声|终章|番外篇?|外传)\s*.*$")

# 「上部 面壁者 / 中部 咒语 / 下部 黑暗森林」这类分卷标题。
# 《三体2·黑暗森林》整部只用这三个词分卷，不认它就会把整部吞进上一章（实测 33 万字）。
_VOLUME_LINE = re.compile(r"^(上|中|下)部(?:\s+\S.*)?$")

# 「【威慑纪元12年，"审判"】」这类场景标记。中文小说里常见，
# 《三体3·死神永生》全文即以此分节；不认它只能切出六个十万字的大章。
_SCENE_LINE = re.compile(r"^【[^】]{1,28}】$")

# Markdown 标题
_MD_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")

# 句末标点：出现在「短行」里说明它是正文，不是标题
_SENTENCE_END = re.compile(r"[。！？…；，,、：:；;”』」]$")

BLANK_LINE = re.compile(r"^\s*$")


@dataclass(slots=True)
class RawChapter:
    """切章结果。`title` 可能是推断出来的，调用方允许用户改名。"""

    idx: int
    title: str
    text: str
    source: SplitSource
    char_start: int
    char_end: int


def _normalize(text: str) -> str:
    """统一换行与去 BOM。不做去空白，避免破坏 char 偏移的语义。"""
    if text.startswith("\ufeff"):
        text = text[1:]
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _iter_lines(text: str):
    """逐行产出 (起始偏移, 行文本)。偏移用于回溯原文位置。"""
    offset = 0
    for line in text.split("\n"):
        yield offset, line
        offset += len(line) + 1


def _is_heading_line(line: str) -> bool:
    s = line.strip()
    if not s or len(s) > 40:
        return False
    if _SENTENCE_END.search(s):
        return False
    return bool(
        _CHAPTER_LINE.match(s)
        or _SPECIAL_LINE.match(s)
        or _VOLUME_LINE.match(s)
        or _SCENE_LINE.match(s)
    )


def _collect_boundaries(text: str, hint: str) -> list[tuple[str, int, SplitSource]]:
    """第一层：按结构信号收集章节起点。返回空列表表示这一层没找到。"""
    found: list[tuple[str, int, SplitSource]] = []

    for start, line in _iter_lines(text):
        s = line.strip()
        if not s:
            continue

        if hint == "md":
            m = _MD_HEADING.match(s)
            if m and len(m.group(1)) <= 3:  # 只用 1~3 级标题，避免把正文小标题切碎
                found.append((m.group(2).strip(), start, "heading"))
                continue

        if _is_heading_line(s):
            found.append((s, start, "regex"))

    # 少于 2 个边界说明基本没识别出结构，交给下一层
    if len(found) < 2:
        return []
    return found


def _collect_weak_boundaries(text: str) -> list[tuple[str, int, SplitSource]]:
    """第二层：排版弱信号。

    判定一个短行「像标题」需要同时满足：
    1. 长度 ≤ 18 字且不含句末标点
    2. 前后都有空行（或位于文首）
    3. 它后面至少有 200 字正文（避免把结尾的署名当章名）
    """
    lines = list(_iter_lines(text))
    candidates: list[tuple[str, int, SplitSource]] = []

    for i, (start, line) in enumerate(lines):
        s = line.strip()
        if not s or len(s) > 18 or _SENTENCE_END.search(s):
            continue

        prev_blank = i == 0 or BLANK_LINE.match(lines[i - 1][1]) is not None
        next_blank = i + 1 >= len(lines) or BLANK_LINE.match(lines[i + 1][1]) is not None
        if not (prev_blank and next_blank):
            continue

        if len(text) - start < 200:
            continue

        candidates.append((s, start, "weak"))

    return candidates if len(candidates) >= 3 else []


def _split_by_size(text: str, size: int) -> list[tuple[str, int, SplitSource]]:
    """第三层：死方案。按段落边界累加到 size 附近，保证不切断句子。"""
    if len(text) <= size:
        return [("全文", 0, "fallback")]

    boundaries: list[tuple[str, int, SplitSource]] = []
    start = 0
    part = 1
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            # 往后找最近的换行，避免切在句子中间；最多多走 200 字
            nl = text.find("\n", end, min(end + 200, len(text)))
            if nl != -1:
                end = nl + 1
        boundaries.append((f"第 {part} 部分", start, "fallback"))
        start = end
        part += 1
    return boundaries


def _build(text: str, boundaries: list[tuple[str, int, SplitSource]]) -> list[RawChapter]:
    chapters: list[RawChapter] = []

    # 第一个标题之前的内容：有实质文字就当「开篇」，否则丢弃。
    # 阈值不能太高——「作者的话」常常只有十几个字，丢掉可惜。
    first_start = boundaries[0][1]
    preamble = text[:first_start]
    if len(preamble.strip()) >= 10:
        chapters.append(
            RawChapter(
                idx=0,
                title="开篇",
                text=preamble.strip("\n"),
                source="weak",
                char_start=0,
                char_end=first_start,
            )
        )

    for i, (title, start, source) in enumerate(boundaries):
        end = boundaries[i + 1][1] if i + 1 < len(boundaries) else len(text)
        body = text[start:end]
        if source == "fallback":
            # 死方案没有标题行，第一行就是正文，绝不能当标题剥掉
            body_text = body
        else:
            nl = body.find("\n")
            body_text = body[nl + 1 :] if nl != -1 else ""

        # 只有标题、后面没正文的章节直接丢掉。
        # 中文小说里很常见：卷标题（如「第二部」）紧跟着第一个场景标记（如「【…】」），
        # 中间没有任何正文。留着就是一堆 0 字空章，把目录和索引都搞脏。
        if source != "fallback" and not body_text.strip():
            continue

        chapters.append(
            RawChapter(
                idx=len(chapters),
                title=title,
                text=body_text.strip("\n"),
                source=source,
                char_start=start,
                char_end=end,
            )
        )

    return chapters


def split_chapters(text: str, *, hint: str = "txt", fallback_size: int = 8000) -> list[RawChapter]:
    """把整篇文本切成章节。

    Args:
        text: 原文
        hint: `txt` / `md` / `docx` / `epub`，只影响第一层是否使用 Markdown 标题
        fallback_size: 第三层硬切的块大小（字符数）

    Returns:
        非空的 RawChapter 列表，`idx` 从 0 连续递增。
    """
    text = _normalize(text)
    if not text.strip():
        return []

    for boundaries in (_collect_boundaries(text, hint), _collect_weak_boundaries(text)):
        if boundaries:
            chapters = _build(text, boundaries)
            if chapters:
                return chapters

    return _build(text, _split_by_size(text, fallback_size))


def rebuild_by_ranges(text: str, ranges: list[tuple[str, int, int]]) -> list[RawChapter]:
    """按用户手动修正的区间重建章节（合并/拆分后调用）。

    Args:
        text: 原文
        ranges: [(标题, 起始偏移, 结束偏移)]，由前端拖动/合并得到

    Returns:
        source 全部标记为 `manual` 的章节列表。
    """
    text = _normalize(text)
    chapters: list[RawChapter] = []
    for idx, (title, start, end) in enumerate(ranges):
        start = max(0, min(start, len(text)))
        end = max(start, min(end, len(text)))
        body = text[start:end]
        nl = body.find("\n")
        body_text = body[nl + 1 :] if nl != -1 else body
        chapters.append(
            RawChapter(
                idx=idx,
                title=title,
                text=body_text.strip("\n"),
                source="manual",
                char_start=start,
                char_end=end,
            )
        )
    return chapters
