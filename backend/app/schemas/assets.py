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
    voice_name: str = ""
    # 当前音色合成的音频才是 True；False = 换过音色，下次播放会重合成
    current_voice: bool = False
    status: str = ""


class AudioAssetListOut(BaseModel):
    items: list[AudioAssetOut] = Field(default_factory=list)
    total: int = 0


class ImageAssetListOut(BaseModel):
    items: list[ImageAssetOut] = Field(default_factory=list)
    total: int = 0


class AudioChapterGroupOut(BaseModel):
    """产出物里「一本书的一章」的音频汇总：先看分组，再展开到句子。"""

    book_id: int
    book_title: str = ""
    chapter_id: int
    chapter_idx: int = 0
    chapter_title: str = ""
    sentences: int = 0
    audio: int = 0
    ready: int = 0
    bytes: int = 0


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


class DeleteAudioIn(BaseModel):
    """删音频：按句子 id，或整章一次删（产出物按章管理时用后者）。"""

    ids: list[int] = Field(default_factory=list)
    chapter_id: int | None = None


class DeletePathsIn(BaseModel):
    paths: list[str] = Field(default_factory=list)


class DeleteAssetsOut(BaseModel):
    deleted: int = 0
    freed_bytes: int = 0
