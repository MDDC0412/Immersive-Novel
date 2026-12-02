"""书籍封面：上传本地图片，或用当前图像模型生成一张。

两条路都落在同一个地方：`data/images/<book_id>/cover-<随机>.<ext>`，
数据库只存相对路径 `books.cover_path`。换封面会删掉上一张，不留垃圾；
删书时 `data/images/<book_id>/` 整个目录被清掉，封面自然跟着走。
"""

from __future__ import annotations

import logging
import secrets
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import paths
from app.core.errors import AppError, ErrorCode
from app.db.models import Book
from app.providers import image as image_provider
from app.services import budget, usage
from app.services.images import service as image_service

logger = logging.getLogger("novel.covers")

# 封面是卡片缩略图，不需要超大文件；8 MB 足够放一张手机照片
MAX_BYTES = 8 * 1024 * 1024
MAX_PROMPT = 600
_EXT = {".png": "image/png", ".jpg": "image/jpeg", ".webp": "image/webp"}

# 卡片是竖版，按 2:3 生成（640×960）；比这更大的尺寸对书架缩略图没意义
COVER_ASPECT = "2:3"

# 生图模型对英文构图词理解更稳；明确「不要文字」，否则容易画出糊掉的标题
_COVER_SUFFIX = (
    "portrait book cover illustration, cinematic lighting, rich atmosphere, "
    "high detail, no text, no lettering, no watermark"
)


def _folder(book_id: int) -> Path:
    folder = paths.images_dir() / str(book_id)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _ext_of(data: bytes) -> str:
    """按文件头认格式，不信任上传时的 content-type（改个后缀就能骗过去）。"""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    raise AppError(
        ErrorCode.BAD_REQUEST,
        "封面只支持 PNG / JPG / WebP 图片。",
        status_code=400,
    )


def _unlink_cover(book: Book, relative: str | None) -> None:
    """删掉指定的那一张旧封面。

    **必须在数据库提交之后调用**，并且只删「这次被替换掉的那一个文件」——不按目录通配：
    两个并发的换封面请求，通配删除会把对方刚提交的新文件也删掉，库里就指向一个不存在的图。
    删不掉只记日志：换图已经成功，不该因为这个请求报 500。
    """
    if not relative:
        return
    try:
        target = (paths.data_dir() / relative).resolve()
        target.relative_to(paths.data_dir())
        target.unlink(missing_ok=True)
    except (OSError, ValueError):
        logger.warning("旧封面清理失败（书 %s）：%s", book.id, relative)


def _commit_new(book: Book, target: Path) -> None:
    """只改库里的封面路径；旧文件由 `_unlink_cover` 在提交后清理。"""
    book.cover_path = paths.rel_to_data(target)


def _write(book: Book, data: bytes, ext: str) -> Path:
    folder = _folder(book.id)
    target = folder / f"cover-{secrets.token_hex(4)}{ext}"
    # 先写临时文件再改名：中途挂掉不会留半张图给前端
    tmp = target.with_suffix(target.suffix + ".part")
    tmp.write_bytes(data)
    tmp.replace(target)
    return target


async def save_upload(
    session: AsyncSession, book: Book, data: bytes, content_type: str = ""
) -> Book:
    """保存用户上传的封面。`content_type` 只用于报错文案，格式以文件头为准。"""
    if not data:
        raise AppError(ErrorCode.BAD_REQUEST, "封面文件是空的。", status_code=400)
    if len(data) > MAX_BYTES:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"封面最大 {MAX_BYTES // 1024 // 1024} MB，这张图太大了。",
            status_code=400,
        )
    ext = _ext_of(data)
    if content_type and not content_type.lower().startswith("image/"):
        # 浏览器给的类型不对也照样收：很多系统把 png 当 octet-stream
        logger.info("封面上传的 content-type 不是 image/*：%s", content_type)
    target = _write(book, data, ext)
    previous = book.cover_path
    _commit_new(book, target)
    await session.commit()
    await session.refresh(book)
    # 新封面已经落库，这时删被替换掉的那一张才安全
    _unlink_cover(book, previous)
    return book


def build_prompt(book: Book, description: str = "") -> str:
    """封面提示词：用户描述优先；没写就用书名/作者兜底。"""
    head = (description or "").strip()
    if not head:
        head = f'Book cover for the Chinese novel "{book.title}"'
        if book.author.strip():
            head += f" by {book.author.strip()}"
    return f"{head[:MAX_PROMPT]}. {_COVER_SUFFIX}"


async def generate(session: AsyncSession, book: Book, *, description: str = "") -> Book:
    """用当前默认图像模型生成封面。失败抛 AppError，不落半成品。"""
    state = await image_service.current_provider(session)
    if not state.ready or state.provider is None or state.spec is None:
        raise AppError(
            ErrorCode.CAPABILITY_MISSING,
            state.detail or "还没有可用的图像模型，请先到「模型供应商」配置一个。",
            retryable=False,
        )
    await budget.ensure_allowed(
        session, capability="image", provider=state.provider, book_id=book.id, action="cover"
    )

    prompt = build_prompt(book, description)
    size = image_service.target_size(COVER_ASPECT, upscale=False)
    try:
        result = await image_provider.generate(state.spec, prompt=prompt, size=size, seed=None)
    except AppError as exc:
        logger.warning("封面生成失败（书 %s）：%s", book.id, exc.message)
        raise
    except Exception as exc:  # 网络、超时、返回结构异常都收成一句人话
        logger.warning("封面生成异常（书 %s）：%s", book.id, exc)
        raise AppError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            "图像服务调用失败，封面没有生成。",
            detail=f"{type(exc).__name__}: {exc}"[:200],
            retryable=True,
            status_code=503,
        ) from exc

    ext = _ext_of(result.data)
    target = _write(book, result.data, ext)
    previous = book.cover_path
    _commit_new(book, target)
    await usage.record_image(
        session,
        state.provider,
        count=1,
        book_id=book.id,
        ref_type="book",
        ref_id=book.id,
        note="封面",
    )
    await session.commit()
    await session.refresh(book)
    # 提交成功后才清被替换掉的那张
    _unlink_cover(book, previous)
    return book


async def remove(session: AsyncSession, book: Book) -> Book:
    """删掉封面，卡片回到文字占位。"""
    previous = book.cover_path
    book.cover_path = ""
    await session.commit()
    await session.refresh(book)
    # 库里已经清空，这时删文件才安全
    _unlink_cover(book, previous)
    return book


def file_of(book: Book) -> Path:
    """取封面文件；没有或丢了就 404（前端会退回占位）。"""
    if not book.cover_path:
        raise AppError(ErrorCode.NOT_FOUND, "这本书还没有封面。", status_code=404)
    target = (paths.data_dir() / book.cover_path).resolve()
    try:
        target.relative_to(paths.data_dir())
    except ValueError:
        raise AppError(ErrorCode.NOT_FOUND, "封面路径不合法。", status_code=404) from None
    if not target.exists():
        raise AppError(ErrorCode.NOT_FOUND, "封面文件丢失了，可以重新上传或生成。", status_code=404)
    return target


def media_type(path: Path) -> str:
    return _EXT.get(path.suffix.lower(), "application/octet-stream")
