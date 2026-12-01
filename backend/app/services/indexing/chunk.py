"""分块：把一章的段落切成检索单元（chunk）。

来源与改造
----------
算法搬自用户另一个项目 `RAG/backend/app/services/chunking.py`（同一作者，可直接复用），
针对小说做了三处改造：

1. **尺寸单位从 token 换成字符**。中文小说按字数切更可预测；也免掉 `tiktoken` 依赖——
   它首次使用要从网上下 BPE 词表，离线/内网环境直接废掉。
2. **元数据从 `page_no` 换成章内段落序号区间 `seg_start..seg_end`**。
   引用角标要跳到「第几段」并高亮，页码对小说没有意义。
3. **去掉 `fixed` 与 `markdown` 两种策略**。前者按长度硬切会切断句子、引用会指到半句话；
   后者依赖 `langchain_text_splitters`，而本项目禁止引入 LangChain（AGENTS.md §2.9），
   且章节结构已由 M1 的切章提供，不必再从 `#` 标题推。

策略
----
| strategy  | 边界依据 | 需要 Embedding | 适合 |
|---|---|---|---|
| recursive | 段落 → 句末 → 逗号逐级下切，再聚合 | 否 | **默认**，叙事文本 |
| sentence  | 一律先断句再聚合 | 否 | 对白密集、句子偏长的章 |
| paragraph | 以段为单位聚合，段过长才下切 | 否 | 作者本来分好段的书 |
| semantic  | 相邻句向量相似度骤降处断开 | **是** | 话题跳跃频繁的书（默认关） |

统一约束
--------
- **绝不跨章**：块的 `seg_start/seg_end` 只在本章内有意义。
- 极小尾块（< `MIN_CHUNK_CHARS`）并入前一块，避免大量碎片。
- 块内不切断句子；只有单句本身超过目标字数时才退化为按逗号或硬切。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.core.errors import AppError, ErrorCode

DEFAULT_TARGET_CHARS = 400
MIN_TARGET_CHARS = 100
MAX_TARGET_CHARS = 2000
MIN_CHUNK_CHARS = 60

STRATEGIES: tuple[str, ...] = ("recursive", "sentence", "paragraph", "semantic")
LOCAL_STRATEGIES: tuple[str, ...] = ("recursive", "sentence", "paragraph")

STRATEGY_LABEL = {
    "recursive": "递归聚合",
    "sentence": "句子聚合",
    "paragraph": "段落聚合",
    "semantic": "语义分块",
}

STRATEGY_HINT = {
    "recursive": "优先在段落与句末标点处断开，通用性最好，推荐。",
    "sentence": "先把文本拆成完整句子再聚合，对白不会被拦腰截断。",
    "paragraph": "以段落为单位聚合，引用最贴近作者原本的分段。",
    "semantic": "逐句算相似度，话题转折处断开。需要 Embedding，入库成本约翻倍。",
}

# 句末标点（中文为主，兼容英文）。省略号整体算一个边界。
_SENTENCE_RE = re.compile(r"[^。！？；…!?;]+(?:…+|。|！|？|；|!|\?|;)?")
# 二级边界：逗号、顿号、破折号
_CLAUSE_RE = re.compile(r"[^，、—,]+(?:，|、|—|,)?")
# 空行分段（与 ingest 的段落切分保持一致）
_PARAGRAPH_RE = re.compile(r"\n\s*\n")


@dataclass(frozen=True, slots=True)
class Unit:
    """一段可参与聚合的最小单元：一句话，或一个段落。

    `seg_idx` 是**章内段落序号**，聚合时要一路带下去，否则引用就跳不到原文。
    """

    text: str
    seg_idx: int


@dataclass(slots=True)
class ChunkDraft:
    """未入库的块草稿。"""

    idx: int
    text: str
    seg_start: int
    seg_end: int
    char_count: int = 0

    def __post_init__(self) -> None:
        self.char_count = len(self.text)


@dataclass(slots=True)
class ChunkResult:
    chunks: list[ChunkDraft] = field(default_factory=list)
    strategy: str = "recursive"
    target_chars: int = DEFAULT_TARGET_CHARS
    warnings: list[str] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.chunks)

    @property
    def total_chars(self) -> int:
        return sum(chunk.char_count for chunk in self.chunks)


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #
def split_sentences(text: str) -> list[str]:
    """切句，保留标点。空片段丢弃。"""
    return [part.strip() for part in _SENTENCE_RE.findall(text) if part.strip()]


def _split_by_clause(text: str, target: int) -> list[str]:
    """按逗号等二级边界切，仍超长就硬切。"""
    parts = [part for part in _CLAUSE_RE.findall(text) if part.strip()]
    out: list[str] = []
    buffer = ""
    for part in parts:
        if len(part) > target:
            if buffer:
                out.append(buffer)
                buffer = ""
            for start in range(0, len(part), target):
                out.append(part[start : start + target])
            continue
        if len(buffer) + len(part) > target and buffer:
            out.append(buffer)
            buffer = part
        else:
            buffer += part
    if buffer:
        out.append(buffer)
    return [item.strip() for item in out if item.strip()]


def _units_from_paragraph(unit: Unit, target: int, *, at_sentence: bool) -> list[Unit]:
    """把一个段落拆成若干不超过 target 的单元，继承同一个 seg_idx。"""
    text = unit.text
    if len(text) <= target:
        return [unit]

    pieces: list[str] = []
    sentences = split_sentences(text)
    for sentence in sentences:
        if len(sentence) <= target:
            pieces.append(sentence)
        else:
            pieces.extend(_split_by_clause(sentence, target))
    if not pieces:
        pieces = _split_by_clause(text, target)
    del at_sentence  # 目前两条分支的处理一致，保留参数便于将来分化
    return [Unit(text=piece, seg_idx=unit.seg_idx) for piece in pieces]


def _aggregate(units: list[Unit], target: int) -> list[ChunkDraft]:
    """把单元聚合成块；块只增不切句子，段落序号区间自然展开。"""
    drafts: list[ChunkDraft] = []
    buffer: list[str] = []
    seg_start: int | None = None
    seg_end: int | None = None
    size = 0

    def flush() -> None:
        nonlocal buffer, seg_start, seg_end, size
        if not buffer or seg_start is None or seg_end is None:
            return
        drafts.append(
            ChunkDraft(
                idx=len(drafts),
                text="".join(buffer).strip(),
                seg_start=seg_start,
                seg_end=seg_end,
            )
        )
        buffer = []
        seg_start = None
        seg_end = None
        size = 0

    for unit in units:
        # 加进来会明显超过目标就先收口，避免出现「一快块把两章内容装进去」
        if buffer and size + len(unit.text) > int(target * 1.3):
            flush()
        if seg_start is None:
            seg_start = unit.seg_idx
        seg_end = unit.seg_idx
        buffer.append(unit.text)
        size += len(unit.text)
        if size >= target:
            flush()
    flush()
    return [draft for draft in drafts if draft.text]


def _merge_tiny(drafts: list[ChunkDraft]) -> list[ChunkDraft]:
    """把过短的尾块并入前一块，并重排序号。"""
    merged: list[ChunkDraft] = []
    for draft in drafts:
        if merged and draft.char_count < MIN_CHUNK_CHARS:
            prev = merged[-1]
            prev.text = f"{prev.text}\n{draft.text}".strip()
            prev.seg_end = max(prev.seg_end, draft.seg_end)
            prev.__post_init__()
        else:
            merged.append(draft)
    for index, draft in enumerate(merged):
        draft.idx = index
    return merged


def _validate(target_chars: int, strategy: str) -> None:
    if strategy not in STRATEGIES:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"未知的分块策略 `{strategy}`，可选：{'、'.join(STRATEGIES)}。",
            status_code=400,
        )
    if not MIN_TARGET_CHARS <= target_chars <= MAX_TARGET_CHARS:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"块目标字数应在 {MIN_TARGET_CHARS}–{MAX_TARGET_CHARS} 之间，收到 {target_chars}。",
            status_code=400,
        )


# --------------------------------------------------------------------------- #
# 入口（本地策略）
# --------------------------------------------------------------------------- #
def split_chapter(
    units: list[Unit],
    *,
    strategy: str = "recursive",
    target_chars: int = DEFAULT_TARGET_CHARS,
) -> ChunkResult:
    """把一个章的段落切成块。纯函数，可在进程池里跑（AGENTS.md §2.2）。"""
    _validate(target_chars, strategy)
    if strategy == "semantic":
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "semantic 分块需要 Embedding，请用 split_chapter_semantic。",
            status_code=400,
        )

    prepared: list[Unit] = []
    for unit in units:
        if not unit.text.strip():
            continue
        if strategy == "sentence":
            # 一律断句：对白多的章，段落里常混着旁白与对话
            prepared.extend(
                Unit(text=piece, seg_idx=unit.seg_idx) for piece in split_sentences(unit.text)
            )
        elif strategy == "paragraph":
            # 段落优先：只在段落超过目标两倍时才下切
            if len(unit.text) > target_chars * 2:
                prepared.extend(_units_from_paragraph(unit, target_chars, at_sentence=True))
            else:
                prepared.append(unit)
        else:  # recursive
            prepared.extend(_units_from_paragraph(unit, target_chars, at_sentence=True))

    result = ChunkResult(strategy=strategy, target_chars=target_chars)
    result.chunks = _merge_tiny(_aggregate(prepared, target_chars))
    if not result.chunks:
        result.warnings.append("本章没有切出任何内容，请确认章节正文非空。")
    return result


# --------------------------------------------------------------------------- #
# 语义分块（需要 Embedding）
# --------------------------------------------------------------------------- #
async def split_chapter_semantic(
    units: list[Unit],
    *,
    embed_fn,
    target_chars: int = DEFAULT_TARGET_CHARS,
    threshold: float = 0.55,
) -> ChunkResult:
    """相邻句向量相似度低于阈值处断开。

    **跨段拉平再比**：小说一段常常只有一两句，若只在段内比较，永远等不到转折。
    所以先把整章的句子按顺序拉平（每句记住自己的 `seg_idx`），逐对算相似度。

    `embed_fn` 收一批文本、按顺序返回向量；分批由调用方（Embedding 适配器）负责，
    这里不再切一层，否则两层批大小会互相打架。
    """
    _validate(target_chars, "semantic")
    result = ChunkResult(strategy="semantic", target_chars=target_chars)

    # 1) 拉平成 (句子, 段落序号)，顺序即阅读顺序
    flat: list[Unit] = []
    for unit in units:
        if not unit.text.strip():
            continue
        sentences = split_sentences(unit.text)
        if not sentences:
            continue
        flat.extend(Unit(text=sentence, seg_idx=unit.seg_idx) for sentence in sentences)

    if len(flat) <= 1:
        prepared = [
            piece
            for unit in units
            if unit.text.strip()
            for piece in _units_from_paragraph(unit, target_chars, at_sentence=True)
        ]
        result.chunks = _merge_tiny(_aggregate(prepared, target_chars))
        if not result.chunks:
            result.warnings.append("语义分块没有产出内容，建议改用 recursive。")
        return result

    # 2) 一次拿全部句向量，逐对比较
    vectors = await embed_fn([unit.text for unit in flat])

    # 3) 相似度骤降处断开，同时保证不超过目标字数
    prepared: list[Unit] = []
    buffer: list[Unit] = [flat[0]]
    size = len(flat[0].text)
    cuts = 0
    for index in range(1, len(flat)):
        similarity = _cosine(vectors[index - 1], vectors[index])
        over_size = size + len(flat[index].text) > int(target_chars * 1.3)
        if similarity < threshold or over_size:
            prepared.append(
                Unit(text="".join(item.text for item in buffer), seg_idx=buffer[0].seg_idx)
            )
            if similarity < threshold:
                cuts += 1
            buffer = [flat[index]]
            size = len(flat[index].text)
        else:
            buffer.append(flat[index])
            size += len(flat[index].text)
    if buffer:
        prepared.append(Unit(text="".join(item.text for item in buffer), seg_idx=buffer[0].seg_idx))

    # 语义分块**不要再走通用聚合**：聚合会按目标字数把刚切开的语义边界又并回去，
    # 等于白切。这里的 buffer 循环已经完成了「相似度高就连、低就断」。
    drafts = [
        ChunkDraft(idx=index, text=unit.text, seg_start=unit.seg_idx, seg_end=unit.seg_idx)
        for index, unit in enumerate(prepared)
        if unit.text.strip()
    ]
    result.chunks = _merge_tiny(drafts)
    if cuts:
        result.warnings.append(f"按语义边界断开了 {cuts} 处。")
    if not result.chunks:
        result.warnings.append("语义分块没有产出内容，建议改用 recursive。")
    return result


def _cosine(a: list[float], b: list[float]) -> float:
    """余弦相似度；维度不一致或零向量返回 0，不抛异常。"""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    norm_a = sum(x * x for x in a) ** 0.5
    norm_b = sum(y * y for y in b) ** 0.5
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)
