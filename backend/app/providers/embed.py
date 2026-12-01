"""OpenAI 兼容协议的 Embedding 适配。

分批是必须的：多数网关对单次 `input` 的**条数**和**总 token**都有上限。
踩过的坑：一次发 64 个 400 字的块（约 25K 字符）被上游 400 掉——条数没超，token 超了。
所以这里同时按条数与字符数切批，并且遇到 400 会把这一批对半再拆一次（二分降级），
而不是让整章向量化直接失败。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.core.errors import AppError, ErrorCode
from app.providers.base import ProviderSpec, request_json

# 单次请求的硬上限：条数与字符数取小者先到
MAX_BATCH_ITEMS = 16
MAX_BATCH_CHARS = 4000

# 二分降级的最大深度，避免病态输入把请求拆成无限多次
MAX_SPLIT_DEPTH = 4


@dataclass(slots=True)
class EmbedResult:
    vectors: list[list[float]]
    dim: int
    tokens: int


def endpoint(spec: ProviderSpec) -> str:
    return f"{spec.root}/embeddings"


def parse_embeddings(body: Any) -> tuple[list[list[float]], int]:
    """返回 (向量列表, tokens)。按 `index` 排序，保证与输入顺序一致。"""
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, list) or not data:
        raise AppError(
            ErrorCode.PROVIDER_BAD_RESPONSE,
            "Embedding 返回里没有向量数据，可能是接口地址指错了地方。",
            status_code=502,
        )
    try:
        ordered = sorted(data, key=lambda item: item.get("index", 0))
        vectors = [[float(x) for x in item["embedding"]] for item in ordered]
    except (KeyError, TypeError, ValueError) as exc:
        raise AppError(
            ErrorCode.PROVIDER_BAD_RESPONSE,
            "Embedding 返回的向量结构不认识。",
            status_code=502,
        ) from exc
    usage = body.get("usage") or {}
    return vectors, int(usage.get("total_tokens") or usage.get("prompt_tokens") or 0)


def make_batches(texts: list[str]) -> list[list[str]]:
    """按条数 + 字符数切批。单个超长文本自己成一批（不切碎它）。"""
    batches: list[list[str]] = []
    current: list[str] = []
    chars = 0
    for text in texts:
        if current and (len(current) >= MAX_BATCH_ITEMS or chars + len(text) > MAX_BATCH_CHARS):
            batches.append(current)
            current, chars = [], 0
        current.append(text)
        chars += len(text)
    if current:
        batches.append(current)
    return batches


async def _embed_batch(
    spec: ProviderSpec, batch: list[str], depth: int = 0
) -> tuple[list[list[float]], int]:
    """请求一批；上游嫌参数大（400）时对半拆开重试。"""
    if not batch:
        return [], 0
    try:
        body = await request_json(
            spec,
            "POST",
            endpoint(spec),
            json={"model": spec.model, "input": batch},
        )
    except AppError as exc:
        # 400 多半是「这一批太大」；单条还失败就是真错（模型名不对、维度不支持），不再拆
        if (
            exc.code == ErrorCode.PROVIDER_BAD_RESPONSE
            and len(batch) > 1
            and depth < MAX_SPLIT_DEPTH
        ):
            middle = len(batch) // 2
            left_vectors, left_tokens = await _embed_batch(spec, batch[:middle], depth + 1)
            right_vectors, right_tokens = await _embed_batch(spec, batch[middle:], depth + 1)
            return left_vectors + right_vectors, left_tokens + right_tokens
        raise

    vectors, tokens = parse_embeddings(body)
    if len(vectors) != len(batch):
        raise AppError(
            ErrorCode.PROVIDER_BAD_RESPONSE,
            f"Embedding 返回条数不对：发了 {len(batch)} 条，回了 {len(vectors)} 条。",
            status_code=502,
        )
    return vectors, tokens


async def embed(spec: ProviderSpec, texts: list[str]) -> EmbedResult:
    """分批向量化；返回顺序与 `texts` 严格一致。"""
    if not texts:
        return EmbedResult(vectors=[], dim=0, tokens=0)

    vectors: list[list[float]] = []
    tokens = 0
    for batch in make_batches(texts):
        got, used = await _embed_batch(spec, batch)
        vectors.extend(got)
        tokens += used

    return EmbedResult(vectors=vectors, dim=len(vectors[0]), tokens=tokens)


def parse_models(body: Any) -> list[str]:
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, list):
        return []
    return sorted(str(item.get("id", "")) for item in data if isinstance(item, dict))


async def list_models(spec: ProviderSpec) -> list[str]:
    body = await request_json(spec, "GET", f"{spec.root}/models")
    return parse_models(body)
