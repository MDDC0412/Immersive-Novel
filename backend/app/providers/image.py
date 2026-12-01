"""图像供应商出站适配：OpenAI 兼容 `POST /v1/images/generations`。

MOSS-Image 走的是同一套协议（预设地址 `http://127.0.0.1:8188/v1`），区别只在它额外提供
`/health` 与 `/v1/models`（模型名带 `-up` 的是放大/超分模型）。
按 AGENTS.md §4.5，所有出站请求都经过 `providers/base.py` 的统一出口。

降级约定（需求 §3.9）：模型不支持改图就退到「氛围插画」，连出图都不支持时
由上层返回「未配置」，绝不在这里假装成功。
"""

from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass, replace

from app.core.errors import AppError, ErrorCode
from app.providers.base import ProviderSpec, request_bytes, request_json, request_multipart

_SIZE_RE = re.compile(r"^(\d+)x(\d+)$")

# 生图不是「点一下就回」的请求：本地 MOSS 4 步约 50 s，50 步可到 5 分钟。
# 用 600 s 且**只试一次**——超时重试只会让用户多等一倍，而且服务端可能已经画完。
IMAGE_TIMEOUT = 600.0

# 模型名里带这些词的，才敢认为它支持「图生图 / 参考图」。
# 探不到就返回 None，交给用户在自己的供应商配置里勾选（需求 §3.9：reference_lock 无法可靠探测）。
_EDIT_HINTS = ("edit", "inpaint", "kontext", "image-to-image", "img2img")

# 允许用户塞进 extra_json 的透传参数。白名单而不是全透传：
# 多带一个网关不认识的字段就是一次 400。
_PASSTHROUGH = (
    "quality",
    "style",
    "steps",
    "guidance_scale",
    "negative_prompt",
    "response_format",
    "background",
)


@dataclass(slots=True)
class ImageResult:
    """一张生成结果。`data` 是图片字节，路径落盘由 services 层决定。"""

    data: bytes
    model: str
    width: int = 0
    height: int = 0
    seed: int | None = None


def _dims(size: str) -> tuple[int, int]:
    match = _SIZE_RE.match(size or "")
    if match is None:
        return 0, 0
    return int(match.group(1)), int(match.group(2))


def _payload_error(spec: ProviderSpec, payload: object) -> AppError | None:
    """有些网关 200 返回，但 body 里是 {"error": {...}}，必须当失败处理。"""
    if not isinstance(payload, dict):
        return AppError(
            ErrorCode.PROVIDER_BAD_RESPONSE,
            f"{spec.kind} 服务返回的结构看不懂，无法取图。",
            status_code=502,
        )
    error = payload.get("error")
    if not error:
        return None
    if isinstance(error, dict):
        message = str(error.get("message") or error.get("code") or "上游返回错误")
    else:
        message = str(error)
    return AppError(
        ErrorCode.PROVIDER_BAD_RESPONSE,
        f"生图服务拒绝了这次请求：{message[:200]}",
        status_code=502,
        detail={"model": spec.model},
    )


async def _decode(spec: ProviderSpec, payload: object) -> bytes:
    """把响应解成图片字节：`b64_json` 优先，其次 `url`（下载也走统一出口）。"""
    error = _payload_error(spec, payload)
    if error is not None:
        raise error
    assert isinstance(payload, dict)

    items = payload.get("data")
    if not isinstance(items, list) or not items:
        raise AppError(
            ErrorCode.PROVIDER_BAD_RESPONSE,
            "生图服务没有返回任何图片。",
            status_code=502,
            detail={"model": spec.model},
        )
    item = items[0] if isinstance(items[0], dict) else {}
    b64 = item.get("b64_json") or item.get("b64") or item.get("image")
    if isinstance(b64, str) and b64:
        try:
            return base64.b64decode(b64)
        except (binascii.Error, ValueError) as exc:
            raise AppError(
                ErrorCode.PROVIDER_BAD_RESPONSE,
                "生图服务返回的图片数据损坏，无法解码。",
                status_code=502,
            ) from exc

    url = item.get("url")
    if isinstance(url, str) and url.startswith(("http://", "https://")):
        data, _ = await request_bytes(spec, url)
        return data

    raise AppError(
        ErrorCode.PROVIDER_BAD_RESPONSE,
        "生图服务返回里既没有图片数据也没有下载地址。",
        status_code=502,
        detail={"model": spec.model, "keys": sorted(item)},
    )


