"""段落锚点必须精确：读、听、图三条线全靠它定位。

两种排版都要覆盖：**空行分段**（Word 导出 / Markdown）与 **一行一段**（实体书转 txt、网文），
外加容易误判的 **硬换行**（每 80 字折行的 txt，行尾没有句末标点）。
"""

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


def test_short_text_with_single_newlines_is_not_split():
    """短文本里的单换行不拆——避免把正常段落切碎。"""
    text = "第一句。\n第二句。\n第三句。"
    segs = split_segments(text)
    assert len(segs) == 1
    assert segs[0].text == text


def test_heading_kind():
    segs = split_segments("# 小标题\n\n正文。")
    assert segs[0].kind == "heading"


def test_char_count_ignores_whitespace():
    segs = split_segments("一二三\n\n四 五")
    assert chapter_char_count(segs) == 5


def test_empty_input():
    assert split_segments("") == []
    assert split_segments("   \n\n  ") == []


# --------------------------------------------------------------------------- #
# 「一行一段」排版（实体书转 txt / 网文）
# --------------------------------------------------------------------------- #
def _line_style_chapter(lines: int = 200) -> str:
    # 每行都是一个完整的自然段（以句号收尾），这才是「一行一段」的真实形态
    sentence = "韩立沿着山道向上走，风雪越来越大，他把衣领竖起来。"
    return "\n".join(sentence for _ in range(lines))


def test_line_paragraph_layout_splits_every_line():
    """一行一段的书：整章只有一处空行块，但每行都是一个自然段，必须逐行切开。

    《三体》实测踩到的坑：逐块判断（块长 > 1200 才切）会漏掉「886 字的块里塞了 15 段」，
    读者看到的是一整面墙的字。
    """
    text = _line_style_chapter()
    segs = split_segments(text)
    assert len(segs) == 200
    assert all("\n" not in seg.text for seg in segs)
    for seg in segs:
        assert text[seg.char_offset : seg.char_offset + len(seg.text)] == seg.text


def test_hard_wrapped_text_is_not_split_per_line():
    """硬换行的 txt（每 80 字折行、行尾没有句末标点）不能被当成一行一段。"""
    paragraph = "韩立沿着山道向上走" * 20  # 长句，会被折成多行且行尾无标点
    wrapped = "\n".join(paragraph[i : i + 40] for i in range(0, len(paragraph), 40))
    text = f"{wrapped}\n\n{wrapped}"
    segs = split_segments(text)
    assert len(segs) == 2, "硬换行被误判成一行一段，句子会被拦腰切断"
    assert all("\n" in seg.text for seg in segs)


def test_oversized_single_line_is_hard_cut():
    """单行几万字（损坏文件）要硬切，不能产生一个巨型段落。"""
    segs = split_segments("韩" * 5000)
    assert len(segs) > 1
    assert max(len(seg.text) for seg in segs) <= 1200
