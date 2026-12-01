"""角色卡与每幕出场角色。

出场角色的来源：
- **自动**：在场景对应的正文里搜实体名/别名，按第一次出现的位置排序，最多取 3 个；
- **手动覆盖**：`scene.cast_locked=1` 时以 `scene_cast` 表为准（用户勾了谁就是谁）。

角色卡本身存在 `entities.appearance` / `entities.image_seed` 上；
没有填 seed 就按「书名 + 角色名」稳定派生，保证同一角色每次拿到同一个 seed。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Entity, EntityAlias, Scene, SceneCast, Segment

# 一幕里最多带几个角色进提示词：多了会互相稀释，还容易画崩
MAX_CAST = 3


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
    entities = list(
        await session.scalars(select(Entity).where(Entity.book_id == book_id).order_by(Entity.id))
    )
    aliases: dict[int, list[str]] = {}
    for row in await session.execute(
        select(EntityAlias.entity_id, EntityAlias.alias).where(EntityAlias.book_id == book_id)
    ):
        aliases.setdefault(row.entity_id, []).append(row.alias)
    return entities, aliases


# 实体表里混着地点、计划、书名（摘要阶段抽的是「实体」不是「人物」）。
# 自动名单只收看起来像人的：宁可漏，也不要让《三体》和红岸工程占掉名额。
_NOT_PERSON_NAME = (
    "《",
    "》",
    "工程",
    "计划",
    "基地",
    "文明",
    "组织",
    "委员会",
    "城市",
    "军团",
    "公司",
    "大学",
    "研究院",
    "中心",
    "系统",
    "世界",
    "宇宙",
    "游戏",
    "丛书",
    "派",
)
_NOT_PERSON_DESC = (
    "游戏",
    "计划",
    "组织",
    "基地",
    "城市",
    "工程",
    "丛书",
    "著作",
    "小说",
    "书籍",
    "作品",
    "法则",
    "谜",
    "标题",
    "代号",
    "称号",
    "身份",
    "理论",
    "概念",
)


def looks_like_person(entity: Entity) -> bool:
    name = entity.canonical_name
    if any(token in name for token in _NOT_PERSON_NAME):
        return False
    # 「破壁人」「执剑人」这类是身份不是人；真实姓名很少以「人/者/员」结尾
    if name.endswith(("人", "者", "员")):
        return False
    description = entity.description or ""
    return not any(token in description for token in _NOT_PERSON_DESC)


def detect_in_text(
    text: str, entities: list[Entity], aliases: dict[int, list[str]]
) -> list[Entity]:
    """正文里出现过的角色，按第一次出现位置排序。"""
    scored: list[tuple[int, Entity]] = []
    for entity in entities:
        if not looks_like_person(entity):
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
