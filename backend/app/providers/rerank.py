"""重排适配：四种协议。

| protocol     | 端点                                                        | 请求体                    |
|--------------|-------------------------------------------------------------|---------------------------|
| `openai`     | `{base}/reranks`（base 形如 `https://host/compatible-api/v1`） | 扁平 `query` + `documents` |
| `siliconflow`| `{base}/rerank`（base 形如 `https://api.siliconflow.cn/v1`）   | 扁平                       |
| `cohere`     | `{base}/rerank`（base 形如 `https://api.cohere.com/v1`）       | 扁平                       |
| `dashscope`  | `{base}/services/rerank/text-rerank/text-rerank`（base 形如 `https://host/api/v1`） | 嵌套 `input` + `parameters` |

注意 `openai` 的前缀是 **compatible-api**，不是 `compatible-mode`：后者只挂
chat/embeddings，打 `/reranks` 会 404（实测）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.core.errors import AppError, ErrorCode
from app.providers.base import ProviderSpec, request_json

# 支持重排的协议；新增协议必须同时加进这里和 schemas/providers.py 的校验
RERANK_PROTOCOLS = ("openai", "siliconflow", "cohere", "dashscope")

# 扁平结构的协议 → 端点后缀
_FLAT_ENDPOINTS = {
    "openai": "/reranks",
    "siliconflow": "/rerank",
    "cohere": "/rerank",
}
_NATIVE_ENDPOINT = "/services/rerank/text-rerank/text-rerank"


@dataclass(slots=True)
class RerankHit:
    index: int
    """对应输入 documents 的下标。"""
    score: float


@dataclass(slots=True)
class RerankResult:
    hits: list[RerankHit]
    tokens: int = 0


def is_native(protocol: str) -> bool:
    return protocol == "dashscope"


def endpoint(spec: ProviderSpec) -> str:
    if is_native(spec.protocol):
        return f"{spec.root}{_NATIVE_ENDPOINT}"
    suffix = _FLAT_ENDPOINTS.get(spec.protocol)
    if suffix is None:
        raise AppError(
            ErrorCode.PROVIDER_INVALID,
            f"不认识的重排协议 `{spec.protocol}`，可选：{'、'.join(RERANK_PROTOCOLS)}。",
            status_code=400,
        )
    return f"{spec.root}{suffix}"


def build_body(
    spec: ProviderSpec,
    query: str,
    documents: list[str],
    *,
    top_n: int | None = None,
    instruct: str | None = None,
) -> dict[str, Any]:
    if is_native(spec.protocol):
        parameters: dict[str, Any] = {"return_documents": False}
        if top_n is not None:
            parameters["top_n"] = top_n
        if instruct:
            parameters["instruct"] = instruct
        return {
            "model": spec.model,
            "input": {"query": query, "documents": documents},
            "parameters": parameters,
        }

    body: dict[str, Any] = {"model": spec.model, "query": query, "documents": documents}
    if top_n is not None:
        body["top_n"] = top_n
    if instruct:
        body["instruct"] = instruct
    return body


def parse_rerank(body: Any) -> tuple[list[RerankHit], int]:
    """两种响应形状都认：扁平 `results` 与原生 `output.results`。"""
    if not isinstance(body, dict):
        raise AppError(
            ErrorCode.PROVIDER_BAD_RESPONSE, "重排返回的不是 JSON 对象。", status_code=502
        )

    raw = body.get("results")
    if raw is None:
        output = body.get("output")
        if isinstance(output, dict):
            raw = output.get("results")
    if not isinstance(raw, list):
        raise AppError(
            ErrorCode.PROVIDER_BAD_RESPONSE,
            "重排返回里没有 results，可能是接口地址或协议选错了。",
            status_code=502,
        )

    hits: list[RerankHit] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            hits.append(RerankHit(index=int(item["index"]), score=float(item["relevance_score"])))
        except (KeyError, TypeError, ValueError):
            continue
    hits.sort(key=lambda hit: hit.score, reverse=True)

    usage = body.get("usage") or {}
    tokens = int(usage.get("total_tokens") or usage.get("prompt_tokens") or 0)
    return hits, tokens


async def rerank(
    spec: ProviderSpec,
    query: str,
    documents: list[str],
    *,
    top_n: int | None = None,
    instruct: str | None = None,
) -> RerankResult:
    if not documents:
        return RerankResult(hits=[], tokens=0)
    body = await request_json(
        spec,
        "POST",
        endpoint(spec),
        json=build_body(spec, query, documents, top_n=top_n, instruct=instruct),
    )
    hits, tokens = parse_rerank(body)
    return RerankResult(hits=hits, tokens=tokens)
