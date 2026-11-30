"""段落切分与锚点。

锚点是整个项目的基准：朗读按句子、插图按场景、引用按段落，全都靠它定位。
所以这里只做一件事——把章节正文切成带稳定偏移的段落，绝不重排、绝不丢失字符。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

SegmentKind = Literal["para", "heading", "quote", "blank"]

# 段落分隔：连续空行（小说里常见「一个空行一段」）
_PARA_SPLIT = re.compile(r"\n\s*\n+")

# 对话段落的常见开头（中文引号 / 直角引号 / 英文引号）
_QUOTE_START = re.compile(r"^\s*[「『“‘\"']")


@dataclass(slots=True)
class Segment:
    """一个段落。`char_offset` 是它在**本章正文**里的起始字符偏移。"""

    idx: int
    text: str
    char_offset: int
    kind: SegmentKind


def _classify(text: str) -> SegmentKind:
    s = text.strip()
    if not s:
        return "blank"
    if s.startswith("#"):
        return "heading"
    if _QUOTE_START.match(s):
        return "quote"
    return "para"


def split_segments(chapter_text: str) -> list[Segment]:
    """把一章切成段落。

    规则：空行分段；单换行不拆（网文里常见「一行一句」的排版，拆开会让段落碎成句子）。
    偏移以 chapter_text 起点为 0。
    """
    if not chapter_text:
        return []

    segments: list[Segment] = []
    cursor = 0
    for match in _PARA_SPLIT.finditer(chapter_text):
        chunk = chapter_text[cursor : match.start()]
        if chunk.strip():
            segments.append(
                Segment(
                    idx=len(segments),
                    text=chunk.strip("\n"),
                    char_offset=cursor,
                    kind=_classify(chunk),
                )
            )
        cursor = match.end()

    tail = chapter_text[cursor:]
    if tail.strip():
        segments.append(
            Segment(
                idx=len(segments),
                text=tail.strip("\n"),
                char_offset=cursor,
                kind=_classify(tail),
            )
        )

    return segments


def chapter_char_count(segments: list[Segment]) -> int:
    """正文字数（不含空白），用于「4,182 字」这类展示与成本预估。"""
    return sum(len(s.text.replace(" ", "").replace("\n", "")) for s in segments)
