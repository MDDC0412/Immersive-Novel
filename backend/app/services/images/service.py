"""插图业务：按场景生成、预生成排队、失败占位、导出。

分层（AGENTS.md §4.1）：业务规则都在这里，出站 HTTP 交给 `providers/image.py`。
生图是 IO（打本地/云端图像服务），**不进进程池**；与本地 TTS 共用「一次只跑一个」的
GPU 互斥——落地方式是任务队列的 `DEFAULT_KIND_LIMITS["image"] = 1`（见 workers/queue.py）。
"""

from __future__ import annotations

import io
import json
import logging
import uuid
import zipfile
from dataclasses import dataclass, replace
from pathlib import Path

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import paths
from app.core.errors import AppError, ErrorCode
from app.db.models import (
    Book,
    Chapter,
    Entity,
    ImageAsset,
    Provider,
    ReadingProgress,
    Scene,
    TaskJob,
)
from app.providers import image as image_provider
from app.providers.base import ProviderSpec
from app.providers.image import ImageResult
from app.services import providers as provider_service
from app.services import usage
from app.services.images import cast as cast_service
from app.services.images import prompt as prompt_builder
from app.services.images import scenes as scene_service
from app.workers.queue import JobQueue, report

logger = logging.getLogger("novel.images")

KIND_IMAGE = "image"

# 每章张数的硬上限：需求写 2–4，测试期建议 1；超过 4 不批准（额度会失控）。
MAX_PER_CHAPTER = 4

# 画幅 → 基础生成尺寸。MOSS 的长边上限是 960，这里就按 960 给；
# 云端服务会自己缩放，传 960 也够用（省得白掏 4K 的钱）。
_BASE_SIZES: dict[str, tuple[int, int]] = {
    "16:9": (960, 540),
    "3:2": (960, 640),
    "1:1": (960, 960),
    "2:3": (640, 960),
}
ASPECTS: tuple[str, ...] = tuple(_BASE_SIZES)
UPSCALE_FACTOR = 4


def target_size(aspect: str, *, upscale: bool) -> str:
    """画幅 → 请求里的 `size`。

    普通模型：size 就是生成尺寸（长边 960）。
    `-up` 变体：MOSS 把 size 当**目标尺寸**，内部按 1/4 生成再超分，所以乘 4 到 4K。
    """
    width, height = _BASE_SIZES.get(aspect) or _BASE_SIZES["16:9"]
    if upscale:
        width, height = width * UPSCALE_FACTOR, height * UPSCALE_FACTOR
    return f"{width}x{height}"


def resolve_model(model: str, flags: dict[str, bool], *, upscale: bool) -> tuple[str, bool]:
    """要不要切到超分变体。服务没声明 support 就老老实实画普通图，不报错。"""
    if not upscale:
        return model, False
    if model.endswith("-up"):
        return model, True
    if flags.get("upscale"):
        return f"{model}-up", True
    return model, False


@dataclass(slots=True)
class ProviderState:
    provider: Provider | None
    spec: ProviderSpec | None
    tier: str  # ambient | character | reference
    detail: str

    @property
    def ready(self) -> bool:
        return self.provider is not None and self.spec is not None


def caps(provider: Provider) -> dict[str, bool]:
    """供应商自报/用户勾选的能力开关：text_to_image / image_edit / reference_lock。"""
    try:
        raw = json.loads(provider.capabilities_json or "{}")
    except ValueError:
        return {}
    return {str(k): bool(v) for k, v in raw.items()} if isinstance(raw, dict) else {}


TIERS: tuple[str, ...] = ("auto", "ambient", "character", "reference")
_TIER_ORDER = {"ambient": 0, "character": 1, "reference": 2}


def best_tier(provider: Provider | None) -> str:
    """按能力能到的最高档。`reference_lock` 只认用户勾选。"""
    if provider is None:
        return "ambient"
    flags = caps(provider)
    if flags.get("image_edit") and flags.get("reference_lock"):
        return "reference"
    if flags.get("image_edit"):
        return "character"
    return "ambient"


def resolve_tier(provider: Provider | None, requested: str = "auto") -> str:
    """用户选了档位就用选的（不允许超过能力上限），否则取最高档。

    需求 §3.9 + 用户 2026-12-01：模型支持就默认用最好的，但用户能选；
    选了做不到的（参考图锁定需要 image_edit + reference_lock）就退回能用的最高档，
    不报错——降级优先。
    """
    if provider is None:
        return "ambient"
    best = best_tier(provider)
    if requested not in _TIER_ORDER:
        return best
    if requested == "reference":
        flags = caps(provider)
        if not (flags.get("image_edit") and flags.get("reference_lock")):
            return best
    return requested


