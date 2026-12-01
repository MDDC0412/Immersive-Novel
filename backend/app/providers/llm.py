"""OpenAI 兼容协议的 LLM 适配。

只负责「协议 ↔ Python 对象」的翻译，不做业务判断（AGENTS.md §4.1）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from app.core.errors import AppError, ErrorCode
from app.providers.base import ProviderSpec, request_json

# 一条消息的最小形状：{"role": "user"|"system"|"assistant", "content": "..."}
Message = dict[str, str]

# 思考模式档位。网关各家的字段名不一样，这里统一成三档：
#   disabled → 尽量不思考（结构化抽取、摘要这类「有标准答案」的活）
#   default  → 不加任何参数，让服务端按默认策略来
#   low/high/max → 显式指定思考强度（问答这类需要推理的活）
ReasoningLevel = Literal["disabled", "default", "low", "high", "max"]


@dataclass(slots=True)
class ChatResult:
    text: str
    tokens_in: int
    tokens_out: int
    model: str
    reasoning_tokens: int = 0


def endpoint(spec: ProviderSpec) -> str:
    return f"{spec.root}/chat/completions"


def build_body(
    spec: ProviderSpec,
    messages: list[Message],
    *,
    temperature: float = 0.2,
    max_tokens: int | None = None,
    json_mode: bool = False,
    reasoning: ReasoningLevel = "default",
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": spec.model,
        "messages": messages,
        "temperature": temperature,
    }
    if max_tokens is not None:
        body["max_tokens"] = max_tokens
    if json_mode:
        # 不是所有网关都认这个字段，调用方要能接受它被忽略
        body["response_format"] = {"type": "json_object"}

    # 思考控制是**两套字段**，实测（deepseek-v4.1-flash）：
    #   thinking.type=disabled：7.3s → 3.2s，reasoning token 161 → 126
    #   reasoning_effort=high：reasoning token 196（最多）
    # 注意它是「混合思考」模型，disabled 只能把思考压到很低，**到不了 0**，
    # 所以对外文案一律说「压低思考」，不说「关闭思考」。
    if reasoning == "disabled":
        body["thinking"] = {"type": "disabled"}
    elif reasoning in ("low", "high", "max"):
        body["reasoning_effort"] = reasoning
    return body


def parse_chat(body: Any, spec: ProviderSpec) -> ChatResult:
    """从 chat/completions 响应里取出文本与用量。"""
    try:
        choice = body["choices"][0]
        text = choice["message"].get("content") or ""
        usage = body.get("usage") or {}
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise AppError(
            ErrorCode.PROVIDER_BAD_RESPONSE,
            "LLM 返回的结构不认识（缺少 choices/message），可能是接口地址指错了地方。",
            status_code=502,
        ) from exc

    if not text.strip():
        # 思考型模型可能把内容全放进了 reasoning，正文为空；这属于「调用成功但没法用」，
        # 直接报出来比让上层拿到空字符串去写坏数据要好。
        raise AppError(
            ErrorCode.PROVIDER_BAD_RESPONSE,
            "LLM 返回了空内容（可能是思考型模型把 token 全用在推理上了，或 max_tokens 太小）。",
            status_code=502,
        )

    return ChatResult(
        text=text,
        tokens_in=int(usage.get("prompt_tokens") or 0),
        tokens_out=int(usage.get("completion_tokens") or 0),
        model=str(body.get("model") or spec.model),
        reasoning_tokens=int(
            (usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0
        ),
    )


async def chat(
    spec: ProviderSpec,
    messages: list[Message],
    *,
    temperature: float = 0.2,
    max_tokens: int | None = None,
    json_mode: bool = False,
    reasoning: ReasoningLevel = "default",
) -> ChatResult:
    body = await request_json(
        spec,
        "POST",
        endpoint(spec),
        json=build_body(
            spec,
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            json_mode=json_mode,
            reasoning=reasoning,
        ),
    )
    return parse_chat(body, spec)


def parse_models(body: Any) -> list[str]:
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, list):
        return []
    return sorted(str(item.get("id", "")) for item in data if isinstance(item, dict))


async def list_models(spec: ProviderSpec) -> list[str]:
    body = await request_json(spec, "GET", f"{spec.root}/models")
    return parse_models(body)


# 各家网关给能力上限起的字段名不一样，能认几个认几个；一个都没有就返回 None
_CONTEXT_KEYS = ("context_length", "context_window", "max_context_length", "max_model_len")
_OUTPUT_KEYS = ("max_output_tokens", "max_completion_tokens", "max_tokens")


@dataclass(slots=True)
class ModelInfo:
    id: str
    context_window: int | None = None
    max_output_tokens: int | None = None


def _first_int(item: dict[str, Any], keys: tuple[str, ...]) -> int | None:
    for key in keys:
        value = item.get(key)
        if isinstance(value, bool):
            continue
        if isinstance(value, int) and value > 0:
            return value
        if isinstance(value, str) and value.isdigit() and int(value) > 0:
            return int(value)
    return None


def parse_model_infos(body: Any) -> list[ModelInfo]:
    """从 /models 里尽力提取「上下文长度 / 最大输出」。

    大多数 OpenAI 兼容网关只回 id，这里就必须返回 None——
    宁可让人工填，也不要拍一个假数字上去，那会让分块和截断逻辑静默出错。
    """
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, list):
        return []
    infos: list[ModelInfo] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        model_id = str(item.get("id", ""))
        if not model_id:
            continue
        infos.append(
            ModelInfo(
                id=model_id,
                context_window=_first_int(item, _CONTEXT_KEYS),
                max_output_tokens=_first_int(item, _OUTPUT_KEYS),
            )
        )
    infos.sort(key=lambda info: info.id)
    return infos


async def list_model_infos(spec: ProviderSpec) -> list[ModelInfo]:
    body = await request_json(spec, "GET", f"{spec.root}/models")
    return parse_model_infos(body)
