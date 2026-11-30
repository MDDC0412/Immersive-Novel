"""按格式分派解析，统一产出「纯文本 + 标题」。

设计原则（AGENTS.md §2.3）：
- 解析失败不抛裸异常，一律 AppError，且**给出下一步该怎么做**。
- 能降级就降级：`.doc` 没有 LibreOffice 时退到 antiword，再不行才报错。
- 解析结果只返回文本，不碰数据库；耗时任务由调用方放进 CPU 进程池。
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path

from charset_normalizer import from_bytes

from app.core.errors import AppError, ErrorCode

SUPPORTED_EXTS = {".txt", ".md", ".markdown", ".docx", ".doc", ".epub"}

# Word 标题样式名：中文版是「标题 1」，英文版是「Heading 1」
_HEADING_STYLE = re.compile(r"^(?:heading|标题)\s*([1-6])$", re.IGNORECASE)

# LibreOffice 在 Windows 的默认安装位置
_SOFFICE_CANDIDATES = (
    r"C:\Program Files\LibreOffice\program\soffice.exe",
    r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
)


@dataclass(slots=True)
class ParsedDocument:
    """解析结果。`text` 是我们自己规范化后的文本，字符偏移相对它计算。"""

    title: str
    text: str
    format: str
    warnings: list[str] = field(default_factory=list)


def _error(message: str, *, detail: str | None = None) -> AppError:
    return AppError(
        code=ErrorCode.UNSUPPORTED_FORMAT if detail else ErrorCode.PARSE_FAILED,
        message=message,
        detail=detail,
        status_code=400,
    )


# --------------------------------------------------------------------------- #
# 纯文本 / Markdown
# --------------------------------------------------------------------------- #
def decode_bytes(raw: bytes) -> str:
    """识别编码并解码。国内小说 txt 里 GBK / GB18030 极其常见。"""
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig", errors="replace")

    guess = from_bytes(raw[: 512 * 1024]).best()
    encoding = guess.encoding if guess and guess.encoding else "utf-8"
    try:
        return raw.decode(encoding, errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


def _guess_title_from_text(text: str, fallback: str) -> str:
    for line in text.split("\n")[:5]:
        s = line.strip().lstrip("#").strip()
        if 2 <= len(s) <= 30 and not s.endswith(("。", "！", "？", "…", "，", "；")):
            return s
    return fallback


# --------------------------------------------------------------------------- #
# .docx
# --------------------------------------------------------------------------- #
def parse_docx(path: Path, fallback_title: str) -> ParsedDocument:
    try:
        import docx  # python-docx
    except ImportError as exc:  # pragma: no cover - 依赖缺失时才会走到
        raise _error("缺少 python-docx，无法解析 .docx", detail=str(exc)) from exc

    try:
        document = docx.Document(str(path))
    except Exception as exc:
        raise AppError(
            code=ErrorCode.PARSE_FAILED,
            message="这个 .docx 打不开，可能已损坏或不是真正的 Word 文档",
            detail=str(exc)[:200],
            status_code=400,
        ) from exc

    blocks: list[str] = []
    for para in document.paragraphs:
        text = (para.text or "").strip()
        if not text:
            continue
        style_name = (para.style.name if para.style else "") or ""
        match = _HEADING_STYLE.match(style_name)
        if match:
            # 把 Word 标题转成 Markdown 标题，切章时按结构信号处理
            blocks.append(f"{'#' * int(match.group(1))} {text}")
        else:
            blocks.append(text)

    body = "\n\n".join(blocks)
    title = (document.core_properties.title or "").strip() or fallback_title
    return ParsedDocument(title=title or fallback_title, text=body, format="docx")


# --------------------------------------------------------------------------- #
# .epub
# --------------------------------------------------------------------------- #
_BLOCK_TAGS: frozenset[str] = frozenset(
    {
        "p",
        "div",
        "br",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "li",
        "tr",
        "blockquote",
        "section",
        "article",
        "hr",
        "td",
    }
)


class _HtmlText(HTMLParser):
    """极简 HTML 取文本：块级标签处断行，跳过 script/style。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in {"script", "style"}:
            self._skip += 1
        elif tag in _BLOCK_TAGS:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"}:
            self._skip = max(0, self._skip - 1)
        elif tag in _BLOCK_TAGS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self._parts.append(data)

    def text(self) -> str:
        return "".join(self._parts)


def html_to_text(html: str) -> str:
    parser = _HtmlText()
    try:
        parser.feed(html)
        parser.close()
    except Exception:
        # HTML 再乱也不该让整本书进不来
        return re.sub(r"<[^>]+>", "", html)
    text = parser.text()
    lines = [ln.strip() for ln in text.split("\n")]
    collapsed = [ln for ln in lines if ln]
    return "\n\n".join(collapsed)


def parse_epub(path: Path, fallback_title: str) -> ParsedDocument:
    try:
        import ebooklib
        from ebooklib import epub
    except ImportError as exc:  # pragma: no cover
        raise _error("缺少 ebooklib，无法解析 .epub", detail=str(exc)) from exc

    try:
        book = epub.read_epub(str(path), options={"ignore_ncx": True})
    except Exception as exc:
        raise AppError(
            code=ErrorCode.PARSE_FAILED,
            message="这个 .epub 打不开，可能已损坏或受 DRM 保护",
            detail=str(exc)[:200],
            status_code=400,
        ) from exc

    blocks: list[str] = []
    for item in book.get_items_of_type(ebooklib.ITEM_DOCUMENT):  # type: ignore[attr-defined]
        raw = item.get_content()
        html = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
        text = html_to_text(html)
        if text.strip():
            blocks.append(text)

    meta_title = ""
    try:
        titles = book.get_metadata("DC", "title")
        if titles and titles[0] and titles[0][0]:
            meta_title = str(titles[0][0]).strip()
    except Exception:
        meta_title = ""

    return ParsedDocument(
        title=meta_title or fallback_title,
        text="\n\n".join(blocks),
        format="epub",
    )