async def current_provider(session: AsyncSession) -> ProviderState:
    provider = await provider_service.default_provider(session, "image")
    if provider is None or not provider.base_url:
        return ProviderState(
            provider=None,
            spec=None,
            tier="ambient",
            detail="未配置图像模型：插图不可用，只出场景卡（可复制提示词去外部生成）",
        )
    spec = provider_service.to_spec(provider)
    check_ok = True
    if provider.last_check_json:
        try:
            check_ok = bool(json.loads(provider.last_check_json).get("ok", True))
        except ValueError:
            check_ok = True
    if not check_ok:
        return ProviderState(
            provider=provider,
            spec=spec,
            tier=resolve_tier(provider),
            detail=f"{provider.model or provider.name}：最近一次体检未通过，生图可能失败",
        )
    return ProviderState(provider=provider, spec=spec, tier=resolve_tier(provider), detail="")


# --------------------------------------------------------------------------- #
# 落盘
# --------------------------------------------------------------------------- #
def _ext_of(data: bytes) -> str:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return ".png"


def _target_path(book_id: int, chapter_idx: int, scene_idx: int, asset_key: str, ext: str) -> Path:
    """绝对路径只在这里拼，且一律走 core/paths.py（AGENTS.md §2.10）。"""
    folder = paths.images_dir() / str(book_id)
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"ch{chapter_idx:04d}_s{scene_idx:02d}_{asset_key}{ext}"


async def _save(scene: Scene, chapter: Chapter, result: ImageResult) -> Path:
    ext = _ext_of(result.data)
    target = _target_path(scene.book_id, chapter.idx, scene.idx, uuid.uuid4().hex[:8], ext)
    # 先写临时文件再改名：中途挂掉不会留半张图给前端
    tmp = target.with_suffix(target.suffix + ".part")
    tmp.write_bytes(result.data)
    tmp.replace(target)
    return target


# --------------------------------------------------------------------------- #
# 单场景生成（worker 调用）
# --------------------------------------------------------------------------- #
async def _load_reference(
    session: AsyncSession, scene: Scene, members: list[cast_service.CastMember] | None = None
) -> bytes | None:
    """参考图锁定：优先用本幕角色的角色卡参考图，其次用书里最近一张已就绪的图。"""
    for member in members or []:
        entity = await session.get(Entity, member.id)
        if entity is not None and entity.reference_path:
            data = cast_service.reference_bytes(entity)
            if data:
                return data

    row = await session.scalar(
        select(ImageAsset)
        .where(
            ImageAsset.book_id == scene.book_id,
            ImageAsset.is_current.is_(True),
            ImageAsset.scene_id != scene.id,
        )
        .order_by(ImageAsset.created_at.desc())
        .limit(1)
    )
    if row is None:
        return None
    try:
        return (paths.data_dir() / row.path).read_bytes()
    except OSError:
        return None


def _upstream_reason(exc: AppError) -> str:
    """把上游错误压成一句人话。

    网关常见两种回法：`{"error":{"message":"..."}}` 或一段纯文本；两种都抽出来，
    否则界面上只剩「503，已重试仍失败」，用户不知道到底哪里不对。
    """
    detail = exc.detail
    if isinstance(detail, str) and detail:
        text = detail.strip()
        if text.startswith("{"):
            try:
                data = json.loads(text)
                if isinstance(data, dict):
                    error = data.get("error")
                    if isinstance(error, dict):
                        text = str(error.get("message") or error.get("code") or text)
                    elif isinstance(error, str):
                        text = error
            except ValueError:
                pass
        if text and text not in exc.message:
            return f"{exc.message}（{text[:160]}）"
    return exc.message


