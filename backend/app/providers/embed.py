"""OpenAI 兼容协议的 Embedding 适配。

分批是必须的：多数网关对单次 `input` 条数有上限（常见 32 / 64 / 2048），
一次塞 3000 个块会直接被 400 掉。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.core.errors import AppError, ErrorCode
from app.providers.base import ProviderSpec, request_json

BATCH_SIZE = 32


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


async def embed(spec: ProviderSpec, texts: list[str]) -> EmbedResult:
    """分批向量化；返回顺序与 `texts` 严格一致。"""
    if not texts:
        return EmbedResult(vectors=[], dim=0, tokens=0)

    vectors: list[list[float]] = []
    tokens = 0
    for start in range(0, len(texts), BATCH_SIZE):
        batch = texts[start : start + BATCH_SIZE]
        body = await request_json(
            spec,
            "POST",
            endpoint(spec),
            json={"model": spec.model, "input": batch},
        )
        got, used = parse_embeddings(body)
        if len(got) != len(batch):
            raise AppError(
                ErrorCode.PROVIDER_BAD_RESPONSE,
                f"Embedding 返回条数不对：发了 {len(batch)} 条，回了 {len(got)} 条。",
                status_code=502,
            )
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
