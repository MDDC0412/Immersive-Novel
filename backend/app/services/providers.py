"""供应商业务：CRUD、密钥加解密、体检、默认项维护。

分层（AGENTS.md §4.1）：这里只写业务规则，出站 HTTP 一律交给 `app/providers/`。
"""

from __future__ import annotations

import json
import logging
import time
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import decrypt, encrypt, mask
from app.core.errors import AppError, ErrorCode
from app.db.models import Provider
from app.providers import embed as embed_provider
from app.providers import image as image_provider
from app.providers import llm as llm_provider
from app.providers import rerank as rerank_provider
from app.providers.base import ProviderSpec
from app.schemas.providers import (
    PROTOCOLS,
    ModelInfoOut,
    ModelListOut,
    ProviderCheck,
    ProviderIn,
    ProviderOut,
    ProviderUpdate,
)

logger = logging.getLogger("novel.providers")

KINDS: tuple[str, ...] = ("llm", "embed", "rerank", "tts", "image")

# 这几类没有模型名就完全没法工作；tts 留给 M5 再收紧
_MODEL_REQUIRED = {"llm", "embed", "rerank", "image"}

# 模型能力上限存在 extra_json 里，不占新的表列（design §3.4 的 extra_json 就是干这个的）
_LIMIT_KEYS = ("context_window", "max_output_tokens")

# 用户没填、网关也没自报时的兜底上限。取整千级别的保守值：
# 思考型模型（如 deepseek-v4.1-flash）会把一部分额度花在 reasoning 上，
# 给太小会导致正文 JSON 被截断，反而更贵。
DEFAULT_MAX_OUTPUT_TOKENS = 4096


# --------------------------------------------------------------------------- #
# 校验
# --------------------------------------------------------------------------- #
def _validate(kind: str, protocol: str, base_url: str, model: str) -> None:
    allowed = PROTOCOLS.get(kind, ())
    if protocol not in allowed:
        raise AppError(
            ErrorCode.PROVIDER_INVALID,
            f"{kind} 不支持协议 `{protocol}`，可选：{'、'.join(allowed)}。",
            status_code=400,
        )
    if not base_url.startswith(("http://", "https://")):
        raise AppError(
            ErrorCode.PROVIDER_INVALID,
            "base_url 必须以 http:// 或 https:// 开头。",
            status_code=400,
        )
    if kind in _MODEL_REQUIRED and not model.strip():
        raise AppError(
            ErrorCode.PROVIDER_INVALID,
            f"{kind} 必须填模型名，否则不知道该调哪个模型。",
            status_code=400,
        )


