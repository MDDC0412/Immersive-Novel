"""导入章节梗概：把用户在外部（免费）生成好的摘要贴进来，按章号或顺序落到 `chapter_summaries`。

**不调用任何模型，不计费。** 它只补「摘要层」：全局问答的书级路由与章节筛选靠摘要，
但真正引用原文还需要对应章节有分块与向量——导入完可以接着点「开始 / 继续」把入库补齐。

支持两种贴法（都能用）：
1. **带章号**：每段以 `第12章` / `## 第12章` / `12.` / `[12]` 开头，章号是目录里的 1 基编号；
2. **不带章号**：按空行分段，从「起始章」开始顺序对应（适合一次只导几章）。
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.db.models import Book, Chapter, ChapterSummary

logger = logging.getLogger("novel.indexing.summary_import")

MAX_TEXT = 500_000
MAX_ITEMS = 5_000
MAX_SUMMARY_CHARS = 2_000

# 行首章号：去掉 markdown 的 # / * / 空白之后再匹配
_MARKERS = (
    re.compile(r"^第\s*(\d+)\s*[章节回]\s*[：:、.\-—\s]*(.*)$"),
    re.compile(r"^(\d+)\s*[.、)）]\s*(.*)$"),
    re.compile(r"^\[(\d+)\]\s*(.*)$"),
)


@dataclass(slots=True)
class ParsedSummary:
    """一条待导入的摘要。`number` 是 1 基章号；None = 不带章号，按顺序落。"""

    number: int | None
    summary: str


@dataclass(slots=True)
class ImportResult:
    parsed: int = 0
    imported: int = 0
    skipped_existing: int = 0
    out_of_range: int = 0
    unmatched: int = 0
    chapter_from: int = 0
    chapter_to: int = 0


def _normalize_line(line: str) -> str:
    return line.strip().lstrip("#").lstrip("*").strip()


def _marker(line: str) -> tuple[int, str] | None:
    text = _normalize_line(line)
    for pattern in _MARKERS:
        match = pattern.match(text)
        if match:
            return int(match.group(1)), match.group(2).strip()
    return None


def _parse_json(text: str) -> list[ParsedSummary] | None:
    """JSON 也收：列表（对象带 chapter/idx/index + summary，或纯字符串）或 {章号: 摘要}。"""
    stripped = text.strip()
    if not stripped.startswith(("{", "[")):
        return None
    try:
        data = json.loads(stripped)
    except ValueError:
        return None
    items: list[ParsedSummary] = []
    if isinstance(data, dict):
        for key, value in data.items():
            try:
                number = int(str(key).strip())
            except ValueError:
                continue
            if isinstance(value, str):
                items.append(ParsedSummary(number=number, summary=value.strip()))
        return items
    if isinstance(data, list):
        for entry in data:
            if isinstance(entry, str):
                items.append(ParsedSummary(number=None, summary=entry.strip()))
                continue
            if not isinstance(entry, dict):
                continue
            raw_number = entry.get("chapter") or entry.get("idx") or entry.get("index")
            try:
                number = int(raw_number) if raw_number is not None else None
            except (TypeError, ValueError):
                number = None
            summary = str(entry.get("summary") or "").strip()
            if summary:
                items.append(ParsedSummary(number=number, summary=summary))
        return items
    return None


def parse(text: str) -> list[ParsedSummary]:
    """把粘贴内容拆成「章号 + 摘要」。带章号优先；一个都没识别到就按空行顺序切。"""
    text = (text or "").strip()
    if not text:
        return []
    from_json = _parse_json(text)
    if from_json is not None:
        return from_json[:MAX_ITEMS]

    items: list[ParsedSummary] = []
    current_number: int | None = None
    current_lines: list[str] = []

    def flush() -> None:
        nonlocal current_number, current_lines
        body = "\n".join(line for line in current_lines if line.strip()).strip()
        if body:
            items.append(ParsedSummary(number=current_number, summary=body[:MAX_SUMMARY_CHARS]))
        current_lines = []

    seen_marker = False
    preamble: list[str] = []
    for line in text.splitlines():
        found = _marker(line)
        if found is not None:
            seen_marker = True
            flush()
            current_number, trailing = found
            if trailing:
                current_lines.append(trailing)
            continue
        if current_number is None and not seen_marker:
            preamble.append(line)
            continue
        current_lines.append(line)
    flush()

    if seen_marker:
        return items[:MAX_ITEMS]
    # 没有章号：按空行分段顺序对应；preamble 就是全文
    body = "\n".join(preamble).strip()
    blocks = [block.strip() for block in re.split(r"\n\s*\n", body) if block.strip()]
    return [
        ParsedSummary(number=None, summary=block[:MAX_SUMMARY_CHARS])
        for block in blocks[:MAX_ITEMS]
    ]


async def import_summaries(
    session: AsyncSession,
    book: Book,
    *,
    text: str,
    chapter_from: int = 0,
    chapter_to: int | None = None,
    overwrite: bool = False,
) -> ImportResult:
    """把解析出的摘要写进指定章节范围。默认只补缺失，不覆盖已有摘要（避免擦掉花过钱的）。"""
    if len(text or "") > MAX_TEXT:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"一次最多导入 {MAX_TEXT // 1000}K 字符，请分批导入。",
            status_code=400,
        )
    chapters = list(
        await session.scalars(
            select(Chapter).where(Chapter.book_id == book.id).order_by(Chapter.idx)
        )
    )
    if not chapters:
        raise AppError(ErrorCode.BAD_REQUEST, "这本书还没有章节，先完成解析。", status_code=400)

    low = max(0, int(chapter_from))
    # 先校验下界：越界要在排序之前拦住，否则 100 会被 sorted 换成最后一章、静默落位
    if low > chapters[-1].idx:
        raise AppError(ErrorCode.BAD_REQUEST, "起始章超出这本书的章节范围。", status_code=400)
    # chapter_to 为 None = 「全文」：上界应当是这本书的最后一章，不是起始章
    high = chapters[-1].idx if chapter_to is None else int(chapter_to)
    low, high = sorted((low, high))
    high = min(high, chapters[-1].idx)

    in_range = [chapter for chapter in chapters if low <= chapter.idx <= high]
    by_number = {chapter.idx + 1: chapter for chapter in in_range}

    parsed = parse(text)
    if not parsed:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "没解析出任何摘要。每段以「第12章」开头，或按空行分段、从起始章顺序对应。",
            status_code=400,
        )

    result = ImportResult(parsed=len(parsed), chapter_from=low, chapter_to=high)
    targets: list[tuple[Chapter, ParsedSummary]] = []
    sequential = [chapter for chapter in in_range]
    cursor = 0
    for item in parsed:
        if item.number is not None:
            chapter = by_number.get(item.number)
            if chapter is None:
                # 章号在书里但不在这次范围，或书里根本没有这一章
                result.out_of_range += 1
                continue
            targets.append((chapter, item))
        else:
            if cursor >= len(sequential):
                result.out_of_range += 1
                continue
            targets.append((sequential[cursor], item))
            cursor += 1

    existing_rows = {
        row.chapter_id: row
        for row in await session.scalars(
            select(ChapterSummary).where(
                ChapterSummary.book_id == book.id,
                ChapterSummary.chapter_id.in_([chapter.id for chapter, _ in targets]),
            )
        )
    }

    # 同一批里可能有多条指向同一章（重复章号，或带号与不带号混排）。
    # 暂存行在 commit 之前查不到，必须自己记一份，否则会插两次同一个主键、整批回滚。
    pending: dict[int, ChapterSummary] = {}
    written: set[int] = set()
    skipped: set[int] = set()
    entries_written = 0

    for chapter, item in targets:
        summary = item.summary.strip()
        if not summary:
            continue
        row = existing_rows.get(chapter.id)
        if row is None:
            row = pending.get(chapter.id)
        if row is not None:
            if not overwrite:
                # 按「章」去重计数：同批重复章号不该把「已有摘要跳过」算成两章
                skipped.add(chapter.id)
                continue
            # 只替换梗概：已有的角色/场景增量保留，避免导入把角色卡和场景卡擦掉
            row.summary = summary
            row.model = "imported"
            row.prompt_key = "imported"
            row.prompt_version = 0
            row.tokens_in = 0
            row.tokens_out = 0
        else:
            row = ChapterSummary(
                chapter_id=chapter.id,
                book_id=book.id,
                summary=summary,
                entities_json="{}",
                scenes_json="[]",
                model="imported",
                prompt_key="imported",
                prompt_version=0,
            )
            session.add(row)
            pending[chapter.id] = row
        written.add(chapter.id)
        entries_written += 1

    result.imported = len(written)
    result.skipped_existing = len(skipped)

    # unmatched 按「条目」算，imported/skipped 按「章」算：同章多条时不能混用
    result.unmatched = max(0, result.parsed - entries_written - len(skipped) - result.out_of_range)
    await session.commit()
    logger.info(
        "导入梗概：书 %s 范围 %s-%s，解析 %d 条，写入 %d，跳过已有 %d，越界 %d",
        book.id,
        low,
        high,
        result.parsed,
        result.imported,
        result.skipped_existing,
        result.out_of_range,
    )
    return result