async def generate_for_scene(
    session: AsyncSession,
    scene_id: int,
    *,
    aspect_ratio: str = "16:9",
    upscale: bool = False,
    tier: str = "auto",
) -> ImageAsset:
    """生成（或重新生成）一个场景的图。失败时把场景标成 failed 并写清原因。

    `tier` 是用户选的档位（auto/ambient/character/reference）；选不到就退回能用的最高档。
    `aspect_ratio` 决定画幅；`upscale=True` 时若有 `-up` 变体就切过去（4K），
    服务没声明支持就退回普通尺寸，不报错（降级优先）。
    """
    scene = await session.get(Scene, scene_id)
    if scene is None:
        raise AppError(ErrorCode.NOT_FOUND, "要画的那个场景不存在。", status_code=404)
    chapter = await session.get(Chapter, scene.chapter_id)
    if chapter is None:
        raise AppError(ErrorCode.NOT_FOUND, "场景所属的章节不存在。", status_code=404)

    state = await current_provider(session)
    if not state.ready or state.provider is None or state.spec is None:
        message = state.detail or "未配置图像模型"
        scene.image_status = "failed"
        scene.error = message
        await session.commit()
        raise AppError(ErrorCode.CAPABILITY_MISSING, message, retryable=False)

    scene.image_status = "generating"
    scene.error = ""
    scene.attempts += 1
    await session.commit()

    tier = resolve_tier(state.provider, tier)
    # 角色卡：只有 character / reference 档位才需要「这一幕有谁」
    members: list[cast_service.CastMember] = []
    if tier in ("character", "reference"):
        members = await cast_service.resolve_cast(session, scene)
    people = [(m.name, m.appearance) for m in members]
    text = prompt_builder.build(scene.prompt, tier=tier, style=scene.style, cast=people)
    reference: bytes | None = None
    if tier == "reference":
        reference = await _load_reference(session, scene, members)
        if reference is None:
            # 支持参考图锁定但眼下没有可参考的图 → 降级到角色卡，不失败
            tier = "character"
            text = prompt_builder.build(scene.prompt, tier=tier, style=scene.style, cast=people)
    seed = scene.seed
    if seed is None and members:
        # 同一幕同一批角色 → 同一个 seed，换角色就换脸
        seed = cast_service.combine_seed(scene.book_id, members)
    elif seed is None and tier == "character":
        seed = prompt_builder.stable_seed(scene.book_id, f"scene-{scene.id}")

    flags = caps(state.provider)
    model, use_upscale = resolve_model(state.spec.model, flags, upscale=upscale)
    spec = replace(state.spec, model=model) if model != state.spec.model else state.spec
    size = target_size(aspect_ratio, upscale=use_upscale)

    try:
        if tier == "reference" and reference is not None:
            result = await image_provider.edit(
                spec, prompt=text, image=reference, size=size, seed=seed
            )
        else:
            result = await image_provider.generate(spec, prompt=text, size=size, seed=seed)
    except AppError as exc:
        scene.image_status = "failed"
        scene.error = _upstream_reason(exc)[:500]
        await session.commit()
        logger.warning("场景 %s 生成失败：%s", scene.id, scene.error)
        raise
    except Exception as exc:  # 未预期错误也要落成占位，别卡在 generating
        scene.image_status = "failed"
        scene.error = f"{type(exc).__name__}: {exc}"[:500]
        await session.commit()
        raise

    target = await _save(scene, chapter, result)
    rel = paths.rel_to_data(target)

    await usage.record_image(
        session,
        state.provider,
        count=1,
        book_id=scene.book_id,
        ref_type="scene",
        ref_id=scene.id,
        note=f"tier={tier}",
    )
    if use_upscale:
        await usage.record_image(
            session,
            state.provider,
            count=1,
            upscale=True,
            book_id=scene.book_id,
            ref_type="scene",
            ref_id=scene.id,
        )

    # 旧的候选图只取消「当前」标记，不删文件：用户可能还想换回去
    await session.execute(
        update(ImageAsset)
        .where(ImageAsset.scene_id == scene.id, ImageAsset.is_current.is_(True))
        .values(is_current=False)
    )
    asset = ImageAsset(
        scene_id=scene.id,
        book_id=scene.book_id,
        path=rel,
        prompt_used=text,
        provider_id=state.provider.id,
        model=result.model,
        width=result.width,
        height=result.height,
        seed=result.seed,
        is_current=True,
    )
    session.add(asset)
    scene.image_path = rel
    scene.image_status = "ready"
    scene.error = ""
    scene.seed = result.seed
    await session.commit()
    await session.refresh(asset)
    logger.info("场景 %s 出图完成：%s（%s）", scene.id, rel, result.model)
    return asset


# --------------------------------------------------------------------------- #
# 入队
# --------------------------------------------------------------------------- #
def _priority_for(chapter_idx: int, current_idx: int | None) -> int:
    """三级优先级：当前章 0 / 下一章 1 / 全书顺序 2（需求 §3.9）。"""
    if current_idx is None:
        return 2
    if chapter_idx == current_idx:
        return 0
    if chapter_idx == current_idx + 1:
        return 1
    return 2


