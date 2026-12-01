"""RRF（Reciprocal Rank Fusion）：把几路召回的排名合成一个。

为什么不直接把三路的分数加起来：**三路的量纲根本不同**——
向量余弦是 0~1，BM25 是 0~几十（实测同一段词级 11.79 / bigram 16.98），
直接相加等于让 BM25 单方面说了算。RRF 只看**名次**，天然免疫量纲差异：

    rrf(d) = Σ_i 1 / (k + rank_i(d))

`k` 取 60 是论文里的经验值：它压住「第一名远强于第二名」的倾向，
让「在某一路排第 3、另一路排第 5」的文档赢过「只在一路排第 1」的文档。
"""

from __future__ import annotations

from collections.abc import Iterable

DEFAULT_RRF_K = 60


def reciprocal_rank_fusion(
    ranked_lists: Iterable[Iterable[int]],
    *,
    k: int = DEFAULT_RRF_K,
) -> dict[int, float]:
    """每条 ranked_list 是「按相关度降序的 id 列表」，返回 id → RRF 分。"""
    scores: dict[int, float] = {}
    for ranked in ranked_lists:
        for rank, item in enumerate(ranked, start=1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
    return scores


def merge_rankings(
    ranked_lists: Iterable[Iterable[int]], *, k: int = DEFAULT_RRF_K, limit: int | None = None
) -> list[tuple[int, float]]:
    """融合并按分数降序返回 (id, score)。"""
    scores = reciprocal_rank_fusion(ranked_lists, k=k)
    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
    return ranked[:limit] if limit is not None else ranked
