"""段落切分与锚点。

锚点是整个项目的基准：朗读按句子、插图按场景、引用按段落，全都靠它定位。
所以这里只做一件事——把章节正文切成带稳定偏移的段落，绝不重排、绝不丢失字符。

两种常见排版要分开处理：

| 排版 | 特征 | 例子 |
|---|---|---|
| 空行分段 | 段落之间有空行，段内不换行 | Word 导出、Markdown、正经排版的 txt |
| 一行一段 | 每行就是一个自然段，几乎没空行 | 实体书转 txt、大量网文 |

判断依据是**整章**的统计，不是单块长度——逐块判断会让「块内还有十几个小段」的
情况漏过去（《三体》实测：886 字的块里塞了 15 个自然段，全被并成一段）。

还要防「硬换行」：有些 txt 每 80 字强制折行，行尾没有句末标点。
那种文本按行切会把句子拦腰斩断，所以要求**多数行以句末标点或收尾引号结束**才认定为一行一段。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from statistics import median
from typing import Literal

SegmentKind = Literal["para", "heading", "quote", "blank"]

# 段落分隔：连续空行（小说里常见「一个空行一段」）
_PARA_SPLIT = re.compile(r"\n\s*\n+")

# 对话段落的常见开头（中文引号 / 直角引号 / 英文引号）
_QUOTE_START = re.compile(r"^\s*[「『“‘\"']")

# 行尾是这些字符，说明这一行是「写完了」的自然段，而不是被硬换行截断的半句
_LINE_ENDS = "。！？…；：”』」\"'）)"

# 判定「一行一段」的门槛
_LINE_STYLE_MIN_RATIO = 3.0  # 非空行数至少是空行块数的 3 倍
_LINE_STYLE_MIN_BLOCK = 200  # 空行块的中位长度至少 200 字（否则本来就是短段，不必再切）
_LINE_STYLE_MIN_ENDS = 0.6  # 至少 60% 的行以句末标点/收尾引号结束

# 单个段落超过这个字数就硬切，避免一行就是几万字（损坏的文件才会这样）
MAX_SEGMENT_CHARS = 1200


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


def _blank_line_blocks(chapter_text: str) -> list[tuple[int, str]]:
    """按空行切块，返回 [(起始偏移, 原文片段)]，偏移是相对整章的。"""
    blocks: list[tuple[int, str]] = []
    cursor = 0
    for match in _PARA_SPLIT.finditer(chapter_text):
        blocks.append((cursor, chapter_text[cursor : match.start()]))
        cursor = match.end()
    blocks.append((cursor, chapter_text[cursor:]))
    return [(start, text) for start, text in blocks if text.strip()]


def _is_line_paragraph_style(chapter_text: str, blocks: list[tuple[int, str]]) -> bool:
    """整章一次性判断：这本书是不是「一行一段」排版。"""
    lines = [line for line in chapter_text.split("\n") if line.strip()]
    if len(blocks) < 1 or len(lines) < _LINE_STYLE_MIN_RATIO * len(blocks):
        return False
    if median(len(text) for _, text in blocks) < _LINE_STYLE_MIN_BLOCK:
        return False
    ended = sum(1 for line in lines if line.strip()[-1] in _LINE_ENDS)
    return ended / len(lines) >= _LINE_STYLE_MIN_ENDS


def split_segments(chapter_text: str) -> list[Segment]:
    """把一章切成段落，偏移逐段精确到原文（引用高亮靠它）。

    1. 先按空行切块；
    2. 若整章判定为「一行一段」排版，再在块内按单换行切；
    3. 单段仍超长时按 MAX_SEGMENT_CHARS 硬切，保证不会出现几万字的一段。
    """
    if not chapter_text:
        return []

    blocks = _blank_line_blocks(chapter_text)
    line_style = _is_line_paragraph_style(chapter_text, blocks)

    segments: list[Segment] = []
    for block_start, block in blocks:
        if line_style:
            line_start = block_start
            for line in block.split("\n"):
                if line.strip():
                    _emit_hard_cut(segments, line, line_start)
                line_start += len(line) + 1  # +1 跳过换行符本身
        else:
            _emit_hard_cut(segments, block, block_start)
    return segments


def _emit_hard_cut(segments: list[Segment], text: str, char_offset: int) -> None:
    """把一段文本追加为片段；超过上限就硬切成若干块。"""
    if len(text) <= MAX_SEGMENT_CHARS:
        segments.append(
            Segment(
                idx=len(segments),
                text=text.strip("\n"),
                char_offset=char_offset,
                kind=_classify(text),
            )
        )
        return

    chunk_start = 0
    while chunk_start < len(text):
        piece = text[chunk_start : chunk_start + MAX_SEGMENT_CHARS]
        segments.append(
            Segment(
                idx=len(segments),
                text=piece.strip("\n"),
                char_offset=char_offset + chunk_start,
                kind=_classify(piece),
            )
        )
        chunk_start += MAX_SEGMENT_CHARS


def chapter_char_count(segments: list[Segment]) -> int:
    """正文字数（不含空白），用于「4,182 字」这类展示与成本预估。"""
    return sum(len(s.text.replace(" ", "").replace("\n", "")) for s in segments)