def _loads(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        return value
    return None


def _limits(extra: dict[str, Any]) -> tuple[int | None, int | None]:
    """从 extra_json 里取出 (最大上下文, 最大输出)。没有就是 None = 未知。"""
    return _positive_int(extra.get("context_window")), _positive_int(extra.get("max_output_tokens"))


def _merge_limits(target: dict[str, Any], **limits: Any) -> dict[str, Any]:
    merged = dict(target)
    for key in _LIMIT_KEYS:
        value = limits.get(key)
        if value is None:
            continue
        merged[key] = int(value)
    return merged


# --------------------------------------------------------------------------- #
# 行 → 对外模型 / ProviderSpec
# --------------------------------------------------------------------------- #
def to_out(provider: Provider) -> ProviderOut:
    """对外模型：密钥只出现打码值。"""
    key = decrypt(provider.api_key_enc)
    extra = _loads(provider.extra_json)
    context_window, max_output_tokens = _limits(extra)
    check: ProviderCheck | None = None
    if provider.last_check_json:
        try:
            check = ProviderCheck.model_validate_json(provider.last_check_json)
        except ValueError:
            check = None
    return ProviderOut(
        id=provider.id,
        kind=provider.kind,
        name=provider.name,
        protocol=provider.protocol,
        base_url=provider.base_url,
        model=provider.model,
        api_key_masked=mask(key),
        has_api_key=bool(key),
        is_default=provider.is_default,
        context_window=context_window,
        max_output_tokens=max_output_tokens,
        pricing=_loads(provider.pricing_json),
        capabilities=_loads(provider.capabilities_json),
        cost_class=provider.cost_class or "unknown",
        adapter=_loads(provider.extra_json).get("adapter") or {},
        last_check=check,
        created_at=provider.created_at,
    )


def to_spec(provider: Provider) -> ProviderSpec:
    extra = _loads(provider.extra_json)
    context_window, max_output_tokens = _limits(extra)
    # 单价单独存一列，但调用方（成本预估）只拿到 spec，所以并进 extra 一起给出去
    pricing = _loads(provider.pricing_json)
    if pricing:
        extra["pricing"] = pricing
    return ProviderSpec(
        kind=provider.kind,
        protocol=provider.protocol,
        base_url=provider.base_url,
        api_key=decrypt(provider.api_key_enc),
        model=provider.model,
        context_window=context_window,
        max_output_tokens=max_output_tokens,
        extra=extra,
    )


# --------------------------------------------------------------------------- #
# 查询
# --------------------------------------------------------------------------- #
async def list_providers(session: AsyncSession) -> list[Provider]:
    rows = await session.scalars(select(Provider).order_by(Provider.kind, Provider.id))
    return list(rows)


async def get_provider(session: AsyncSession, provider_id: int) -> Provider:
    provider = await session.get(Provider, provider_id)
    if provider is None:
        raise AppError(ErrorCode.PROVIDER_NOT_FOUND, "找不到这个供应商配置。", status_code=404)
    return provider


async def default_provider(session: AsyncSession, kind: str) -> Provider | None:
    """取某类能力的默认供应商；没标记默认时退化为同 kind 的第一条。"""
    provider = await session.scalar(
        select(Provider).where(Provider.kind == kind, Provider.is_default.is_(True))
    )
    if provider is not None:
        return provider
    return await session.scalar(
        select(Provider).where(Provider.kind == kind).order_by(Provider.id).limit(1)
    )


async def default_spec(session: AsyncSession, kind: str) -> ProviderSpec | None:
    """给检索 / 对话链路用：拿到该类能力的调用说明书，没有就返回 None（→ 降级）。"""
    provider = await default_provider(session, kind)
    return to_spec(provider) if provider is not None else None


# --------------------------------------------------------------------------- #
# 写入
# --------------------------------------------------------------------------- #
async def _clear_default(session: AsyncSession, kind: str, keep_id: int | None = None) -> None:
    stmt = update(Provider).where(Provider.kind == kind, Provider.is_default.is_(True))
    if keep_id is not None:
        stmt = stmt.where(Provider.id != keep_id)
    await session.execute(
        stmt.values(is_default=False).execution_options(synchronize_session="fetch")
    )


async def create_provider(session: AsyncSession, data: ProviderIn) -> Provider:
    _validate(data.kind, data.protocol, data.base_url, data.model)

    existing = await session.scalar(select(Provider.id).where(Provider.kind == data.kind).limit(1))
    # 该类第一个自动成为默认；用户显式指定也尊重
    make_default = data.is_default if data.is_default is not None else existing is None

    if make_default:
        await _clear_default(session, data.kind)

    provider = Provider(
        kind=data.kind,
        name=data.name.strip() or f"{data.kind}-{data.model or 'default'}",
        protocol=data.protocol,
        base_url=data.base_url.strip(),
        api_key_enc=encrypt(data.api_key or ""),
        model=data.model.strip(),
        extra_json=json.dumps(
            _merge_limits(
                {"adapter": data.adapter} if data.adapter else {},
                context_window=data.context_window,
                max_output_tokens=data.max_output_tokens,
            ),
            ensure_ascii=False,
        ),
        pricing_json=json.dumps(data.pricing, ensure_ascii=False),
        capabilities_json=json.dumps(data.capabilities, ensure_ascii=False),
        cost_class=data.cost_class,
        is_default=make_default,
    )
    session.add(provider)
    await session.commit()
    await session.refresh(provider)
    return provider


async def update_provider(
    session: AsyncSession, provider_id: int, data: ProviderUpdate
) -> Provider:
    provider = await get_provider(session, provider_id)
    fields = data.model_dump(exclude_unset=True)

    protocol = fields.get("protocol", provider.protocol)
    base_url = fields.get("base_url", provider.base_url)
    model = fields.get("model", provider.model)
    _validate(provider.kind, protocol, base_url, model)

    if "protocol" in fields:
        provider.protocol = protocol
    if "base_url" in fields:
        provider.base_url = base_url.strip()
    if "model" in fields:
        provider.model = model.strip()
    if "name" in fields and fields["name"] is not None:
        provider.name = fields["name"].strip()
    # api_key 只在显式传了字符串时才动：传空串 = 清空，不传 = 保持原值
    if "api_key" in fields and fields["api_key"] is not None:
        provider.api_key_enc = encrypt(fields["api_key"])
    if "pricing" in fields and fields["pricing"] is not None:
        provider.pricing_json = json.dumps(fields["pricing"], ensure_ascii=False)
    if "capabilities" in fields and fields["capabilities"] is not None:
        provider.capabilities_json = json.dumps(fields["capabilities"], ensure_ascii=False)
    if fields.get("cost_class"):
        provider.cost_class = fields["cost_class"]
    # 能力上限：传 null 或不传 = 不动，显式传数字才写
    if any(key in fields and fields[key] is not None for key in _LIMIT_KEYS):
        provider.extra_json = json.dumps(
            _merge_limits(
                _loads(provider.extra_json),
                context_window=fields.get("context_window"),
                max_output_tokens=fields.get("max_output_tokens"),
            )
        )
    if "adapter" in fields and fields["adapter"] is not None:
        extra = _loads(provider.extra_json)
        extra["adapter"] = fields["adapter"]
        provider.extra_json = json.dumps(extra, ensure_ascii=False)
    if fields.get("is_default"):
        await _clear_default(session, provider.kind, keep_id=provider.id)
        provider.is_default = True

    await session.commit()
    await session.refresh(provider)
    return provider


async def delete_provider(session: AsyncSession, provider_id: int) -> None:
    provider = await get_provider(session, provider_id)
    kind, was_default = provider.kind, provider.is_default
    await session.delete(provider)
    await session.commit()

    if was_default:
        # 删掉默认项后自动补一个，否则这类能力会「悄悄变成未配置」，很难发现
        heir = await session.scalar(
            select(Provider).where(Provider.kind == kind).order_by(Provider.id).limit(1)
        )
        if heir is not None:
            heir.is_default = True
            await session.commit()
            logger.info("默认 %s 被删除，已自动提升 provider#%s", kind, heir.id)


# --------------------------------------------------------------------------- #
# 体检
# --------------------------------------------------------------------------- #
async def _probe(spec: ProviderSpec) -> str:
    """按能力做一次最小可用性验证，返回一句人能看懂的结果。"""
    if spec.kind == "llm":
        result = await llm_provider.chat(
            spec,
            [{"role": "user", "content": "只回复两个字：可用"}],
            temperature=0,
            # 给足 512：思考型模型会先花掉一部分额度在 reasoning 上，
            # 给 32 这种小数字会让正文变成空字符串，把一个好供应商误判成坏的
            max_tokens=512,
            # 体检只要证明「能通」，不需要它思考——实测能把耗时砍掉一半以上
            reasoning="disabled",
        )
        text = result.text.strip()[:20]
        return f"对话可用，回复「{text}」，用量 {result.tokens_in}/{result.tokens_out} tokens"
    if spec.kind == "embed":
        result = await embed_provider.embed(spec, ["连接测试"])
        return f"向量化可用，维度 {result.dim}，用量 {result.tokens} tokens"
    if spec.kind == "rerank":
        docs = ["测试文档一：山门前的雪。", "测试文档二：无关的股票行情。"]
        result = await rerank_provider.rerank(spec, "山门", docs, top_n=2)
        return f"重排可用，返回 {len(result.hits)} 条，用量 {result.tokens} tokens"
    if spec.kind == "image":
        # 体检**不真的画一张**：那是要花钱的（用户反复强调额度）。
        # 能列出模型或 /health 通，就认为服务在；画不画得出来由第一次生成见分晓。
        models = await _models_of(spec)
        alive = await image_provider.health(spec)
        if not models and not alive:
            raise AppError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                "图像服务没有响应：/v1/models 与 /health 都不通。请检查地址，"
                "本地 MOSS 是否已启动。",
                status_code=503,
                retryable=True,
            )
        suffix = "（本地 /health 正常）" if alive else ""
        return f"图像服务可用，找到 {len(models)} 个模型{suffix}"
    # 其余（tts）在 M5 才落地，此处只验地址通不通
    models = await llm_provider.list_models(spec)
    return f"地址可达，模型列表 {len(models)} 个"