# --------------------------------------------------------------------------- #
# .doc（老二进制格式）：只能靠外部工具
# --------------------------------------------------------------------------- #
def find_soffice() -> str | None:
    found = shutil.which("soffice") or shutil.which("soffice.exe")
    if found:
        return found
    for candidate in _SOFFICE_CANDIDATES:
        if Path(candidate).exists():
            return candidate
    return None


def find_antiword() -> str | None:
    return shutil.which("antiword")


def word_com_available() -> bool:
    """Windows + 已安装 Microsoft Office / WPS 时，可以用 COM 转 .doc。

    只查注册表，不启动 Word——启动一次要一两秒，探测不该付这个代价。
    """
    if os.name != "nt":
        return False
    try:
        import win32com.client  # noqa: F401
    except ImportError:
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "Word.Application"):
            return True
    except OSError:
        return False


def _convert_doc_with_word(src: Path, out_dir: Path) -> Path | None:
    """用 Word COM 把 .doc 另存为 .docx。失败一律返回 None，由上层继续降级。"""
    try:
        import pythoncom
        import win32com.client
    except ImportError:
        return None

    target = out_dir / f"{src.stem}.docx"
    pythoncom.CoInitialize()  # 进程池/线程里也必须先初始化 COM
    word = None
    try:
        word = win32com.client.DispatchEx("Word.Application")
        word.Visible = False
        word.DisplayAlerts = 0
        doc = word.Documents.Open(str(src), ReadOnly=True, AddToRecentFiles=False, Visible=False)
        try:
            doc.SaveAs2(str(target), FileFormat=16)  # wdFormatXMLDocument
        finally:
            doc.Close(SaveChanges=0)
        return target if target.exists() else None
    except Exception:  # COM 抛出的异常类型很杂，一律视为「这条路走不通」
        return None
    finally:
        if word is not None:
            with contextlib.suppress(Exception):
                word.Quit()
        pythoncom.CoUninitialize()


def parse_doc(path: Path, fallback_title: str) -> ParsedDocument:
    """.doc 是二进制复合文档，Python 没有可靠的纯 Python 解析器。

    依次尝试：LibreOffice 转 docx（保留标题层级）→ antiword（只有纯文本）→ 报错。
    """
    soffice = find_soffice()
    if soffice:
        out_dir = path.parent / f".conv_{path.stem}"
        out_dir.mkdir(exist_ok=True)
        try:
            subprocess.run(
                [
                    soffice,
                    "--headless",
                    "--convert-to",
                    "docx",
                    "--outdir",
                    str(out_dir),
                    str(path),
                ],
                check=True,
                capture_output=True,
                timeout=180,
            )
            converted = out_dir / f"{path.stem}.docx"
            if converted.exists():
                parsed = parse_docx(converted, fallback_title)
                parsed.format = "doc"
                return parsed
        except (subprocess.SubprocessError, OSError):
            pass  # 落到 antiword
        finally:
            shutil.rmtree(out_dir, ignore_errors=True)

    if word_com_available():
        out_dir = path.parent / f".conv_{path.stem}"
        out_dir.mkdir(exist_ok=True)
        try:
            converted = _convert_doc_with_word(path, out_dir)
            if converted is not None:
                parsed = parse_docx(converted, fallback_title)
                parsed.format = "doc"
                return parsed
        finally:
            shutil.rmtree(out_dir, ignore_errors=True)

    antiword = find_antiword()
    if antiword:
        try:
            result = subprocess.run(
                [antiword, str(path)], check=True, capture_output=True, timeout=120
            )
            text = result.stdout.decode("utf-8", errors="replace")
            if text.strip():
                return ParsedDocument(
                    title=fallback_title,
                    text=text,
                    format="doc",
                    warnings=["用 antiword 提取，标题层级可能丢失，建议另存为 .docx 重新上传"],
                )
        except (subprocess.SubprocessError, OSError):
            pass

    raise AppError(
        code=ErrorCode.UNSUPPORTED_FORMAT,
        message="无法解析 .doc：这台机器上没有 LibreOffice、Microsoft Office 或 antiword",
        detail=(
            "三条路都不可用。任选其一：① 用 Word / WPS 打开后另存为 .docx 再上传；"
            "② 安装 LibreOffice；③ 安装 Microsoft Office（本机会自动走 Word 转换）。"
        ),
        status_code=400,
    )


# --------------------------------------------------------------------------- #
# 入口
# --------------------------------------------------------------------------- #
def parse_file(path: Path, original_name: str | None = None) -> ParsedDocument:
    """按扩展名分派。`original_name` 只用于推断书名，不参与磁盘路径。"""
    name = original_name or path.name
    ext = Path(name).suffix.lower()
    fallback_title = Path(name).stem.strip() or "未命名"

    if ext not in SUPPORTED_EXTS:
        raise AppError(
            code=ErrorCode.UNSUPPORTED_FORMAT,
            message=f"暂不支持 {ext or '无扩展名'} 格式",
            detail=f"目前支持：{'、'.join(sorted(SUPPORTED_EXTS))}",
            status_code=400,
        )

    if ext in {".txt", ".md", ".markdown"}:
        raw = path.read_bytes()
        text = decode_bytes(raw)
        return ParsedDocument(
            title=_guess_title_from_text(text, fallback_title),
            text=text,
            format=ext.lstrip("."),
        )

    if ext == ".docx":
        return parse_docx(path, fallback_title)

    if ext == ".epub":
        return parse_epub(path, fallback_title)

    return parse_doc(path, fallback_title)
