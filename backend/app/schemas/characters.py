"""角色卡与出场角色的请求 / 响应模型。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class CastMemberOut(BaseModel):
    id: int
    name: str


class CharacterOut(BaseModel):
    """一条角色卡。`appearance` 用英文写，选「角色卡」档位时拼进提示词。"""

    id: int
    name: str
    aliases: list[str] = Field(default_factory=list)
    description: str = ""
    appearance: str = ""
    # 后端派生后的实际 seed（用户没填也会有一个稳定值）
    seed: int
    seed_locked: bool = False


class CharacterListOut(BaseModel):
    book_id: int
    items: list[CharacterOut] = Field(default_factory=list)


class CharacterUpdate(BaseModel):
    appearance: str | None = None
    # 传 null = 回到按名字派生；传数字 = 固定这个 seed；不传 = 不改
    seed: int | None = Field(default=None, ge=0)


class CastUpdate(BaseModel):
    """`locked=true` 时以 `entity_ids` 为准；`locked=false` 回到自动识别。"""

    locked: bool = True
    entity_ids: list[int] = Field(default_factory=list)


class CastOut(BaseModel):
    scene_id: int
    locked: bool = False
    cast: list[CastMemberOut] = Field(default_factory=list)