async def _models_of(spec: ProviderSpec) -> list[str]:
    """尽力取模型列表；取不到不算失败（有些网关根本不暴露 /models）。"""
    try:
        if spec.kind == "embed":
            return await embed_provider.list_models(spec)
        if spec.kind in ("llm", "tts", "image"):
            return await llm_provider.list_models(spec)
    except AppError:
        return []
    return []


def _infer_image_caps(provider: Provider, models: list[str]) -> None:
    """图像能力：能探的探、探不到的保持用户勾选。

    `text_to_image` / `image_edit` 从模型名保守推断；`reference_lock` 无法可靠探测
    （需求 §3.9），**只认用户显式勾选**，这里绝不自动打开。
    """
    inferred = image_provider.infer_capabilities(models or [provider.model])
    user = _loads(provider.capabilities_json)
    merged = dict(inferred)
    for key in inferred:
        if key in user:  # 用户填过的优先，别用推断覆盖人的判断
            merged[key] = bool(user[key])
    provider.capabilities_json = json.dumps(merged, ensure_ascii=False)


async def _autofill_limits(provider: Provider, spec: ProviderSpec) -> None:
    """网关自报了能力上限就落库；没自报就保持空，等用户在界面上填。

    绝不猜数字：拍错一个上下文长度会让分块和截断逻辑静默出错，比留空难查得多。
    """
    if provider.kind not in ("llm", "embed"):
        return
    extra = _loads(provider.extra_json)
    context_window, max_output_tokens = _limits(extra)
    if context_window is not None and max_output_tokens is not None:
        return
    try:
        infos = await llm_provider.list_model_infos(spec)
    except AppError:
        return
    match = next((info for info in infos if info.id == provider.model), None)
    if match is None:
        return
    provider.extra_json = json.dumps(
        _merge_limits(
            extra,
            context_window=match.context_window,
            max_output_tokens=match.max_output_tokens,
        )
    )