async def _current_chapter_idx(session: AsyncSession, book_id: int) -> int | None:
    row = await session.get(ReadingProgress, book_id)
    return row.chapter_idx if row is not None else None


async def prefetch_chapters(
    session: AsyncSession,
    queue: JobQueue,
    book_id: int,
    chapter_idxs: list[int],
    *,
    per_chapter_min: int = 0,
    per_chapter_max: int = 1,
    force: bool = False,
    aspect_ratio: str = "16:9",
    upscale: bool = False,
    tier: str = "auto",
    stats: dict[str, int] | None = None,
) -> tuple[list[TaskJob], int]:
    """给指定章预生成插图。返回 (任务列表, 跳过/空跑的章节数)。

    - 每章最多 `per_chapter_max` 张（硬上限 4）；场景不够就按实际数量；
    - 可用场景少于 `per_chapter_min`、没有场景 → 该章 0 张，不算失败；
    - 已经 ready 的场景默认跳过，`force=True` 才重画；
    - **没有摘要的章也会先按规则切场景**（长章 2–3 幕），这样「当前章 + 下一章」
      在没跑摘要时也能出图；
    - 画幅与超分写进任务 payload，由 worker 执行时读取（入队时还不知道用哪个模型）。

    `stats` 可选：把「为什么没入队」的计数带出去，接口据此给具体提示，而不是一句
    「可能场景不足」。
    """
    counters = stats if stats is not None else {}
    counters.setdefault("max_zero", 0)
    counters.setdefault("no_scene", 0)
    counters.setdefault("already", 0)
    counters.setdefault("enqueued", 0)

    book = await session.get(Book, book_id)
    if book is None:
        raise AppError(ErrorCode.NOT_FOUND, "这本书不存在。", status_code=404)

    current_idx = await _current_chapter_idx(session, book_id)
    max_count = max(0, min(MAX_PER_CHAPTER, per_chapter_max))
    min_count = max(0, min(max_count, per_chapter_min))
    payload_json = json.dumps(
        {"aspect_ratio": aspect_ratio, "upscale": bool(upscale), "tier": tier},
        ensure_ascii=False,
    )

    jobs: list[TaskJob] = []
    if max_count == 0:
        counters["max_zero"] = len(chapter_idxs)
        return jobs, len(chapter_idxs)

    skipped = 0
    for idx in chapter_idxs:
        chapter = await session.scalar(
            select(Chapter).where(Chapter.book_id == book_id, Chapter.idx == idx)
        )
        if chapter is None:
            continue
        # 先同步场景：有摘要用模型场景，没摘要且够长就用规则场景
        await scene_service.sync_chapter(session, chapter.id)
        scenes = await scene_service.list_for_chapter(session, chapter.id)
        if not scenes or len(scenes) < min_count:
            counters["no_scene"] += 1
            skipped += 1
            continue
        for scene in scenes[:max_count]:
            # 已经在排队/生成中的不重复入队；已就绪的除非 force 才重画
            if scene.image_status in ("queued", "generating") and not force:
                counters["already"] += 1
                continue
            if scene.image_status == "ready" and not force:
                counters["already"] += 1
                continue
            retry = scene.image_status == "failed"
            # 先入队再改状态：反过来的话，入队失败会把这章永久留在「排队中」，
            # 界面既点不动也等不到结果。
            job = await queue.enqueue(
                session,
                KIND_IMAGE,
                book_id=book_id,
                ref_id=scene.id,
                priority=_priority_for(chapter.idx, current_idx),
                payload_json=payload_json,
                force=force or retry,
            )
            # 用条件更新而不是直接赋值：worker 可能已经抢到这条任务并写入了更新的
            # 状态（generating / ready / failed），无条件赋值会把它们覆盖回 queued，
            # 界面就永久停在「排队中」而任务早跑完了。
            # 另外复用到的若是 `done` 的旧任务，其实什么都没排，不能标排队。
            if job.status in ("queued", "running"):
                await session.execute(
                    update(Scene)
                    .where(Scene.id == scene.id, Scene.image_status.in_(("pending", "failed")))
                    .values(image_status="queued", error="")
                )
                await session.commit()
            jobs.append(job)
            counters["enqueued"] += 1
    return jobs, skipped


