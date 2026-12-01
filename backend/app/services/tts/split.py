"""分句与句子分类。

分句是朗读的地基：一句一音频，播放进度按句索引走。
规则必须可测（AGENTS.md §7：省略号、引号嵌套、破折号）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# 句末标点。注意「——」（破折号）不算句末，「……」算。
_TERMINATORS = "。！？!?…；;"
_CLOSERS = "」』”’\"'）)】》"

_SENTENCE = re.compile(
    rf"[^{_TERMINATORS}]*[{_TERMINATORS}]+[{_CLOSERS}]*"  # 正常句：到标点 + 收尾引号
    rf"|[^{_TERMINATORS}]+$"  # 末尾没有标点的残句
)

_OPENERS = "「『“‘\"'（(【《"


@dataclass(slots=True)
class Sentence:
    text: str
    start: int
    end: int
    kind: str  # narration | dialogue


def classify(text: str) -> str:
    """以引号开头视为对白；这条规则覆盖面有限，但零成本且不会错判旁白。"""
    stripped = text.strip()
    return "dialogue" if stripped and stripped[0] in _OPENERS else "narration"


def split_sentences(text: str) -> list[Sentence]:
    """把一段拆成句子，保留在原段内的字符区间（前端靠它做句级高亮）。"""
    if not text:
        return []

    sentences: list[Sentence] = []
    for match in _SENTENCE.finditer(text):
        chunk = match.group(0)
        if not chunk.strip():
            continue
        start, end = match.start(), match.end()

        # 去掉首尾空白，但同步修正区间，保证 text[start:end] 与内容一致
        while start < end and text[start].isspace():
            start += 1
        while end > start and text[end - 1].isspace():
            end -= 1
        content = text[start:end]
        if not content:
            continue

        sentences.append(Sentence(text=content, start=start, end=end, kind=classify(content)))
    return sentences


def split_chapter(segments: list[tuple[int, str]]) -> list[tuple[int, str, int, int, str]]:
    """整章分句。输入 [(段落序号, 段落文本)]，输出 (段落序号, 句子, 起点, 终点, 类型)。"""
    rows: list[tuple[int, str, int, int, str]] = []
    for seg_idx, seg_text in segments:
        for sentence in split_sentences(seg_text):
            rows.append((seg_idx, sentence.text, sentence.start, sentence.end, sentence.kind))
    return rows
