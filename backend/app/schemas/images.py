"""插图接口的请求 / 响应模型。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

# 场景图状态：需求 §3.9 的 5 态
ImageStatus = Literal["pending", "queued", "generating", "ready", "failed"]

# 预生成范围：默认只跑「当前章 + 下一章」（额度控制，需求 §3.9）
PrefetchScope = Literal["current_next", "range", "all"]

# 画幅：MOSS 基础图长边 960；带 -up 的模型按目标尺寸生成再超分到 4K
AspectRatio = Literal["16:9", "3:2", "1:1", "2:3"]

# 一致性档位：auto = 按能力取最高；其余为用户显式选择（做不到会自动退回）
ImageTier = Literal["auto", "ambient", "character", "reference"]


class CastMemberOut(BaseModel):
    id: int
    name: str


class SceneOut(BaseModel):
    id: int
    chapter_id: int
    idx: int
    seg_start: int = 0
    seg_end: int = 0
    beat: str = ""
    prompt: str = ""
    style: str = ""
    seed: int | None = None
    image_status: ImageStatus = "pending"
    # 生成好才有；前端直接 <img src>，没有就显示占位卡
    image_url: str | None = None
    error: str = ""
    attempts: int = 0
    # 这一幕的出场角色（手动覆盖优先，否则按正文自动识别）
    cast: list[CastMemberOut] = Field(default_factory=list)
    cast_locked: bool = False


class ImageProviderOut(BaseModel):
    """当前图像能力：UI 顶部那句「可用 / 降级 / 未配置」+ 一致性档位。"""

    state: Literal["ready", "degraded", "missing"] = "missing"
    label: str = ""
    detail: str = ""
    tier: Literal["ambient", "character", "reference"] = "ambient"
    capabilities: dict[str, bool] = Field(default_factory=dict)


class SceneListOut(BaseModel):
    book_id: int
    chapter_idx: int
    chapter_title: str = ""
    provider: ImageProviderOut = Field(default_factory=ImageProviderOut)
    scenes: list[SceneOut] = Field(default_factory=list)
    # 「为什么没有图」的真相：有没有做过摘要、场景是模型切的还是规则切的
    has_summary: bool = False
    scene_source: Literal["llm", "rule", "none"] = "none"
    char_count: int = 0


class SceneUpdate(BaseModel):
    """场景卡上的「改文案 / 改提示词」：只动可编辑字段，不动已生成的图。"""

    beat: str | None = None
    prompt: str | None = None
    style: str | None = None
    seed: int | None = Field(default=None, ge=0)


class PrefetchRequest(BaseModel):
    """预生成请求。

    - `scope=current_next`：当前阅读章 + 下一章（默认，最省额度）
    - `scope=range`：显式给 `chapter_from` / `chapter_to`
    - `scope=all`：全书顺序（批量行为，用户必须显式点）

    张数：`per_chapter_max` 是每章上限（0 = 全关，1–4），
    `per_chapter_min` 是「可用场景少于它就不画」的门槛——短章、过渡章因此可以是 0 张。
    """

    scope: PrefetchScope = "current_next"
    chapter_from: int = Field(default=0, ge=0)
    chapter_to: int | None = Field(default=None, ge=0)
    per_chapter_min: int = Field(default=0, ge=0, le=4)
    per_chapter_max: int = Field(default=1, ge=0, le=4)
    # 画幅与超分：写进任务 payload，worker 执行时读取
    aspect_ratio: AspectRatio = "16:9"
    upscale: bool = True
    # 用户选的生成档位；auto = 按能力取最高
    tier: ImageTier = "auto"
    # 已 ready 的场景要不要重画（默认不重画，省钱）
    force: bool = False


class RegenerateRequest(BaseModel):
    """单场景重画时的画幅 / 超分 / 档位（不传就用默认）。"""

    aspect_ratio: AspectRatio = "16:9"
    upscale: bool = True
    tier: ImageTier = "auto"


class PrefetchResult(BaseModel):
    enqueued: int = 0
    skipped_chapters: int = 0
    chapters: list[int] = Field(default_factory=list)
    by_priority: dict[str, int] = Field(default_factory=dict)
    detail: str = ""


class ImageStatusOut(BaseModel):
    book_id: int
    total: int = 0
    pending: int = 0
    queued: int = 0
    generating: int = 0
    ready: int = 0
    failed: int = 0
    provider: ImageProviderOut = Field(default_factory=ImageProviderOut)