async def list_models(session: AsyncSession, provider_id: int) -> ModelListOut:
    """拉一次模型列表给前端做下拉选择，顺便带上能识别到的能力上限。"""
    provider = await get_provider(session, provider_id)
    spec = to_spec(provider)
    infos = await llm_provider.list_model_infos(spec)
    models = [
        ModelInfoOut(
            id=info.id,
            context_window=info.context_window,
            max_output_tokens=info.max_output_tokens,
        )
        for info in infos
    ]
    detected = any(item.context_window or item.max_output_tokens for item in models)
    return ModelListOut(models=models, limits_detected=detected)


async def check_provider(session: AsyncSession, provider_id: int) -> ProviderOut:
    """体检：真打一次上游，把结果写进 last_check_json。

    先做功能性探针再拉模型列表——重排类网关常常不暴露 /models，
    反过来会让一个能用的供应商被误判为坏。
    """
    provider = await get_provider(session, provider_id)
    spec = to_spec(provider)

    started = time.perf_counter()
    models: list[str] = []
    detail = ""
    error_code: str | None = None
    ok = False
    try:
        detail = await _probe(spec)
        ok = True
        models = await _models_of(spec)
        await _autofill_limits(provider, spec)
        if provider.kind == "image":
            _infer_image_caps(provider, models)
    except AppError as exc:
        error_code = exc.code
        detail = exc.message
    latency_ms = int((time.perf_counter() - started) * 1000)

    check = ProviderCheck(
        ok=ok,
        checked_at=datetime.now(UTC),
        latency_ms=latency_ms,
        models=models,
        detail=detail,
        error_code=error_code,
    )
    provider.last_check_json = check.model_dump_json()
    await session.commit()
    await session.refresh(provider)
    logger.info("体检 provider#%s %s：ok=%s %s", provider.id, spec.kind, ok, detail[:60])
    return to_out(provider)
