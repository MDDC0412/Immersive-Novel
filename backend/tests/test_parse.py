"""解析层：五种格式 + 降级路径都必须可验证（AGENTS.md §7）。"""

from __future__ import annotations

import contextlib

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


def test_txt_utf8_bom(tmp_path):
    p = tmp_path / "bom.txt"
    p.write_bytes(b"\xef\xbb\xbf" + CN_TEXT.encode("utf-8"))
    doc = parse_file(p)
    assert doc.text.startswith("第一章")
    assert "\ufeff" not in doc.text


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


def _make_doc_via_word(src_docx, dst_doc) -> bool:
    """用 Word COM 把 docx 另存成真正的 .doc，供降级链测试使用。"""
    try:
        import pythoncom
        import win32com.client
    except ImportError:
        return False

    pythoncom.CoInitialize()
    word = None
    try:
        word = win32com.client.DispatchEx("Word.Application")
        word.Visible = False
        word.DisplayAlerts = 0
        doc = word.Documents.Open(str(src_docx), ReadOnly=False, Visible=False)
        try:
            doc.SaveAs2(str(dst_doc), FileFormat=0)  # wdFormatDocument97
        finally:
            doc.Close(SaveChanges=0)
        return dst_doc.exists()
    except Exception:
        return False
    finally:
        if word is not None:
            with contextlib.suppress(Exception):
                word.Quit()
        pythoncom.CoUninitialize()


@pytest.mark.skipif(
    not dispatch.word_com_available(), reason="需要 Windows + Microsoft Office（Word COM）"
)
def test_doc_is_converted_by_word(tmp_path):
    import docx

    src = tmp_path / "src.docx"
    d = docx.Document()
    d.add_heading("第一章 山雨", level=1)
    d.add_paragraph("山道走到尽头，雾就浓了。")
    d.save(str(src))

    doc_path = tmp_path / "老格式.doc"
    assert _make_doc_via_word(src, doc_path), "Word 没能生成测试用 .doc"

    parsed = parse_file(doc_path)
    assert parsed.format == "doc"
    assert "雾就浓了" in parsed.text
    # 标题层级必须保住，否则切章会退化
    assert "# 第一章 山雨" in parsed.text


def test_doc_without_any_converter_raises_actionable_error(tmp_path, monkeypatch):
    p = tmp_path / "old.doc"
    p.write_bytes(b"\xd0\xcf\x11\xe0dummy")
    monkeypatch.setattr(dispatch, "find_soffice", lambda: None)
    monkeypatch.setattr(dispatch, "find_antiword", lambda: None)
    monkeypatch.setattr(dispatch, "word_com_available", lambda: False)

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
