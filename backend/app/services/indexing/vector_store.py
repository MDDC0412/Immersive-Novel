"""向量存取：SQLite BLOB + NumPy 精确余弦。

为什么不用向量数据库（docs/01-design.md §3.5）：单本 3000 块 × 1024 维 float32 ≈ 12 MB，
这个量级上 ANN 索引纯属负担，暴力余弦是**精确解**且更快。

内存约束的正确表述不是「永远只查一本书」，而是**任何一次检索只加载它需要的那一小部分**：
书内检索只加载这一本的矩阵，按 `book_id` 做 LRU（默认 2 本 ≈ 25 MB）；
全局模式只加载书级向量（100 本 ≈ 0.4 MB）。
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass

import numpy as np
from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.db.models import Book, Chunk, ChunkVector

# 同时缓存几本书的块矩阵。2 本 ≈ 25 MB，够「当前这本 + 刚翻过的那本」用
CACHE_LIMIT = 2

# 只实现 float32：一本 12 MB，精确、无需还原；int8 量化留到设置里再开
SUPPORTED_QUANT = "f32"


@dataclass(frozen=True, slots=True)
class VectorHit:
    chunk_id: int
    score: float


@dataclass(slots=True)
class _BookMatrix:
    chunk_ids: np.ndarray  # int64, shape (n,)
    matrix: np.ndarray  # float32, shape (n, dim)，已按行归一化


class VectorStore:
    """进程内向量缓存 + 精确余弦检索。

    一个实例挂一个进程（后端单进程，见 AGENTS.md §2.1）；写库后必须 `invalidate`。
    """

    def __init__(self, cache_limit: int = CACHE_LIMIT) -> None:
        self._cache: OrderedDict[int, _BookMatrix] = OrderedDict()
        self._cache_limit = max(1, cache_limit)

    # ------------------------------------------------------------------ #
    # 打包 / 解包
    # ------------------------------------------------------------------ #
    @staticmethod
    def pack(vector: list[float] | np.ndarray) -> tuple[bytes, float]:
        """向量 → (float32 字节, 模长)。模长预先算好，检索时省一次 sqrt。"""
        arr = np.asarray(vector, dtype=np.float32)
        if arr.ndim != 1 or arr.size == 0:
            raise AppError(ErrorCode.INTERNAL, "向量形状不对，无法入库。", status_code=500)
        return arr.tobytes(), float(np.linalg.norm(arr))

    @staticmethod
    def unpack(blob: bytes, dim: int) -> np.ndarray:
        arr = np.frombuffer(blob, dtype=np.float32)
        if arr.size != dim:
            raise AppError(
                ErrorCode.INTERNAL,
                f"向量长度和记录的维度对不上：dim={dim}，实际 {arr.size}。",
                status_code=500,
            )
        return arr

    # ------------------------------------------------------------------ #
    # 缓存
    # ------------------------------------------------------------------ #
    def invalidate(self, book_id: int | None = None) -> None:
        """写库或删书后调用；传 None 清空全部。"""
        if book_id is None:
            self._cache.clear()
        else:
            self._cache.pop(book_id, None)

    def cached_books(self) -> list[int]:
        """调试 / 测试用：当前缓存了哪几本。"""
        return list(self._cache)

    async def _load_matrix(self, session: AsyncSession, book_id: int) -> _BookMatrix | None:
        cached = self._cache.get(book_id)
        if cached is not None:
            self._cache.move_to_end(book_id)
            return cached

        rows = (
            await session.execute(
                select(
                    ChunkVector.chunk_id,
                    ChunkVector.dim,
                    ChunkVector.vec,
                    ChunkVector.norm,
                    ChunkVector.quant,
                )
                .join(Chunk, Chunk.id == ChunkVector.chunk_id)
                .where(Chunk.book_id == book_id)
                .order_by(ChunkVector.chunk_id)
            )
        ).all()
        if not rows:
            return None

        dim = int(rows[0][1])
        ids = np.empty(len(rows), dtype=np.int64)
        matrix = np.empty((len(rows), dim), dtype=np.float32)
        for index, (chunk_id, row_dim, blob, norm, quant) in enumerate(rows):
            if quant != SUPPORTED_QUANT:
                raise AppError(
                    ErrorCode.INTERNAL,
                    f"暂不支持 {quant} 量化向量，请重建这本书的索引。",
                    status_code=500,
                )
            if int(row_dim) != dim:
                raise AppError(
                    ErrorCode.INTERNAL,
                    "同一本书里出现了不同维度的向量，索引需要重建（多半是中途换过 Embedding 模型）。",
                    status_code=500,
                )
            ids[index] = int(chunk_id)
            vector = self.unpack(blob, dim)
            matrix[index] = vector / norm if norm > 0 else vector

        entry = _BookMatrix(chunk_ids=ids, matrix=matrix)
        self._cache[book_id] = entry
        self._cache.move_to_end(book_id)
        while len(self._cache) > self._cache_limit:
            self._cache.popitem(last=False)
        return entry

    # ------------------------------------------------------------------ #
    # 写入
    # ------------------------------------------------------------------ #
    async def upsert(
        self,
        session: AsyncSession,
        rows: list[tuple[int, list[float]]],
        *,
        model: str = "",
    ) -> int:
        """批量写块向量。同一 chunk 重复写会覆盖（重跑索引不该报错）。"""
        if not rows:
            return 0

        payload: list[dict] = []
        for chunk_id, vector in rows:
            blob, norm = self.pack(vector)
            payload.append(
                {
                    "chunk_id": chunk_id,
                    "dim": len(vector),
                    "vec": blob,
                    "norm": norm,
                    "model": model,
                    "quant": SUPPORTED_QUANT,
                }
            )

        statement = sqlite_insert(ChunkVector).values(payload)
        statement = statement.on_conflict_do_update(
            index_elements=[ChunkVector.chunk_id],
            set_={
                "dim": statement.excluded.dim,
                "vec": statement.excluded.vec,
                "norm": statement.excluded.norm,
                "model": statement.excluded.model,
                "quant": statement.excluded.quant,
            },
        )
        await session.execute(statement)
        await session.commit()

        # 写过的书缓存全部作废：不知道这些 chunk 属于哪几本，清全部最安全
        self.invalidate()
        return len(payload)

    async def delete_book(self, session: AsyncSession, book_id: int) -> None:
        """删书时由服务层顺带调用；数据库外键也会级联删掉 chunk_vectors。"""
        self.invalidate(book_id)
        del session, book_id  # 实际删除靠 chunks 的 CASCADE，这里只负责清缓存

    # ------------------------------------------------------------------ #
    # 检索
    # ------------------------------------------------------------------ #
    @staticmethod
    def _normalize(query: list[float] | np.ndarray, dim: int) -> np.ndarray:
        arr = np.asarray(query, dtype=np.float32)
        if arr.ndim != 1 or arr.size != dim:
            raise AppError(
                ErrorCode.INTERNAL,
                f"查询向量维度不对：期望 {dim}，实际 {arr.size}。",
                status_code=500,
            )
        norm = float(np.linalg.norm(arr))
        if norm == 0:
            raise AppError(
                ErrorCode.INTERNAL, "查询向量是零向量，无法计算相似度。", status_code=500
            )
        return arr / norm

    async def search(
        self,
        session: AsyncSession,
        book_id: int,
        query: list[float] | np.ndarray,
        *,
        k: int = 10,
    ) -> list[VectorHit]:
        """书内检索：加载这一本的矩阵，一次矩阵乘法拿 top-k（精确解）。"""
        if k <= 0:
            return []
        cached = self._cache.get(book_id)
        dim = int(np.asarray(query).size)
        if cached is not None:
            dim = int(cached.matrix.shape[1])
        unit = self._normalize(query, dim)

        entry = await self._load_matrix(session, book_id)
        if entry is None or entry.matrix.shape[0] == 0:
            return []
        if entry.matrix.shape[1] != unit.size:
            raise AppError(
                ErrorCode.INTERNAL,
                f"查询向量维度（{unit.size}）和这本书的索引维度（{entry.matrix.shape[1]}）不一致，"
                "多半是换过 Embedding 模型，请重建索引。",
                status_code=500,
            )

        scores = entry.matrix @ unit  # 行已归一化，点积即余弦
        return self._top_k(entry.chunk_ids, scores, k)

    @staticmethod
    def _top_k(ids: np.ndarray, scores: np.ndarray, k: int) -> list[VectorHit]:
        take = min(k, scores.size)
        # argpartition 是 O(n)，比全排序快；再对取出的 take 个排序
        if take < scores.size:
            picked = np.argpartition(-scores, take - 1)[:take]
        else:
            picked = np.arange(scores.size)
        picked = picked[np.argsort(-scores[picked])]
        return [VectorHit(chunk_id=int(ids[i]), score=float(scores[i])) for i in picked]

    async def search_books(
        self,
        session: AsyncSession,
        query: list[float] | np.ndarray,
        *,
        k: int = 5,
    ) -> list[tuple[int, float]]:
        """书目层路由：在书级向量里找最像的几本（100 本 ≈ 0.4 MB，每次现算即可）。"""
        rows = (
            await session.execute(
                select(Book.id, Book.book_summary_dim, Book.book_summary_vec).where(
                    Book.book_summary_vec.is_not(None)
                )
            )
        ).all()
        if not rows:
            return []

        dim = int(rows[0][1])
        unit = self._normalize(query, dim)
        ids = np.empty(len(rows), dtype=np.int64)
        matrix = np.empty((len(rows), dim), dtype=np.float32)
        for index, (book_id, row_dim, blob) in enumerate(rows):
            if int(row_dim) != dim:
                continue  # 换过模型的书跳过，不因为一本书脏了整体
            ids[index] = int(book_id)
            vector = self.unpack(blob, dim)
            norm = float(np.linalg.norm(vector))
            matrix[index] = vector / norm if norm > 0 else vector

        scores = matrix @ unit
        hits = self._top_k(ids, scores, k)
        return [(hit.chunk_id, hit.score) for hit in hits]


# 单进程一个实例，挂载后供检索链路复用（AGENTS.md §2.1）
vector_store = VectorStore()
