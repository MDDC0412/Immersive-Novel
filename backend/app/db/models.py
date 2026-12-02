"""数据模型。

约定：
- 时间一律 UTC 入库（AGENTS.md §2.6）。
- 文本路径存相对 `data/` 的路径，不存绝对路径，方便整体迁移。
- 外键一律 `ondelete="CASCADE"`，删书时数据库层面先干净，文件清理在 service 层做。
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class Provider(Base):
    """模型供应商。kind: llm / embed / rerank / tts / image。

    `api_key_enc` 是 Fernet 密文，任何接口都只能回打码值（core/crypto.mask）。
    同一 kind 只允许一个 `is_default=1`，由库里的部分唯一索引兜底。
    """

    __tablename__ = "providers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(64), default="")
    protocol: Mapped[str] = mapped_column(String(32), default="openai")
    base_url: Mapped[str] = mapped_column(String(300), default="")
    api_key_enc: Mapped[str] = mapped_column(Text, default="")
    model: Mapped[str] = mapped_column(String(128), default="")
    extra_json: Mapped[str] = mapped_column(Text, default="{}")
    pricing_json: Mapped[str] = mapped_column(Text, default="{}")
    capabilities_json: Mapped[str] = mapped_column(Text, default="{}")
    # 预算里的「免费/付费」判定：free|paid|unknown。unknown 按付费处理（宁可少花）
    cost_class: Mapped[str] = mapped_column(String(8), default="unknown")
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    last_check_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Book(Base):
    __tablename__ = "books"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    author: Mapped[str] = mapped_column(String(120), default="")
    source_format: Mapped[str] = mapped_column(String(16), nullable=False)
    file_path: Mapped[str] = mapped_column(String(300), nullable=False)
    file_sha256: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    total_chars: Mapped[int] = mapped_column(Integer, default=0)
    chapter_count: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16), default="ready")
    warnings_json: Mapped[str] = mapped_column(Text, default="[]")
    # ---- 书目层：全局模式「不记得是哪本书」时靠它路由 ----
    book_summary: Mapped[str] = mapped_column(Text, default="")
    book_summary_vec: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    book_summary_dim: Mapped[int] = mapped_column(Integer, default=0)
    tags_json: Mapped[str] = mapped_column(Text, default="[]")
    chunk_strategy: Mapped[str] = mapped_column(String(16), default="recursive")
    # 封面：相对 data/ 的路径（data/images/<book_id>/cover-*.png）；空 = 用文字占位
    cover_path: Mapped[str] = mapped_column(String(300), default="")
    # 朗读策略：本章未预生成时怎么办。空 = 跟随全局设置
    # （ask / browser / edge / cloud，见 db/migrations/0016_tts_policy.sql）
    tts_policy: Mapped[str | None] = mapped_column(String(16), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    chapters: Mapped[list[Chapter]] = relationship(
        back_populates="book", cascade="all, delete-orphan", order_by="Chapter.idx"
    )


class Chapter(Base):
    __tablename__ = "chapters"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    book_id: Mapped[int] = mapped_column(
        ForeignKey("books.id", ondelete="CASCADE"), nullable=False, index=True
    )
    idx: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(200), default="")
    char_start: Mapped[int] = mapped_column(Integer, default=0)
    char_end: Mapped[int] = mapped_column(Integer, default=0)
    char_count: Mapped[int] = mapped_column(Integer, default=0)
    split_source: Mapped[str] = mapped_column(String(16), default="regex")

    book: Mapped[Book] = relationship(back_populates="chapters")
    segments: Mapped[list[Segment]] = relationship(
        back_populates="chapter", cascade="all, delete-orphan", order_by="Segment.idx"
    )


class Segment(Base):
    __tablename__ = "segments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    book_id: Mapped[int] = mapped_column(
        ForeignKey("books.id", ondelete="CASCADE"), nullable=False, index=True
    )
    chapter_id: Mapped[int] = mapped_column(
        ForeignKey("chapters.id", ondelete="CASCADE"), nullable=False, index=True
    )
    idx: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    char_offset: Mapped[int] = mapped_column(Integer, default=0)
    kind: Mapped[str] = mapped_column(String(16), default="para")

    chapter: Mapped[Chapter] = relationship(back_populates="segments")


class Utterance(Base):
    """一句话 = 一个朗读单元。`idx` 是播放进度的唯一真相源。"""

    __tablename__ = "utterances"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    book_id: Mapped[int] = mapped_column(
        ForeignKey("books.id", ondelete="CASCADE"), nullable=False, index=True
    )
    chapter_id: Mapped[int] = mapped_column(
        ForeignKey("chapters.id", ondelete="CASCADE"), nullable=False, index=True
    )
    seg_idx: Mapped[int] = mapped_column(Integer, nullable=False)
    idx: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), default="narration")
    char_start: Mapped[int] = mapped_column(Integer, default=0)
    char_end: Mapped[int] = mapped_column(Integer, default=0)
    voice: Mapped[str] = mapped_column(String(64), default="")
    # 这句由谁说、用哪个音色档案；空 = 按角色卡/默认档解析
    speaker_id: Mapped[int | None] = mapped_column(
        ForeignKey("entities.id", ondelete="SET NULL"), nullable=True
    )
    voice_profile_id: Mapped[int | None] = mapped_column(
        ForeignKey("voice_profiles.id", ondelete="SET NULL"), nullable=True
    )
    # 只有用户逐句手动指定音色才为真；合成时自动解析出的音色不锁死，
    # 否则换默认旁白后老句子还坚持用旧音色（2026-12-02 用户反馈）
    voice_manual: Mapped[bool] = mapped_column(Boolean, default=False)
    audio_path: Mapped[str | None] = mapped_column(String(300), nullable=True)
    audio_format: Mapped[str] = mapped_column(String(8), default="mp3")
    audio_bytes: Mapped[int] = mapped_column(Integer, default=0)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="pending")


# --------------------------------------------------------------------------- #
# 索引层
# --------------------------------------------------------------------------- #
class Chunk(Base):
    """检索与引用的基本单元。

    `seg_start` / `seg_end` 是**章内段落序号**区间：前端点引用角标时靠它跳到
    对应段落并高亮。所以分块绝不能跨章，否则区间会错位。
    """

    __tablename__ = "chunks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    book_id: Mapped[int] = mapped_column(
        ForeignKey("books.id", ondelete="CASCADE"), nullable=False, index=True
    )
    chapter_id: Mapped[int] = mapped_column(
        ForeignKey("chapters.id", ondelete="CASCADE"), nullable=False
    )
    idx: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    seg_start: Mapped[int] = mapped_column(Integer, default=0)
    seg_end: Mapped[int] = mapped_column(Integer, default=0)
    char_count: Mapped[int] = mapped_column(Integer, default=0)
    is_confirmed: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ChunkVector(Base):
    """块向量。float32 原始字节 + 预存模长，检索时 np.dot 批量算余弦。"""

    __tablename__ = "chunk_vectors"

    chunk_id: Mapped[int] = mapped_column(
        ForeignKey("chunks.id", ondelete="CASCADE"), primary_key=True
    )
    dim: Mapped[int] = mapped_column(Integer, nullable=False)
    vec: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    norm: Mapped[float] = mapped_column(Float, default=0.0)
    model: Mapped[str] = mapped_column(String(128), default="")
    quant: Mapped[str] = mapped_column(String(8), default="f32")


class Bm25Term(Base):
    """倒排表的一格：某个 token 在某块里出现几次。词级与 bigram 共用，靠 kind 区分。"""

    __tablename__ = "bm25_terms"

    token: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(8), primary_key=True)
    chunk_id: Mapped[int] = mapped_column(
        ForeignKey("chunks.id", ondelete="CASCADE"), primary_key=True
    )
    tf: Mapped[int] = mapped_column(Integer, default=1)


class Bm25Stat(Base):
    """块长度（BM25 的归一化分母）。"""

    __tablename__ = "bm25_stats"

    book_id: Mapped[int] = mapped_column(
        ForeignKey("books.id", ondelete="CASCADE"), primary_key=True
    )
    kind: Mapped[str] = mapped_column(String(8), primary_key=True)
    chunk_id: Mapped[int] = mapped_column(
        ForeignKey("chunks.id", ondelete="CASCADE"), primary_key=True
    )
    length: Mapped[int] = mapped_column(Integer, default=0)


class Bm25Dict(Base):
    """文档频率表。"""

    __tablename__ = "bm25_dict"

    token: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(8), primary_key=True)
    df: Mapped[int] = mapped_column(Integer, default=0)


class ChapterSummary(Base):
    """章节摘要层。summary / entities / scenes 由**同一次** LLM 调用产出。"""

    __tablename__ = "chapter_summaries"

    chapter_id: Mapped[int] = mapped_column(
        ForeignKey("chapters.id", ondelete="CASCADE"), primary_key=True
    )
    book_id: Mapped[int] = mapped_column(
        ForeignKey("books.id", ondelete="CASCADE"), nullable=False, index=True
    )
    summary: Mapped[str] = mapped_column(Text, default="")
    entities_json: Mapped[str] = mapped_column(Text, default="{}")
    scenes_json: Mapped[str] = mapped_column(Text, default="[]")
    model: Mapped[str] = mapped_column(String(128), default="")
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    # 生成时用的提示词版本：改坏了能追溯是哪版生成的
    prompt_key: Mapped[str] = mapped_column(String(64), default="")
    prompt_version: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# --------------------------------------------------------------------------- #
# 场景与插图
# --------------------------------------------------------------------------- #
class Scene(Base):
    """一个场景 = 章内段落区间 [seg_start, seg_end] 对应的一幕。

    数据来源是 `chapter_summaries.scenes_json`（LLM 同一次调用产出），
    迁移 0006 已把它们回填成行。`image_status`: pending|queued|generating|ready|failed。
    `image_path` 是相对 `data/images/` 的路径，指向 `image_assets` 里当前生效的那张。
    """

    __tablename__ = "scenes"
    __table_args__ = (UniqueConstraint("chapter_id", "idx", name="ux_scenes_chapter_idx"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    book_id: Mapped[int] = mapped_column(
        ForeignKey("books.id", ondelete="CASCADE"), nullable=False, index=True
    )
    chapter_id: Mapped[int] = mapped_column(
        ForeignKey("chapters.id", ondelete="CASCADE"), nullable=False
    )
    idx: Mapped[int] = mapped_column(Integer, nullable=False)
    seg_start: Mapped[int] = mapped_column(Integer, default=0)
    seg_end: Mapped[int] = mapped_column(Integer, default=0)
    beat: Mapped[str] = mapped_column(Text, default="")
    prompt: Mapped[str] = mapped_column(Text, default="")
    entity_ids_json: Mapped[str] = mapped_column(Text, default="[]")
    style: Mapped[str] = mapped_column(String(32), default="")
    seed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    image_path: Mapped[str] = mapped_column(String(300), default="")
    image_status: Mapped[str] = mapped_column(String(12), default="pending")
    error: Mapped[str] = mapped_column(Text, default="")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    # 出场角色是否以 scene_cast 为准（否则按正文自动识别）
    cast_locked: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ImageAsset(Base):
    """一张生成的图。同一个场景可有多个候选；`is_current=1` 的是阅读器正在用的那张。"""

    __tablename__ = "image_assets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scene_id: Mapped[int] = mapped_column(
        ForeignKey("scenes.id", ondelete="CASCADE"), nullable=False, index=True
    )
    book_id: Mapped[int] = mapped_column(
        ForeignKey("books.id", ondelete="CASCADE"), nullable=False, index=True
    )
    path: Mapped[str] = mapped_column(String(300), nullable=False)
    prompt_used: Mapped[str] = mapped_column(Text, default="")
    provider_id: Mapped[int | None] = mapped_column(
        ForeignKey("providers.id", ondelete="SET NULL"), nullable=True
    )
    model: Mapped[str] = mapped_column(String(128), default="")
    width: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int] = mapped_column(Integer, default=0)
    seed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_current: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SceneCast(Base):
    """某一幕手动指定的出场角色（只有 `Scene.cast_locked=1` 时生效）。"""

    __tablename__ = "scene_cast"

    scene_id: Mapped[int] = mapped_column(
        ForeignKey("scenes.id", ondelete="CASCADE"), primary_key=True
    )
    entity_id: Mapped[int] = mapped_column(
        ForeignKey("entities.id", ondelete="CASCADE"), primary_key=True, index=True
    )


class Entity(Base):
    """人物 / 组织。source: llm（模型抽取）| rule（规则兜底）。

    `appearance` / `image_seed` 是角色卡：英文外貌描述 + 固定 seed，
    选「角色卡」档位时拼进生图提示词（seed 空 = 按名字稳定派生）。
    """

    __tablename__ = "entities"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    book_id: Mapped[int] = mapped_column(
        ForeignKey("books.id", ondelete="CASCADE"), nullable=False, index=True
    )
    canonical_name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="")
    appearance: Mapped[str] = mapped_column(Text, default="")
    image_seed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 人物/地点/组织/作品/其他；新索引由模型标注，存量用启发式补
    kind: Mapped[str] = mapped_column(String(12), default="")
    # 角色库：只有导入的角色才参与「角色卡」与自动出场；locked 时禁止改/删
    in_library: Mapped[bool] = mapped_column(Boolean, default=False)
    locked: Mapped[bool] = mapped_column(Boolean, default=False)
    reference_path: Mapped[str] = mapped_column(String(300), default="")
    first_chapter_id: Mapped[int | None] = mapped_column(
        ForeignKey("chapters.id", ondelete="SET NULL"), nullable=True
    )
    source: Mapped[str] = mapped_column(String(8), default="llm")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class EntityAlias(Base):
    """别名。查询期「韩兄 → 韩立」的展开就查这张表，索引期不动分词。"""

    __tablename__ = "entity_aliases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    entity_id: Mapped[int] = mapped_column(
        ForeignKey("entities.id", ondelete="CASCADE"), nullable=False
    )
    book_id: Mapped[int] = mapped_column(
        ForeignKey("books.id", ondelete="CASCADE"), nullable=False, index=True
    )
    alias: Mapped[str] = mapped_column(String(120), nullable=False)


class TaskJob(Base):
    """后台任务。status: queued|running|done|failed|canceled。"""

    __tablename__ = "task_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    book_id: Mapped[int | None] = mapped_column(
        ForeignKey("books.id", ondelete="CASCADE"), nullable=True, index=True
    )
    ref_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    priority: Mapped[int] = mapped_column(Integer, default=2)
    status: Mapped[str] = mapped_column(String(12), default="queued")
    # 预算超限：只暂停、不删；claim 时跳过，界面可见可恢复
    paused: Mapped[bool] = mapped_column(Boolean, default=False)
    paused_reason: Mapped[str] = mapped_column(Text, default="")
    # 任务中心：0-100 的进度 + 当前阶段说明（由处理器上报）
    progress: Mapped[int] = mapped_column(Integer, default=0)
    stage: Mapped[str] = mapped_column(String(16), default="")
    detail: Mapped[str] = mapped_column(Text, default="")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    payload_json: Mapped[str] = mapped_column(Text, default="{}")
    error: Mapped[str] = mapped_column(Text, default="")
    retryable: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ReadingProgress(Base):
    """阅读/收听进度。陪读模式的剧透边界就是它：只召回 chapter_idx <= 这里的章。"""

    __tablename__ = "reading_progress"

    book_id: Mapped[int] = mapped_column(
        ForeignKey("books.id", ondelete="CASCADE"), primary_key=True
    )
    chapter_id: Mapped[int | None] = mapped_column(
        ForeignKey("chapters.id", ondelete="SET NULL"), nullable=True
    )
    chapter_idx: Mapped[int] = mapped_column(Integer, default=0)
    seg_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    utterance_idx: Mapped[int] = mapped_column(Integer, default=0)
    mode: Mapped[str] = mapped_column(String(8), default="text")
    audio_ms: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# --------------------------------------------------------------------------- #
# 对话
# --------------------------------------------------------------------------- #
class Chat(Base):
    """一个会话。`book_id` 为空表示全局模式（跨书问答）。"""

    __tablename__ = "chats"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    book_id: Mapped[int | None] = mapped_column(
        ForeignKey("books.id", ondelete="CASCADE"), nullable=True, index=True
    )
    title: Mapped[str] = mapped_column(String(200), default="")
    mode: Mapped[str] = mapped_column(String(12), default="companion")
    mem_mode: Mapped[str] = mapped_column(String(12), default="recent")
    mem_size: Mapped[int] = mapped_column(Integer, default=6)
    # 书灵的召回强度：vector_k / bm25_k / rerank_n，按会话保存
    retrieval_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Message(Base):
    """一问或一答。`citations_json` 与 `steps_json` 让刷新后还能复现引用与执行轨迹。"""

    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    chat_id: Mapped[int] = mapped_column(
        ForeignKey("chats.id", ondelete="CASCADE"), nullable=False, index=True
    )
    role: Mapped[str] = mapped_column(String(12), nullable=False)
    content: Mapped[str] = mapped_column(Text, default="")
    citations_json: Mapped[str] = mapped_column(Text, default="[]")
    steps_json: Mapped[str] = mapped_column(Text, default="[]")
    degraded_json: Mapped[str] = mapped_column(Text, default="[]")
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    model: Mapped[str] = mapped_column(String(128), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# --------------------------------------------------------------------------- #
# 记账、预算、音色、提示词
# --------------------------------------------------------------------------- #
class UsageEvent(Base):
    """一次真实调用的账单。**单价是调用当时的快照**，之后改价不会篡改历史。

    `book_id` / `provider_id` 都是 SET NULL：删书、删供应商不能连带删账单，
    否则「上个月花了多少」这种问题永远答不出来。
    """

    __tablename__ = "usage_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    book_id: Mapped[int | None] = mapped_column(
        ForeignKey("books.id", ondelete="SET NULL"), nullable=True, index=True
    )
    kind: Mapped[str] = mapped_column(String(12), nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(24), default="", index=True)
    provider_id: Mapped[int | None] = mapped_column(
        ForeignKey("providers.id", ondelete="SET NULL"), nullable=True
    )
    model: Mapped[str] = mapped_column(String(128), default="")
    qty: Mapped[float] = mapped_column(Float, default=0.0)
    unit: Mapped[str] = mapped_column(String(16), default="")
    unit_price: Mapped[float] = mapped_column(Float, default=0.0)
    cost: Mapped[float] = mapped_column(Float, default=0.0)
    currency: Mapped[str] = mapped_column(String(8), default="CNY")
    ref_type: Mapped[str] = mapped_column(String(16), default="")
    ref_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )


class Budget(Base):
    """一条预算策略。日/周/月可同时存在；`amount=0` 等于「一分钱都不许花」。

    `on_exceed`：pause_all_paid | pause_kinds | free_only（默认，最温和也最省钱）。
    """

    __tablename__ = "budgets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(64), default="")
    scope: Mapped[str] = mapped_column(String(8), default="global")
    book_id: Mapped[int | None] = mapped_column(
        ForeignKey("books.id", ondelete="CASCADE"), nullable=True, index=True
    )
    period: Mapped[str] = mapped_column(String(8), default="month")
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    currency: Mapped[str] = mapped_column(String(8), default="CNY")
    on_exceed: Mapped[str] = mapped_column(String(16), default="free_only")
    paused_kinds_json: Mapped[str] = mapped_column(Text, default="[]")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AppSetting(Base):
    """键值设置。放的是「用户偏好」而不是「业务数据」：保留天数、默认预生成范围等。"""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class VoiceProfile(Base):
    """音色档案：不限数量，名字用户自定义。

    `provider_id` 为空 = Edge 内置音色（免费）。`entity_id` 是角色绑定的**唯一真相源**
    （角色卡界面读写它）。克隆音色必须带 `target_model`：千问要求复刻与合成用同一模型。
    """

    __tablename__ = "voice_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    book_id: Mapped[int] = mapped_column(
        ForeignKey("books.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    role: Mapped[str] = mapped_column(String(12), default="character")
    entity_id: Mapped[int | None] = mapped_column(
        ForeignKey("entities.id", ondelete="SET NULL"), nullable=True
    )
    provider_id: Mapped[int | None] = mapped_column(
        ForeignKey("providers.id", ondelete="SET NULL"), nullable=True
    )
    voice_id: Mapped[str] = mapped_column(String(128), default="")
    target_model: Mapped[str] = mapped_column(String(128), default="")
    speed: Mapped[float] = mapped_column(Float, default=1.0)
    pitch: Mapped[float] = mapped_column(Float, default=0.0)
    volume: Mapped[float] = mapped_column(Float, default=1.0)
    clone_audio_path: Mapped[str] = mapped_column(String(300), default="")
    clone_ref_text: Mapped[str] = mapped_column(Text, default="")
    clone_status: Mapped[str] = mapped_column(String(12), default="")
    clone_voice_id: Mapped[str] = mapped_column(String(128), default="")
    # 文生音色（提示词设计）——与克隆分开记录
    design_prompt: Mapped[str] = mapped_column(Text, default="")
    design_status: Mapped[str] = mapped_column(String(12), default="")
    preview_path: Mapped[str] = mapped_column(String(300), default="")
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    sort: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PromptTemplate(Base):
    """内置提示词模板。`is_builtin=0` 表示用户改过；恢复默认 = 覆盖回代码里的常量。"""

    __tablename__ = "prompt_templates"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), default="")
    category: Mapped[str] = mapped_column(String(24), default="")
    content: Mapped[str] = mapped_column(Text, default="")
    is_builtin: Mapped[bool] = mapped_column(Boolean, default=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
