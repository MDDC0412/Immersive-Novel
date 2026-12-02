"""产出物管理的请求 / 响应模型。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class BucketOut(BaseModel):
    files: int = 0
    bytes: int = 0


class BookAssetsOut(BaseModel):
    book_id: int
    title: str = ""
    images: int = 0
    image_bytes: int = 0
    audio: int = 0
    audio_bytes: int = 0


class DiskOut(BaseModel):
    total: int = 0
    used: int = 0
    free: int = 0


class AssetsOverviewOut(BaseModel):
    images: BucketOut = Field(default_factory=BucketOut)
    audio: BucketOut = Field(default_factory=BucketOut)
    books: list[BookAssetsOut] = Field(default_factory=list)
    disk: DiskOut = Field(default_factory=DiskOut)


class ImageAssetOut(BaseModel):
    id: int
    book_id: int
    book_title: str = ""
    scene_id: int
    path: str = ""
    url: str | None = None
    width: int = 0
    height: int = 0
    model: str = ""
    is_current: bool = False
    bytes: int = 0
    created_at: str = ""


class AudioAssetOut(BaseModel):
    id: int
    book_id: int
    book_title: str = ""
    chapter_id: int
    chapter_idx: int = 0
    chapter_title: str = ""
    idx: int = 0
    text: str = ""
    duration_ms: int = 0
    bytes: int = 0
    format: str = "mp3"
    voice_profile_id: int | None = None
    status: str = ""


class OrphanOut(BaseModel):
    kind: str
    path: str
    bytes: int = 0
    reason: str = ""


class OrphanScanOut(BaseModel):
    orphans: list[OrphanOut] = Field(default_factory=list)
    missing: list[OrphanOut] = Field(default_factory=list)


class DeleteIdsIn(BaseModel):
    ids: list[int] = Field(default_factory=list)


class DeletePathsIn(BaseModel):
    paths: list[str] = Field(default_factory=list)


class DeleteAssetsOut(BaseModel):
    deleted: int = 0
    freed_bytes: int = 0