def _body(spec: ProviderSpec, prompt: str, size: str, seed: int | None) -> dict[str, object]:
    body: dict[str, object] = {
        "model": spec.model,
        "prompt": prompt,
        "n": 1,
        "size": size,
    }
    if seed is not None:
        body["seed"] = seed
    for key in _PASSTHROUGH:
        value = spec.extra.get(key)
        if value not in (None, ""):
            body[key] = value
    return body


async def generate(
    spec: ProviderSpec,
    *,
    prompt: str,
    size: str = "1024x1024",
    seed: int | None = None,
) -> ImageResult:
    """文生图。"""
    if not prompt.strip():
        raise AppError(ErrorCode.BAD_REQUEST, "生图提示词是空的，无法生成。", status_code=400)

    slow = replace(spec, timeout=IMAGE_TIMEOUT)
    payload = await request_json(
        slow,
        "POST",
        f"{slow.root}/images/generations",
        json=_body(slow, prompt, size, seed),
        attempts=1,
    )
    data = await _decode(slow, payload)
    width, height = _dims(size)
    return ImageResult(data=data, model=slow.model, width=width, height=height, seed=seed)


async def edit(
    spec: ProviderSpec,
    *,
    prompt: str,
    image: bytes,
    size: str = "1024x1024",
    seed: int | None = None,
) -> ImageResult:
    """图生图 / 参考图锁定。模型不支持时由上层降级到 `generate`。"""
    if not image:
        raise AppError(ErrorCode.BAD_REQUEST, "参考图是空的，无法改写。", status_code=400)

    data: dict[str, str] = {
        "model": spec.model,
        "prompt": prompt,
        "n": "1",
        "size": size,
    }
    if seed is not None:
        data["seed"] = str(seed)
    for key in _PASSTHROUGH:
        value = spec.extra.get(key)
        if value not in (None, ""):
            data[key] = str(value)

    payload = await request_multipart(
        replace(spec, timeout=IMAGE_TIMEOUT),
        f"{spec.root}/images/edits",
        data=data,
        files={"image": ("reference.png", image, "image/png")},
        attempts=1,
    )
    raw = await _decode(spec, payload)
    width, height = _dims(size)
    return ImageResult(data=raw, model=spec.model, width=width, height=height, seed=seed)


async def health(spec: ProviderSpec) -> bool:
    """MOSS 一类的本地服务有 `/health`；没有这个端点不算错，交给模型列表判断。"""
    origin = spec.root
    if origin.endswith("/v1"):
        origin = origin[: -len("/v1")]
    try:
        resp = await request_bytes(spec, f"{origin}/health")
    except AppError:
        return False
    return bool(resp[0])


def infer_capabilities(models: list[str]) -> dict[str, bool]:
    """从模型名猜能力。只猜保守的一侧：猜不到就 False，绝不把不支持说成支持。"""
    joined = " ".join(models).lower()
    return {
        "text_to_image": True,
        "image_edit": any(hint in joined for hint in _EDIT_HINTS),
        # 本地 MOSS 用 `-up` 后缀表示「生成后自动超分」，这是能从模型名看出来的
        "upscale": any(name.endswith("-up") for name in models),
        "reference_lock": False,  # 无法可靠探测，必须用户显式勾选（需求 §3.9）
    }


def list_model_ids(payload: object) -> list[str]:
    """把 `/v1/models` 的响应解成模型 id 列表；结构不对就当空。"""
    if not isinstance(payload, dict):
        return []
    items = payload.get("data")
    if not isinstance(items, list):
        return []
    ids: list[str] = []
    for item in items:
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            ids.append(item["id"])
    return ids


__all__ = ["ImageResult", "edit", "generate", "health", "infer_capabilities", "list_model_ids"]
