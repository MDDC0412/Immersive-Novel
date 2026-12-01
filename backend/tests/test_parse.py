"""解析层：五种格式 + 降级路径都必须可验证（AGENTS.md §7）。"""

from __future__ import annotations

import pytest

from app.core.errors import AppError, ErrorCode
from app.services.ingest import dispatch
from app.services.ingest.dispatch import (
    decode_bytes,
    html_to_text,
    parse_file,
)

CN_TEXT = "第一章 山雨\n\n山道走到尽头，雾就浓了。\n\n第二章 夜灯\n\n两盏灯笼浮在半空。"


def test_txt_utf8(tmp_path):
    p = tmp_path / "book.txt"
    p.write_bytes(CN_TEXT.encode("utf-8"))
    doc = parse_file(p)
    assert doc.format == "txt"
    assert "雾就浓了" in doc.text
    assert doc.title == "第一章 山雨"


def test_txt_gbk_is_decoded(tmp_path):
    # 国内 txt 小说大量是 GBK 编码，解错就是满屏乱码
    p = tmp_path / "gbk.txt"
    p.write_bytes(CN_TEXT.encode("gbk"))
    doc = parse_file(p)
    assert "雾就浓了" in doc.text
    assert "锟" not in doc.text


def test_large_gbk_file_is_decoded_without_detector_help():
    """大文件 GBK 必须能解对——这是《三体》实测踩到的坑。

    当时只把前 512KB 交给 charset-normalizer，它返回 None，代码退回 UTF-8
    把 GBK 字节硬解成乱码，整本书（92 万字）作废。所以现在不依赖探测库也能走通：
    严格 UTF-8 失败 → 严格 GB18030 + 汉字比例校验。
    """
    padding = "　　这一段用来把文件撑大，模拟真实小说的体量。\n" * 20000
    raw = (CN_TEXT + "\n" + padding).encode("gbk")
    assert len(raw) > 512 * 1024, "样本要超过旧代码的 512KB 探测窗口才有意义"

    text = decode_bytes(raw)
    assert "雾就浓了" in text
    assert text.count("\ufffd") == 0, "出现了替换符，说明解码错了"
    assert "这一段用来把文件撑大" in text


def test_latin_text_is_not_forced_into_gb18030():
    """西文不能被 GB18030 硬套成乱码（汉字比例校验就是防这个）。"""
    raw = ("Le Petit Prince. " * 50).encode("cp1252")
    text = decode_bytes(raw)
    assert "Le Petit Prince" in text


def test_title_strips_book_marks():
    """首行自带书名号时不能再套一层，也不该留下半个书名号。"""
    from app.services.ingest.dispatch import _guess_title_from_text

    text = "《三体》（实体校对版1-3全本）作者：刘慈欣\n\n正文开始。"
    title = _guess_title_from_text(text, "兜底书名")
    assert title == "三体", f"书名提取不对：{title!r}"


def test_txt_utf8_bom(tmp_path):
    p = tmp_path / "bom.txt"
    p.write_bytes(b"\xef\xbb\xbf" + CN_TEXT.encode("utf-8"))
    doc = parse_file(p)
    assert doc.text.startswith("第一章")
    assert "\ufeff" not in doc.text


def test_txt_utf16_bom(tmp_path):
    """Windows 记事本另存的「Unicode」是 UTF-16 LE 带 BOM，必须认得。"""
    for name, encoding in (("le.txt", "utf-16"), ("be.txt", "utf-16")):
        path = tmp_path / name
        path.write_bytes(CN_TEXT.encode(encoding))
        doc = parse_file(path)
        assert "雾就浓了" in doc.text, f"{name} 解码失败"
        assert "\x00" not in doc.text


def test_md_keeps_structure(tmp_path):
    p = tmp_path / "book.md"
    p.write_text("# 第一章 山雨\n\n正文一。\n\n## 小节\n\n正文二。\n", encoding="utf-8")
    doc = parse_file(p)
    assert doc.format == "md"
    assert "## 小节" in doc.text


def test_docx_headings_turn_into_markdown(tmp_path):
    import docx

    p = tmp_path / "book.docx"
    d = docx.Document()
    d.add_heading("第一章 山雨", level=1)
    d.add_paragraph("山道走到尽头，雾就浓了。")
    d.add_heading("第二章 夜灯", level=1)
    d.add_paragraph("两盏灯笼浮在半空。")
    d.core_properties.title = "测试之书"
    d.save(str(p))

    doc = parse_file(p)
    assert doc.format == "docx"
    assert doc.title == "测试之书"
    # 标题被转成 Markdown，交给切章的结构信号层
    assert "# 第一章 山雨" in doc.text
    assert "雾就浓了" in doc.text


def test_docx_without_title_falls_back_to_filename(tmp_path):
    import docx

    p = tmp_path / "我的小说.docx"
    d = docx.Document()
    d.add_paragraph("正文。")
    d.save(str(p))

    doc = parse_file(p)
    assert doc.title == "我的小说"


def test_epub_is_parsed(tmp_path):
    from ebooklib import epub

    p = tmp_path / "book.epub"
    book = epub.EpubBook()
    book.set_identifier("test-id")
    book.set_title("测试之书")
    book.set_language("zh")
    chapter = epub.EpubHtml(title="第一章", file_name="c1.xhtml", lang="zh")
    chapter.content = "<h1>第一章 山雨</h1><p>山道走到尽头，雾就浓了。</p>"
    book.add_item(chapter)
    book.toc = (chapter,)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", chapter]
    epub.write_epub(str(p), book)

    doc = parse_file(p)
    assert doc.format == "epub"
    assert "雾就浓了" in doc.text


def test_doc_without_any_converter_raises_actionable_error(tmp_path, monkeypatch):
    p = tmp_path / "old.doc"
    p.write_bytes(b"\xd0\xcf\x11\xe0dummy")
    monkeypatch.setattr(dispatch, "find_soffice", lambda: None)
    monkeypatch.setattr(dispatch, "find_antiword", lambda: None)

    with pytest.raises(AppError) as exc:
        parse_file(p)
    assert exc.value.code == ErrorCode.UNSUPPORTED_FORMAT
    # 报错必须告诉用户下一步怎么做，而不是只说「失败」
    assert "docx" in (exc.value.detail or "")


def test_unsupported_extension(tmp_path):
    p = tmp_path / "book.pdf"
    p.write_bytes(b"%PDF-1.4")
    with pytest.raises(AppError) as exc:
        parse_file(p)
    assert exc.value.code == ErrorCode.UNSUPPORTED_FORMAT
    assert "txt" in (exc.value.detail or "")


def test_missing_file_is_not_silently_empty(tmp_path):
    with pytest.raises(OSError):
        parse_file(tmp_path / "nope.txt")


@pytest.mark.parametrize(
    ("html", "expect"),
    [
        ("<p>第一段</p><p>第二段</p>", "第一段\n\n第二段"),
        ("<style>p{color:red}</style><p>正文</p>", "正文"),
        ("<script>alert(1)</script><p>正文</p>", "正文"),
        ("<p>a<br/>b</p>", "a\n\nb"),
    ],
)
def test_html_to_text(html, expect):
    assert html_to_text(html) == expect


@pytest.mark.parametrize("raw", [b"", b"\x00\x01\x02"])
def test_decode_bytes_never_raises(raw):
    assert isinstance(decode_bytes(raw), str)
