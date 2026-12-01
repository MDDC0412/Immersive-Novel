"""角色卡与每幕出场角色。

- **角色库**：只有 `entities.in_library=1` 的角色才出现在角色页、自动出场与提示词里。
  用户从「导入角色」的候选列表里挑人入库；删除 = 移出库，不删实体（可再导入）。
- **出场角色**：默认在正文里搜库内角色的名字/别名（按首次出现排序，最多 3 个）；
  `scene.cast_locked=1` 时以 `scene_cast` 表为准。
- **角色卡**：`entities.appearance`（英文外貌）/ `image_seed` / `reference_path`（参考图）；
  没填 seed 就按「书名 + 角色名」稳定派生。
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import paths
from app.core.errors import AppError, ErrorCode
from app.db.models import Entity, EntityAlias, Scene, SceneCast, Segment

# 一幕里最多带几个角色进提示词：多了会互相稀释，还容易画崩
MAX_CAST = 3

# 旧数据没有 kind：用名字/描述里的词猜类型，只用来过滤明显不是人的实体
_PLACE_TOKENS = (
    "卫星",
    "望远镜",
    "天文馆",
    "博物馆",
    "图书馆",
    "基地",
    "工程",
    "计划",
    "组织",
    "委员会",
    "公司",
    "大学",
    "研究院",
    "研究所",
    "中心",
    "系统",
    "城市",
    "文明",
    "世界",
    "宇宙",
    "游戏",
    "丛书",
    "眼镜",
    "舰队",
    "空间站",
    "飞船",
    "兵团",
    "号",
    "大楼",
    "广场",
    "车站",
    "机场",
    "医院",
    "学校",
    "监狱",
    "法庭",
)
_NOT_PERSON_NAME = ("《", "》", "派")


def guess_kind(name: str, description: str = "") -> str:
    """存量数据补类型。

    只看**名字**，不看描述：人物简介里经常出现「红岸工程」「面壁计划」，
    用描述过滤会把叶文洁这种主角误杀。名单最终由用户勾选，宁多勿漏。
    """
    if any(token in name for token in _NOT_PERSON_NAME):
        return "work"
    if any(token in name for token in _PLACE_TOKENS):
        return "place"
    if name.endswith(("人", "者", "员")):
        return "other"
    return "person"


def is_person(entity: Entity) -> bool:
    kind = entity.kind or guess_kind(entity.canonical_name, entity.description or "")
    return kind == "person"


def looks_like_person(entity: Entity) -> bool:  # 兼容旧调用
    return is_person(entity)


@dataclass(slots=True)
class CastMember:
    id: int
    name: str
    appearance: str
    seed: int


def derive_seed(book_id: int, key: str) -> int:
    """稳定 seed：同书同 key 永远一样，换个名字就换一张脸。"""
    digest = hashlib.sha256(f"{book_id}:{key}".encode()).digest()
    return int.from_bytes(digest[:4], "big") % (2**31 - 1)


def member_of(entity: Entity, book_id: int) -> CastMember:
    seed = entity.image_seed
    if seed is None:
        seed = derive_seed(book_id, f"character:{entity.canonical_name}")
    return CastMember(
        id=entity.id,
        name=entity.canonical_name,
        appearance=(entity.appearance or "").strip(),
        seed=seed,
    )


def combine_seed(book_id: int, members: list[CastMember]) -> int:
    """多角色同框时，用一个由「角色 + 各自 seed」派生的 seed（顺序无关）。"""
    key = "|".join(f"{m.id}:{m.seed}" for m in sorted(members, key=lambda m: m.id))
    return derive_seed(book_id, f"cast:{key}")


async def _entities_and_aliases(
    session: AsyncSession, book_id: int
) -> tuple[list[Entity], dict[int, list[str]]]:
    """自动出场只认角色库里的角色（导入之前，场景卡不会凭空冒出人）。"""
    entities = list(
        await session.scalars(
            select(Entity)
            .where(Entity.book_id == book_id, Entity.in_library.is_(True))
            .order_by(Entity.id)
        )
    )
    aliases: dict[int, list[str]] = {}
    for row in await session.execute(
        select(EntityAlias.entity_id, EntityAlias.alias).where(EntityAlias.book_id == book_id)
    ):
        aliases.setdefault(row.entity_id, []).append(row.alias)
    return entities, aliases


async def library_entities(session: AsyncSession, book_id: int) -> list[Entity]:
    return list(
        await session.scalars(
            select(Entity)
            .where(Entity.book_id == book_id, Entity.in_library.is_(True))
            .order_by(Entity.canonical_name)
        )
    )


async def candidate_entities(session: AsyncSession, book_id: int) -> list[Entity]:
    """还没入库、且看起来像人的实体：导入列表只列这些。"""
    rows = await session.scalars(
        select(Entity)
        .where(Entity.book_id == book_id, Entity.in_library.is_(False))
        .order_by(Entity.id)
    )
    return [entity for entity in rows if is_person(entity)]


async def import_entities(
    session: AsyncSession, book_id: int, entity_ids: list[int]
) -> list[Entity]:
    """把选中的实体导入角色库（重复导入无副作用）。"""
    if not entity_ids:
        return []
    rows = await session.scalars(
        select(Entity).where(Entity.book_id == book_id, Entity.id.in_(entity_ids))
    )
    for entity in rows:
        entity.in_library = True
    await session.commit()
    return await library_entities(session, book_id)


async def remove_from_library(session: AsyncSession, entity: Entity) -> None:
    """移出角色库：不删实体（以后还能重新导入），并清掉它在各幕的手动名单。"""
    if entity.locked:
        raise AppError(ErrorCode.BAD_REQUEST, "这个角色已锁定，先长按解锁再删除。", status_code=409)
    entity.in_library = False
    await session.execute(delete(SceneCast).where(SceneCast.entity_id == entity.id))
    await session.commit()


# --------------------------------------------------------------------------- #
# 参考图（角色卡）
# --------------------------------------------------------------------------- #
_REF_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
}


def _reference_target(book_id: int, entity_id: int, ext: str) -> Path:
    folder = paths.images_dir() / str(book_id) / "ref"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"char{entity_id:04d}_{uuid.uuid4().hex[:6]}{ext}"


async def save_reference(
    session: AsyncSession, entity: Entity, data: bytes, content_type: str
) -> str:
    """保存角色参考图（只存 data/images 下，路径经 core/paths）。"""
    ext = _REF_EXT.get((content_type or "").split(";")[0].strip().lower())
    if ext is None:
        raise AppError(ErrorCode.BAD_REQUEST, "参考图只支持 PNG / JPEG / WebP。", status_code=400)
    if not data:
        raise AppError(ErrorCode.BAD_REQUEST, "参考图是空文件。", status_code=400)
    if len(data) > 8 * 1024 * 1024:
        raise AppError(ErrorCode.BAD_REQUEST, "参考图最大 8 MB。", status_code=400)

    old = paths.data_dir() / entity.reference_path if entity.reference_path else None
    target = _reference_target(entity.book_id, entity.id, ext)
    tmp = target.with_suffix(target.suffix + ".part")
    tmp.write_bytes(data)
    tmp.replace(target)
    entity.reference_path = paths.rel_to_data(target)
    await session.commit()
    if old is not None and old.exists():
        old.unlink(missing_ok=True)
    return entity.reference_path


async def clear_reference(session: AsyncSession, entity: Entity) -> None:
    old = paths.data_dir() / entity.reference_path if entity.reference_path else None
    entity.reference_path = ""
    await session.commit()
    if old is not None and old.exists():
        old.unlink(missing_ok=True)


def reference_bytes(entity: Entity) -> bytes | None:
    if not entity.reference_path:
        return None
    path = paths.data_dir() / entity.reference_path
    try:
        return path.read_bytes()
    except OSError:
        return None


def detect_in_text(
    text: str, entities: list[Entity], aliases: dict[int, list[str]]
) -> list[Entity]:
    """正文里出现过的角色，按第一次出现位置排序。"""
    scored: list[tuple[int, Entity]] = []
    for entity in entities:
        if not is_person(entity):
            continue
        names = [entity.canonical_name, *aliases.get(entity.id, [])]
        positions = [text.find(name) for name in names if name]
        hits = [pos for pos in positions if pos >= 0]
        if hits:
            scored.append((min(hits), entity))
    scored.sort(key=lambda item: item[0])
    return [entity for _, entity in scored[:MAX_CAST]]


async def _segments_text(session: AsyncSession, scene: Scene) -> str:
    rows = await session.execute(
        select(Segment.idx, Segment.text)
        .where(
            Segment.chapter_id == scene.chapter_id,
            Segment.idx >= scene.seg_start,
            Segment.idx <= scene.seg_end,
        )
        .order_by(Segment.idx)
    )
    return "".join(text for _, text in rows)


async def resolve_casts(
    session: AsyncSession, book_id: int, scenes: list[Scene]
) -> dict[int, list[CastMember]]:
    """给一批场景解析出场角色（手动优先，否则自动识别）。"""
    entities, aliases = await _entities_and_aliases(session, book_id)
    by_id = {entity.id: entity for entity in entities}
    result: dict[int, list[CastMember]] = {}

    locked_ids = [scene.id for scene in scenes if scene.cast_locked]
    manual: dict[int, list[int]] = {}
    if locked_ids:
        for scene_id, entity_id in await session.execute(
            select(SceneCast.scene_id, SceneCast.entity_id).where(
                SceneCast.scene_id.in_(locked_ids)
            )
        ):
            manual.setdefault(scene_id, []).append(entity_id)

    for scene in scenes:
        if scene.cast_locked:
            members = [
                member_of(by_id[entity_id], book_id)
                for entity_id in manual.get(scene.id, [])
                if entity_id in by_id
            ]
        else:
            text = await _segments_text(session, scene)
            members = [
                member_of(entity, book_id) for entity in detect_in_text(text, entities, aliases)
            ]
        result[scene.id] = members
    return result


async def resolve_cast(session: AsyncSession, scene: Scene) -> list[CastMember]:
    return (await resolve_casts(session, scene.book_id, [scene]))[scene.id]


async def set_cast(
    session: AsyncSession, scene: Scene, *, locked: bool, entity_ids: list[int] | None = None
) -> list[CastMember]:
    """保存某幕的手动名单；`locked=False` 表示回到自动识别。"""
    await session.execute(delete(SceneCast).where(SceneCast.scene_id == scene.id))
    scene.cast_locked = locked
    if locked:
        for entity_id in sorted(set(entity_ids or [])):
            session.add(SceneCast(scene_id=scene.id, entity_id=entity_id))
    await session.commit()
    return await resolve_cast(session, scene)
