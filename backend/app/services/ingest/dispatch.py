"""按格式分派解析，统一产出「纯文本 + 标题」。

设计原则（AGENTS.md §2.3）：
- 解析失败不抛裸异常，一律 AppError，且**给出下一步该怎么做**。
- 能降级就降级：`.doc` 没有 LibreOffice 时退到 antiword，再不行才报错。
- 解析结果只返回文本，不碰数据库；耗时任务由调用方放进 CPU 进程池。
"""

from __future__ import annotations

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
    """识别编码并解码。国内小说 txt 里 GBK / GB18030 极其常见。

    顺序（踩过坑：只把前 512KB 交给 charset-normalizer，它会在《三体》这种书上
    返回 None，然后代码退回 UTF-8 把 GBK 字节硬解成乱码，正文全废）：

    1. 有 BOM 就按 BOM；
    2. **严格**试 UTF-8 —— GBK 文本几乎不可能通过 UTF-8 严格校验，这一条就能挡掉绝大多数；
    3. **严格**试 GB18030（GBK 的超集），并校验汉字比例，避免把西文文本误判；
    4. 以上都不成就交给 charset-normalizer，且喂**整份**字节而不是前 512KB；
    5. 最后兜底 UTF-8 + 替换符，保证「宁可少量乱码也不让整本书进不来」。
    """
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig", errors="replace")

    # Windows 记事本的「Unicode」= UTF-16 LE 带 BOM；「Unicode big endian」= BE 带 BOM。
    # 这两个前缀和 UTF-8 BOM 不会冲突，先认掉。
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace")

    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass

    try:
        text = raw.decode("gb18030")
    except UnicodeDecodeError:
        text = ""
    if text and _cjk_ratio(text) >= 0.15:
        return text

    guess = from_bytes(raw).best()
    encoding = guess.encoding if guess and guess.encoding else None
    if encoding:
        try:
            return raw.decode(encoding, errors="replace")
        except LookupError:
            pass
    return raw.decode("utf-8", errors="replace")


def _cjk_ratio(text: str, sample: int = 20000) -> float:
    """抽样估算汉字占比。用来判断「解出来的到底是不是中文」。"""
    head = text[:sample]
    if not head:
        return 0.0
    cjk = sum(1 for char in head if "\u4e00" <= char <= "\u9fff")
    return cjk / len(head)


def _guess_title_from_text(text: str, fallback: str) -> str:
    """从开头几行猜书名。

    第一行常常是「《三体》（实体校对版1-3全本）作者：刘慈欣」这类整行信息。
    只剥两侧的书名号是不够的：左边剥掉、右边没剥，界面套上书名号就成了
    「《三体》（…）作者：刘慈欣》」。所以优先取 `《…》` 里的正文。
    """
    for line in text.split("\n")[:5]:
        s = line.strip().lstrip("#").strip()
        marked = re.match(r"^《([^》]{1,40})》", s)
        if marked:
            return marked.group(1).strip()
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


def parse_doc(path: Path, fallback_title: str) -> ParsedDocument:
    """.doc（Word 97-2003 二进制）不在承诺支持范围内，只做尽力而为。

    Python 生态没有可靠的纯 Python 解析器，只能借外部工具，且都必须是**子进程**：
    曾试过在进程内调 Word/WPS 的 COM 接口，功能可用但解释器退出时会崩，
    对单进程后端是致命风险，因此移除。

    顺序：LibreOffice 转 docx（保留标题层级）→ antiword（纯文本）→ 明确报错。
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
        message="不支持 .doc 老格式，请另存为 .docx 后上传",
        detail=(
            "本项目不承诺支持 .doc（Word 97-2003 二进制格式）。当前机器上没有可用的外部转换器。"
            "请用 Word / WPS 另存为 .docx 再上传；若部署在服务器上，"
            "可在镜像里安装 LibreOffice，系统会自动改走转换路径。"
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
