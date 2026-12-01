"""切章的三层降级必须逐层可验证（AGENTS.md §7 必测清单）。"""

from __future__ import annotations

import pytest

from app.services.ingest.chapter_split import rebuild_by_ranges, split_chapters

NOVEL = """第一章 山雨

山道走到尽头，雾就浓了。

韩立把包袱换到左肩。

第二章 夜灯

两盏灯笼浮在半空。

第三章 山门

「来者何人。」

"""


def test_standard_chinese_chapters():
    chapters = split_chapters(NOVEL)
    assert [c.title for c in chapters] == ["第一章 山雨", "第二章 夜灯", "第三章 山门"]
    assert all(c.source == "regex" for c in chapters)
    assert [c.idx for c in chapters] == [0, 1, 2]
    assert "雾就浓了" in chapters[0].text
    assert "两盏灯笼" in chapters[1].text
    # 标题行本身不应该出现在正文里
    assert not chapters[0].text.startswith("第一章")


def test_volume_markers_count_as_chapters():
    """「上部/中部/下部」是分卷标题——《三体2》整部只有这三个词分卷。

    不认它，整部 30 多万字会被吞进上一章（实测如此）。
    """
    text = (
        "序章\n\n这是序章的正文内容。\n\n"
        "上部 面壁者\n\n上部的正文。\n\n"
        "中部 咒语\n\n中部正文。\n\n"
        "下部 黑暗森林\n\n下部正文。"
    )
    titles = [c.title for c in split_chapters(text)]
    assert "上部 面壁者" in titles
    assert "下部 黑暗森林" in titles


def test_scene_markers_count_as_chapters():
    """「【时间地点】」这类场景标记也算章节边界——《三体3》全文都这样分节。"""
    text = (
        "第一部\n\n【公元1453年5月，魔法师之死】\n\n魔法师站在城墙上。\n\n"
        "【危机纪元元年，生命选项】\n\n云天明坐在窗前。"
    )
    chapters = split_chapters(text)
    titles = [c.title for c in chapters]
    assert "【公元1453年5月，魔法师之死】" in titles
    assert "【危机纪元元年，生命选项】" in titles


def test_chapter_without_body_is_dropped():
    """只有标题、没有正文的空章要丢掉，否则目录里会出现一堆 0 字章。"""
    text = "第二部\n\n【某一场景】\n\n这一章有正文。\n\n【另一场景】\n\n也是有正文的。"
    chapters = split_chapters(text)
    assert all(c.text.strip() for c in chapters)
    assert "第二部" not in [c.title for c in chapters]


def test_preamble_becomes_opening_chapter():
    text = "这是一段前言，说明本书的来历与写法。\n\n" + NOVEL
    chapters = split_chapters(text)
    assert chapters[0].title == "开篇"
    assert chapters[0].source in {"weak", "regex"}
    assert "前言" in chapters[0].text
    assert chapters[1].title == "第一章 山雨"


def test_markdown_headings_use_heading_source():
    text = "# 第一章 山雨\n\n正文一。\n\n# 第二章 夜灯\n\n正文二。\n"
    chapters = split_chapters(text, hint="md")
    assert [c.title for c in chapters] == ["第一章 山雨", "第二章 夜灯"]
    assert all(c.source == "heading" for c in chapters)


def test_special_sections_recognized():
    text = "楔子\n\n很久以前。\n\n第一章 起\n\n正文。\n\n尾声\n\n结束。\n"
    chapters = split_chapters(text)
    titles = [c.title for c in chapters]
    assert "楔子" in titles and "尾声" in titles


def test_no_headings_falls_back_to_size_split():
    # 完全没有章节标记：必须仍然切出多块，且不抛异常
    body = "。".join(["这是一句正文"] * 400)
    chapters = split_chapters(body, fallback_size=1000)
    assert len(chapters) >= 2
    assert all(c.source == "fallback" for c in chapters)
    assert all(c.text for c in chapters)


def test_single_heading_is_not_enough():
    # 只有 1 个结构信号时不应被当成成功，要继续降级
    text = "第一章 唯一\n\n" + "正文内容。" * 500
    chapters = split_chapters(text, fallback_size=1000)
    assert len(chapters) >= 2
    # 不能出现「只切了 1 章」的结果
    assert not (len(chapters) == 1 and chapters[0].source == "regex")


def test_weak_signal_splitting():
    text = (
        "开场\n\n" + "正文一。" * 80 + "\n\n"
        "中间\n\n" + "正文二。" * 80 + "\n\n"
        "收束\n\n" + "正文三。" * 80
    )
    chapters = split_chapters(text)
    assert len(chapters) >= 3
    assert any(c.source == "weak" for c in chapters)


def test_blank_input_returns_empty():
    assert split_chapters("   \n\n  ") == []


def test_crlf_and_bom_are_normalized():
    text = "\ufeff第一章 甲\r\n\r\n正文甲。\r\n\r\n第二章 乙\r\n\r\n正文乙。\r\n"
    chapters = split_chapters(text)
    assert len(chapters) == 2
    assert chapters[0].title == "第一章 甲"
    assert "\r" not in chapters[0].text


@pytest.mark.parametrize(
    ("text", "expect_title"),
    [
        ("第1回 开始\n\n正文。\n\n第2回 继续\n\n正文。\n", "第1回 开始"),
        ("第三卷 风起\n\n正文。\n\n第四卷 云涌\n\n正文。\n", "第三卷 风起"),
        ("第 十 二 章 远行\n\n正文。\n\n第十三章 归来\n\n正文。\n", "第 十 二 章 远行"),
    ],
)
def test_chapter_number_variants(text, expect_title):
    chapters = split_chapters(text)
    assert chapters[0].title == expect_title


def test_rebuild_by_ranges_marks_manual():
    text = "第一章 甲\n\n正文甲。\n\n第二章 乙\n\n正文乙。\n"
    chapters = split_chapters(text)
    ranges = [(c.title, c.char_start, c.char_end) for c in chapters]
    rebuilt = rebuild_by_ranges(text, ranges)
    assert [c.source for c in rebuilt] == ["manual", "manual"]
    assert [c.title for c in rebuilt] == ["第一章 甲", "第二章 乙"]
    assert "正文甲" in rebuilt[0].text


def test_merge_two_chapters_by_range():
    text = "第一章 甲\n\n正文甲。\n\n第二章 乙\n\n正文乙。\n"
    chapters = split_chapters(text)
    merged = rebuild_by_ranges(
        text,
        [("合章", chapters[0].char_start, chapters[1].char_end)],
    )
    assert len(merged) == 1
    assert "正文甲" in merged[0].text and "正文乙" in merged[0].text
