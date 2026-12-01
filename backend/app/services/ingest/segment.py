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

# 单个段落超过这个字数，就认为这本书是「一行一段」的排版（实体书 / 网文常见），
# 改用单换行再切一次。取 1200：正常段落很少这么长，而「一行一段」的书整块会有几千字。
MAX_SEGMENT_CHARS = 1200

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

    两条规则，按顺序生效：
    1. **空行分段**（主流小说排版）。
    2. 若某个「空行段」超过 `MAX_SEGMENT_CHARS` 字，说明这本书是**一行一段**的排版
       （实体书转 txt、部分网文），再按单换行切一次。否则整章只会切出几个几千字的
       巨型段落，引用跳转会粗糙到没用、阅读进度也会跨好几页。

    偏移以 chapter_text 起点为 0，逐段精确到最后一位（引用高亮靠它）。
    """
    if not chapter_text:
        return []

    segments: list[Segment] = []
    cursor = 0
    for match in _PARA_SPLIT.finditer(chapter_text):
        _emit(chapter_text, cursor, match.start(), segments)
        cursor = match.end()
    _emit(chapter_text, cursor, len(chapter_text), segments)
    return segments


def _add(segments: list[Segment], text: str, char_offset: int) -> None:
    segments.append(
        Segment(
            idx=len(segments),
            text=text.strip("\n"),
            char_offset=char_offset,
            kind=_classify(text),
        )
    )


def _emit(chapter_text: str, start: int, end: int, segments: list[Segment]) -> None:
    """输出 [start, end) 这一段；过长则按单换行再切。"""
    block = chapter_text[start:end]
    if not block.strip():
        return
    if len(block) <= MAX_SEGMENT_CHARS:
        _add(segments, block, start)
        return

    line_start = 0
    for line in block.split("\n"):
        line_end = line_start + len(line)
        if line.strip():
            _add(segments, line, start + line_start)
        line_start = line_end + 1  # +1 跳过换行符本身


def chapter_char_count(segments: list[Segment]) -> int:
    """正文字数（不含空白），用于「4,182 字」这类展示与成本预估。"""
    return sum(len(s.text.replace(" ", "").replace("\n", "")) for s in segments)
