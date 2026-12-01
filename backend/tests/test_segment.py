"""段落锚点必须精确：读、听、图三条线全靠它定位。"""

from __future__ import annotations

from app.services.ingest.segment import chapter_char_count, split_segments

CHAPTER = """山道走到尽头，雾就浓了。

韩立把包袱换到左肩，停下来喘了一口气。

「来者何人。」

声音是从雾里传出来的。"""


def test_segments_split_by_blank_line():
    segs = split_segments(CHAPTER)
    assert len(segs) == 4
    assert [s.idx for s in segs] == [0, 1, 2, 3]


def test_offsets_point_back_to_source():
    segs = split_segments(CHAPTER)
    for seg in segs:
        assert CHAPTER[seg.char_offset : seg.char_offset + len(seg.text)] == seg.text


def test_quote_kind_detected():
    segs = split_segments(CHAPTER)
    kinds = [s.kind for s in segs]
    assert kinds[2] == "quote"
    assert kinds[0] == "para"


def test_single_newline_does_not_split():
    text = "第一句。\n第二句。\n第三句。"
    segs = split_segments(text)
    assert len(segs) == 1
    assert segs[0].text == text


def test_long_block_falls_back_to_line_split():
    """「一行一段」的排版（实体书转 txt）：超过 1200 字的块要按换行切开。

    否则《三体》那种 92 万字的书只会切出几十个几千字的巨型段落，
    引用跳转会粗糙到没用。
    """
    lines = [f"第{index}行，这是一段不长不短的正文内容。" for index in range(200)]
    text = "\n".join(lines)
    segs = split_segments(text)
    assert len(segs) == 200
    assert all(seg.text == line for seg, line in zip(segs, lines, strict=True))
    # 偏移必须逐行精确
    for seg in segs:
        assert text[seg.char_offset : seg.char_offset + len(seg.text)] == seg.text


def test_short_block_still_keeps_single_newline():
    """短块里的单换行仍然不拆——避免把正常段落切碎。"""
    text = "第一句。\n第二句。\n第三句。" * 5  # 仍远小于 1200 字
    assert len(split_segments(text)) == 1


def test_heading_kind():
    segs = split_segments("# 小标题\n\n正文。")
    assert segs[0].kind == "heading"


def test_char_count_ignores_whitespace():
    segs = split_segments("一二三\n\n四 五")
    assert chapter_char_count(segs) == 5


def test_empty_input():
    assert split_segments("") == []
    assert split_segments("   \n\n  ") == []