async def regenerate_scene(
    session: AsyncSession,
    queue: JobQueue,
    scene_id: int,
    *,
    aspect_ratio: str = "16:9",
    upscale: bool = False,
    tier: str = "auto",
) -> TaskJob:
    """单场景重画：清掉失败标记后按「当前章」优先级入队。"""
    scene = await session.get(Scene, scene_id)
    if scene is None:
        raise AppError(ErrorCode.NOT_FOUND, "要重画的场景不存在。", status_code=404)
    chapter = await session.get(Chapter, scene.chapter_id)
    current_idx = await _current_chapter_idx(session, scene.book_id)
    scene.image_status = "queued"
    scene.error = ""
    await session.commit()
    return await queue.enqueue(
        session,
        KIND_IMAGE,
        book_id=scene.book_id,
        ref_id=scene.id,
        priority=_priority_for(chapter.idx if chapter else 0, current_idx),
        payload_json=json.dumps(
            {"aspect_ratio": aspect_ratio, "upscale": bool(upscale), "tier": tier},
            ensure_ascii=False,
        ),
        force=True,
    )


# --------------------------------------------------------------------------- #
# 导出
# --------------------------------------------------------------------------- #
async def export_zip(session: AsyncSession, book_id: int) -> tuple[bytes, str]:
    """把一本书已生成的插图打包成 zip（含 manifest.json）。返回 (内容, 文件名)。"""
    book = await session.get(Book, book_id)
    if book is None:
        raise AppError(ErrorCode.NOT_FOUND, "这本书不存在。", status_code=404)

    rows = await session.execute(
        select(Scene, ImageAsset, Chapter)
        .join(ImageAsset, ImageAsset.scene_id == Scene.id)
        .join(Chapter, Chapter.id == Scene.chapter_id)
        .where(Scene.book_id == book_id, ImageAsset.is_current.is_(True))
        .order_by(Chapter.idx, Scene.idx)
    )
    buffer = io.BytesIO()
    manifest: list[dict[str, object]] = []
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for scene, asset, chapter in rows:
            path = paths.data_dir() / asset.path
            if not path.exists():
                continue
            name = f"ch{chapter.idx:04d}_s{scene.idx:02d}{path.suffix or '.png'}"
            zf.write(path, arcname=name)
            manifest.append(
                {
                    "file": name,
                    "chapter_idx": chapter.idx,
                    "chapter_title": chapter.title,
                    "scene_idx": scene.idx,
                    "beat": scene.beat,
                    "prompt": scene.prompt,
                    "model": asset.model,
                    "seed": asset.seed,
                }
            )
        zf.writestr(
            "manifest.json",
            json.dumps(
                {"book": book.title, "count": len(manifest), "images": manifest},
                ensure_ascii=False,
                indent=2,
            ),
        )

    if not manifest:
        raise AppError(
            ErrorCode.NOT_FOUND, "这本书还没有生成过插图，没有可导出的内容。", status_code=404
        )
    safe = (
        "".join(ch for ch in book.title if ch.isalnum() or ch in "-_ ").strip() or f"book-{book_id}"
    )
    return buffer.getvalue(), f"{safe}-插图.zip"


# --------------------------------------------------------------------------- #
# 任务队列
# --------------------------------------------------------------------------- #
async def handle_image(session: AsyncSession, job: TaskJob) -> None:
    """`kind="image"` 的处理器：ref_id 是场景 id，payload 里带画幅与超分开关。"""
    scene_id = job.ref_id or 0
    if not scene_id:
        raise AppError(ErrorCode.BAD_REQUEST, "生图任务缺少场景 id。", retryable=False)
    try:
        payload = json.loads(job.payload_json or "{}")
    except ValueError:
        payload = {}
    options = payload if isinstance(payload, dict) else {}
    await report(
        session,
        job,
        progress=5,
        stage="image",
        detail=f"场景 #{scene_id}：请求生图服务",
    )
    await generate_for_scene(
        session,
        scene_id,
        aspect_ratio=str(options.get("aspect_ratio") or "16:9"),
        upscale=bool(options.get("upscale")),
        tier=str(options.get("tier") or "auto"),
    )
    await report(session, job, progress=90, stage="save", detail="图片已落盘")


def install() -> None:
    """在 lifespan 里、队列启动前调用（和 indexer/maintenance 一致）。"""
    from app.workers.queue import register

    register(KIND_IMAGE, handle_image)
