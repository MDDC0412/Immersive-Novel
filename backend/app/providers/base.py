"""供应商出站的唯一出口（AGENTS.md §4.5）。

规则：
1. 任何模块都不许自己 new httpx 客户端，一律走 `request_json`。
2. 上游错误必须翻译成 AppError：`5xx / 429 / 超时 / 连接失败` 可重试，
   `4xx 参数 / 鉴权 / 地址不对` 不可重试——重试只会放大账单，不会变好。
3. 密钥只放在 Authorization 头里，不进 URL、不进日志、不进异常文本。
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.core.errors import AppError, ErrorCode

logger = logging.getLogger("novel.provider")

# 可重试的状态码：限流 + 上游 5xx
_RETRY_STATUS = {429, 500, 502, 503, 504}
_MAX_ATTEMPTS = 3
_BACKOFF_BASE = 0.5  # 秒：0.5 → 1.0

_client: httpx.AsyncClient | None = None


@dataclass(frozen=True, slots=True)
class ProviderSpec:
    """一次出站调用需要的全部信息。由 services/ 层从数据库行装配。"""

    kind: str
    protocol: str
    base_url: str
    api_key: str
    model: str
    timeout: float = 60.0
    # 模型能力上限：网关的 /models 大多不返回，识别不到就由用户填（None = 未知）
    context_window: int | None = None
    max_output_tokens: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def root(self) -> str:
        """去掉尾部斜杠的地址前缀，拼端点时用。"""
        return self.base_url.rstrip("/")


def _http() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(
            timeout=httpx.Timeout(60.0, connect=10.0),
            # trust_env=False：httpx 默认会读 Windows 注册表里的系统代理，
            # 而本机那个代理是坏的，表现为「所有请求都失败在一个和代码无关的地方」。
            trust_env=False,
        )
    return _client


async def close_client() -> None:
    """lifespan 收尾时调用。"""
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


def _describe(spec: ProviderSpec) -> str:
    """日志里只出现「哪一类能力、哪个模型」，不出现密钥和完整 URL 的凭据部分。"""
    return f"kind={spec.kind} model={spec.model or '-'}"


def _unavailable(spec: ProviderSpec, reason: str) -> AppError:
    return AppError(
        ErrorCode.PROVIDER_UNAVAILABLE,
        f"{spec.kind} 服务连不上：{reason}。请到「模型供应商」检查地址，或稍后重试。",
        status_code=503,
        retryable=True,
    )


def _snippet(resp: httpx.Response, limit: int = 200) -> str:
    """上游错误文本的前 200 字。上游不会回显我们的密钥，且长度受限，可安全进 detail。"""
    text = (resp.text or "").strip().replace("\n", " ")
    return text[:limit]


def _translate_status(spec: ProviderSpec, resp: httpx.Response) -> AppError:
    """把上游状态码翻译成可重试 / 不可重试的 AppError。"""
    return _translate(spec, resp.status_code, _snippet(resp))


def _translate(spec: ProviderSpec, code: int, snippet: str) -> AppError:
    if code in (401, 403):
        return AppError(
            ErrorCode.PROVIDER_AUTH_FAILED,
            f"{spec.kind} 服务拒绝了密钥。请到「模型供应商」重新填一次。",
            status_code=502,
            detail=snippet,
        )
    if code == 404:
        return AppError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            f"{spec.kind} 的接口地址不对（404）。请检查 base_url 是否少写或多写了路径。",
            status_code=502,
            detail=snippet,
        )
    if code == 429:
        return AppError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            f"{spec.kind} 服务限流了（429），已重试仍失败，请稍后再试。",
            status_code=503,
            retryable=True,
            detail=snippet,
        )
    if code in _RETRY_STATUS or code >= 500:
        return AppError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            f"{spec.kind} 服务暂时不可用（{code}），已重试仍失败。",
            status_code=503,
            retryable=True,
            detail=snippet,
        )
    return AppError(
        ErrorCode.PROVIDER_BAD_RESPONSE,
        f"{spec.kind} 服务返回 {code}：请求参数不被接受。",
        status_code=502,
        detail=snippet,
    )


async def request_json(
    spec: ProviderSpec,
    method: str,
    url: str,
    *,
    json: Any | None = None,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    attempts: int = _MAX_ATTEMPTS,
) -> Any:
    """发出站请求并返回解析后的 JSON。

    可重试错误按 0.5s / 1.0s 退避重试；不可重试的错误立刻抛出。
    `attempts=1` 用于本地生图这类「一次就要几十秒、重试只会加倍等待」的调用。
    `headers` 只给自定义 TTS 适配器用：它要带自己的鉴权头。
    """
    merged: dict[str, str] = {"Content-Type": "application/json"}
    if spec.api_key:
        merged["Authorization"] = f"Bearer {spec.api_key}"
    if headers:
        merged.update({key: value for key, value in headers.items() if value})

    last_error: AppError | None = None
    for attempt in range(1, max(1, attempts) + 1):
        try:
            resp = await _http().request(
                method,
                url,
                headers=merged,
                json=json,
                params=params,
                timeout=httpx.Timeout(spec.timeout, connect=10.0),
            )
        except httpx.TimeoutException:
            last_error = _unavailable(spec, "请求超时")
            logger.warning("%s 超时（第 %d 次）", _describe(spec), attempt)
        except httpx.HTTPError as exc:
            # 连接被拒 / DNS 失败 / TLS 握手失败等，类型名足够定位，不含密钥
            last_error = _unavailable(spec, f"连接失败（{type(exc).__name__}）")
            logger.warning(
                "%s 连接失败（第 %d 次）：%s", _describe(spec), attempt, type(exc).__name__
            )
        else:
            if resp.status_code < 400:
                try:
                    return resp.json()
                except ValueError as exc:
                    raise AppError(
                        ErrorCode.PROVIDER_BAD_RESPONSE,
                        f"{spec.kind} 服务返回的不是合法 JSON，无法解析。",
                        status_code=502,
                        detail=_snippet(resp),
                    ) from exc
            last_error = _translate_status(spec, resp)
            if not last_error.retryable:
                raise last_error
            logger.warning(
                "%s 返回 %d（第 %d 次），将重试", _describe(spec), resp.status_code, attempt
            )

        if attempt < _MAX_ATTEMPTS:
            await asyncio.sleep(_BACKOFF_BASE * (2 ** (attempt - 1)))

    assert last_error is not None  # 循环必然要么返回要么设过 last_error
    raise last_error


async def request_bytes(
    spec: ProviderSpec,
    url: str,
    *,
    method: str = "GET",
    params: dict[str, Any] | None = None,
) -> tuple[bytes, str]:
    """取一份二进制资源（图片 URL、音频文件），返回 (内容, content-type)。

    和 `request_json` 一样走统一出口与重试，绝不自己 new 客户端（AGENTS.md §4.5）。
    """
    headers = {}
    if spec.api_key:
        headers["Authorization"] = f"Bearer {spec.api_key}"

    last_error: AppError | None = None
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        try:
            resp = await _http().request(
                method,
                url,
                headers=headers,
                params=params,
                timeout=httpx.Timeout(spec.timeout, connect=10.0),
            )
        except httpx.TimeoutException:
            last_error = _unavailable(spec, "下载超时")
            logger.warning("%s 下载超时（第 %d 次）", _describe(spec), attempt)
        except httpx.HTTPError as exc:
            last_error = _unavailable(spec, f"下载失败（{type(exc).__name__}）")
            logger.warning(
                "%s 下载失败（第 %d 次）：%s", _describe(spec), attempt, type(exc).__name__
            )
        else:
            if resp.status_code < 400:
                return resp.content, resp.headers.get("content-type", "")
            last_error = _translate_status(spec, resp)
            if not last_error.retryable:
                raise last_error

        if attempt < _MAX_ATTEMPTS:
            await asyncio.sleep(_BACKOFF_BASE * (2 ** (attempt - 1)))

    assert last_error is not None
    raise last_error


async def request_binary(
    spec: ProviderSpec,
    method: str,
    url: str,
    *,
    json_body: Any | None = None,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    attempts: int = _MAX_ATTEMPTS,
) -> tuple[bytes, str]:
    """取二进制响应（TTS 的音频、图片下载）。

    和 `request_json` 共用重试与错误翻译；`attempts=1` 用于 TTS 这种「重试只会让用户
    多等一遍」的调用。
    """
    merged: dict[str, str] = {}
    if json_body is not None:
        merged["Content-Type"] = "application/json"
    if spec.api_key:
        merged["Authorization"] = f"Bearer {spec.api_key}"
    if headers:
        merged.update({key: value for key, value in headers.items() if value})

    last_error: AppError | None = None
    for attempt in range(1, max(1, attempts) + 1):
        try:
            resp = await _http().request(
                method,
                url,
                headers=merged,
                json=json_body,
                params=params,
                timeout=httpx.Timeout(spec.timeout, connect=10.0),
            )
        except httpx.TimeoutException:
            last_error = _unavailable(spec, "音频请求超时")
            logger.warning("%s 音频请求超时（第 %d 次）", _describe(spec), attempt)
        except httpx.HTTPError as exc:
            last_error = _unavailable(spec, f"音频请求失败（{type(exc).__name__}）")
            logger.warning(
                "%s 音频请求失败（第 %d 次）：%s", _describe(spec), attempt, type(exc).__name__
            )
        else:
            if resp.status_code < 400:
                return resp.content, resp.headers.get("content-type", "")
            last_error = _translate_status(spec, resp)
            if not last_error.retryable:
                raise last_error

        if attempt < _MAX_ATTEMPTS:
            await asyncio.sleep(_BACKOFF_BASE * (2 ** (attempt - 1)))

    assert last_error is not None
    raise last_error


async def request_multipart(
    spec: ProviderSpec,
    url: str,
    *,
    data: dict[str, str],
    files: dict[str, tuple[str, bytes, str]],
    attempts: int = _MAX_ATTEMPTS,
) -> Any:
    """multipart 上传（图生图 / 参考图）。返回解析后的 JSON。"""
    headers = {}
    if spec.api_key:
        headers["Authorization"] = f"Bearer {spec.api_key}"

    last_error: AppError | None = None
    for attempt in range(1, max(1, attempts) + 1):
        try:
            resp = await _http().post(
                url,
                headers=headers,
                data=data,
                files=files,
                timeout=httpx.Timeout(spec.timeout, connect=10.0),
            )
        except httpx.TimeoutException:
            last_error = _unavailable(spec, "上传超时")
        except httpx.HTTPError as exc:
            last_error = _unavailable(spec, f"上传失败（{type(exc).__name__}）")
        else:
            if resp.status_code < 400:
                try:
                    return resp.json()
                except ValueError as exc:
                    raise AppError(
                        ErrorCode.PROVIDER_BAD_RESPONSE,
                        f"{spec.kind} 服务返回的不是合法 JSON，无法解析。",
                        status_code=502,
                        detail=_snippet(resp),
                    ) from exc
            last_error = _translate_status(spec, resp)
            if not last_error.retryable:
                raise last_error

        if attempt < _MAX_ATTEMPTS:
            await asyncio.sleep(_BACKOFF_BASE * (2 ** (attempt - 1)))

    assert last_error is not None
    raise last_error


async def stream_json(
    spec: ProviderSpec,
    method: str,
    url: str,
    *,
    payload: Any | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """逐行读 SSE，产出解析后的 JSON 对象（`data: {...}` 里那个）。

    流式请求不做重试：已经开始往用户那边吐字了，重来一遍会让答案重复。
    出错就抛 AppError，由上层决定「降级成非流式」还是「直接告诉用户」。

    参数名用 `payload` 而不是 `json`：叫 `json` 会把 `json` 模块遮蔽掉，
    然后在里面调 `json.loads` 直接炸（踩过）。
    """
    headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
    if spec.api_key:
        headers["Authorization"] = f"Bearer {spec.api_key}"

    try:
        async with _http().stream(
            method,
            url,
            headers=headers,
            json=payload,
            timeout=httpx.Timeout(spec.timeout, connect=10.0),
        ) as resp:
            if resp.status_code >= 400:
                body = (await resp.aread()).decode("utf-8", "replace")[:200]
                raise _translate(spec, resp.status_code, body)

            async for line in resp.aiter_lines():
                line = line.strip()
                if not line or not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    break
                try:
                    chunk = json.loads(payload)
                except ValueError:
                    continue
                if isinstance(chunk, dict):
                    yield chunk
    except httpx.TimeoutException as exc:
        raise _unavailable(spec, "流式请求超时") from exc
    except httpx.HTTPError as exc:
        raise _unavailable(spec, f"连接失败（{type(exc).__name__}）") from exc
