"""分块策略：复用自 RAG 项目的算法，改造后针对中文小说。

每条用例都盯三件事：切得出来、块大小受控、**段落区间没丢**（引用靠它跳转）。
"""

from __future__ import annotations

import pytest

from app.core.errors import AppError
from app.services.indexing.chunk import (
    LOCAL_STRATEGIES,
    STRATEGY_HINT,
    STRATEGY_LABEL,
    Unit,
    _aggregate,
    _cosine,
    _merge_tiny,
    split_chapter,
    split_chapter_semantic,
    split_sentences,
)

CHAPTER = [
    Unit("山道走到尽头，雾气忽然浓了。韩立把包袱换到左肩，停了片刻。", 0),
    Unit("「来者何人？」石阶上有人喝道。韩立抬头，只看见一盏灯笼浮在半空。", 1),
    Unit("他没有答话。雪落在肩上，很快就化成了水。", 2),
    Unit("远处钟声响起。九年前他初上山时，也是这样的雪。", 3),
]


def _long_chapter(paragraphs: int = 30, chars: int = 120) -> list[Unit]:
    body = "韩立沿着山道向上走。" * (chars // 11 + 1)
    return [Unit(body[:chars], index) for index in range(paragraphs)]


# --------------------------------------------------------------------------- #
# 策略注册表：前端直接拿这两个表渲染下拉框
# --------------------------------------------------------------------------- #
def test_every_strategy_has_label_and_hint():
    for name in LOCAL_STRATEGIES:
        assert name in STRATEGY_LABEL, f"{name} 缺中文名"
        assert STRATEGY_HINT.get(name, "").strip(), f"{name} 缺说明"


# --------------------------------------------------------------------------- #
# 三种本地策略
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("strategy", LOCAL_STRATEGIES)
def test_strategy_produces_chunks(strategy):
    result = split_chapter(CHAPTER, strategy=strategy, target_chars=120)  # type: ignore[arg-type]
    assert result.count > 0
    assert result.strategy == strategy
    assert all(chunk.text.strip() for chunk in result.chunks)


@pytest.mark.parametrize("strategy", LOCAL_STRATEGIES)
def test_strategy_keeps_segment_range(strategy):
    """段落区间必须覆盖每一段的序号，否则引用跳不过去。"""
    result = split_chapter(CHAPTER, strategy=strategy, target_chars=120)  # type: ignore[arg-type]
    covered: set[int] = set()
    for chunk in result.chunks:
        assert 0 <= chunk.seg_start <= chunk.seg_end <= 3
        covered.update(range(chunk.seg_start, chunk.seg_end + 1))
    assert covered == {0, 1, 2, 3}


@pytest.mark.parametrize("strategy", LOCAL_STRATEGIES)
def test_strategy_sequential_idx(strategy):
    result = split_chapter(_long_chapter(), strategy=strategy, target_chars=200)  # type: ignore[arg-type]
    assert [chunk.idx for chunk in result.chunks] == list(range(result.count))


@pytest.mark.parametrize("strategy", LOCAL_STRATEGIES)
def test_strategy_respects_size(strategy):
    """块大小不能离谱地超过目标（聚合类允许少量溢出）。"""
    result = split_chapter(_long_chapter(), strategy=strategy, target_chars=200)  # type: ignore[arg-type]
    for chunk in result.chunks:
        assert chunk.char_count <= 200 * 2, f"{strategy} 出现超长块 {chunk.char_count}"


def test_sentence_strategy_really_splits_sentences():
    """句子策略下，块内不应出现「半句话」——块末尾总落在句末标点或段末。"""
    result = split_chapter(CHAPTER, strategy="sentence", target_chars=100)
    for chunk in result.chunks:
        assert chunk.text[-1] in "。！？…；」』\"'" or chunk.char_count < 100


def test_paragraph_strategy_keeps_short_paragraph_whole():
    """短段落不该被切开：块文本里应包含完整段落。"""
    result = split_chapter(CHAPTER, strategy="paragraph", target_chars=400)
    joined = "".join(chunk.text for chunk in result.chunks)
    for unit in CHAPTER:
        assert unit.text in joined


# --------------------------------------------------------------------------- #
# 内部工具
# --------------------------------------------------------------------------- #
def test_split_sentences_keeps_punctuation():
    parts = split_sentences("第一句。第二句！第三句？")
    assert len(parts) == 3
    assert all(part[-1] in "。！？" for part in parts)


def test_split_sentences_handles_ellipsis_as_one_boundary():
    """省略号整体算一个边界，不能切成一串「…」。"""
    parts = split_sentences("他张了张嘴……什么也没说。")
    assert len(parts) == 2
    assert parts[0].endswith("……")


def test_aggregate_merges_units_and_tracks_range():
    units = [Unit(f"第{index}句，长度适中。", index) for index in range(12)]
    drafts = _aggregate(units, target=40)
    assert len(drafts) > 1
    assert drafts[0].seg_start == 0
    assert drafts[-1].seg_end == 11


def test_merge_tiny_folds_tail_into_previous():
    from app.services.indexing.chunk import ChunkDraft

    drafts = [
        ChunkDraft(idx=0, text="这是一个足够长的块。" * 8, seg_start=0, seg_end=0),
        ChunkDraft(idx=1, text="短", seg_start=1, seg_end=1),
    ]
    merged = _merge_tiny(drafts)
    assert len(merged) == 1
    assert merged[0].seg_end == 1


def test_cosine_basics():
    assert _cosine([1.0, 2.0], [1.0, 2.0]) == pytest.approx(1.0)
    assert _cosine([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)
    assert _cosine([], [1.0]) == 0.0
    assert _cosine([0.0, 0.0], [1.0, 1.0]) == 0.0


# --------------------------------------------------------------------------- #
# 参数校验
# --------------------------------------------------------------------------- #
def test_unknown_strategy_lists_options():
    with pytest.raises(AppError) as exc:
        split_chapter(CHAPTER, strategy="fixed")
    assert "recursive" in exc.value.message


def test_target_chars_bounds_enforced():
    with pytest.raises(AppError):
        split_chapter(CHAPTER, target_chars=10)
    with pytest.raises(AppError):
        split_chapter(CHAPTER, target_chars=99999)


def test_semantic_requires_embedding_entry():
    with pytest.raises(AppError) as exc:
        split_chapter(CHAPTER, strategy="semantic")
    assert "semantic" in exc.value.message


async def test_semantic_splits_on_similarity_drop():
    """话题转折处断开：前两句同向、后两句另一个方向，应切出两块。

    注意每块必须超过 MIN_CHUNK_CHARS（60 字），否则会被「碎块合并」并回前一块——
    那是另一条规则，不该由这条用例验证。
    """

    async def fake_embed(texts: list[str]) -> list[list[float]]:
        return [[1.0, 0.0] if "山" in text or "雪" in text else [0.0, 1.0] for text in texts]

    units = [
        Unit("山道走到尽头，雾气更浓了，韩立把包袱换到左肩，脚步放慢，听着自己的心跳。", 0),
        Unit("雪落在肩头，很快化成水，他抬手抹了一把脸，继续往上走，身后的脚印被雪填平。", 0),
        Unit("交易所今日开盘即跳水，三千余只个股飘绿，成交量明显萎缩，融资盘被迫平仓。", 1),
        Unit("基金经理在晨会上说，这轮净值回撤主要来自成长股估值的系统性下修，与基本面无关。", 1),
    ]
    result = await split_chapter_semantic(units, embed_fn=fake_embed, target_chars=400)
    assert result.count == 2
    assert result.chunks[0].seg_start == 0
    assert result.chunks[1].seg_end == 1
    assert any("断开了" in warning for warning in result.warnings)


async def test_semantic_falls_back_when_no_sentences():
    async def fake_embed(texts: list[str]) -> list[list[float]]:
        return [[1.0, 0.0] for _ in texts]

    result = await split_chapter_semantic([Unit("没有标点的一段话", 0)], embed_fn=fake_embed)
    assert result.count == 1
