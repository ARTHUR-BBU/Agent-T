# -*- coding: utf-8 -*-
"""文档解析资源上限回归（审计阻断项 2026-11-26 · W4）。

extract.py 现在限两类规模：「解析前可见的解压规模」（DOCX 包内条目
数、单条目/合计解压后字节——声明值先核一道，DEFLATED 条目再实测防
谎报）与「解析产出规模」（PDF 页数、最终文本字符数）。本文件逐条
锁死超限必须抛 ExtractionError 且解析器不得被调用、损坏包不误伤、
真实夹具仍正常通过。每条硬断言失败，不许 skip/xfail。
"""
from __future__ import annotations

import io
import struct
import zipfile
from pathlib import Path

import pytest

import app.services.extract as extract
from app.services.extract import ExtractionError, extract_text

_FIXTURE_PDF = (
    Path(__file__).resolve().parents[1] / "fixtures-real" / "zibo-trade-secret-compilation.pdf"
)

_CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="xml" ContentType="application/xml"/></Types>'
)


@pytest.fixture(autouse=True)
def _no_docling(monkeypatch):
    # 测试环境本就未装 docling，但显式钉死，装了的环境也走同一断言路径。
    monkeypatch.setattr(extract, "_try_docling", lambda *a, **k: None)


def _forbid_parser(monkeypatch) -> list:
    """把 docx.Document 换成「记录调用再炸」的桩——_try_python_docx 会吞掉
    RuntimeError，所以靠「调用记录为空」断言解析器没被调用。"""
    calls: list = []

    def _boom(*_args, **_kwargs):
        calls.append(_args)
        raise RuntimeError("parser must not be invoked")

    monkeypatch.setattr("docx.Document", _boom)
    return calls


def _bomb_bytes(document_body: bytes) -> bytes:
    """手工造两 entry 的 DOCX 包：[Content_Types].xml + word/document.xml。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _CONTENT_TYPES)
        zf.writestr("word/document.xml", document_body)
    return buf.getvalue()


def _oversize_document_xml() -> bytes:
    """25MB 空格的 document.xml——超过单条目 24MB 上限（声明与实测都超）。"""
    return (
        b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        + b" " * (25 * 1024 * 1024)
        + b"</w:document>"
    )


# ---------- 1. 正向 DOCX：现场生成的合法文档正常解析 ----------

def test_docx_positive_roundtrip() -> None:
    from docx import Document

    doc = Document()
    doc.add_paragraph("上限回归：甲乙双方权利义务")
    t = doc.add_table(rows=2, cols=2)
    t.cell(0, 0).text = "付款节点"
    t.cell(0, 1).text = "验收后 10 日"
    t.cell(1, 0).text = "违约责任"
    t.cell(1, 1).text = "日万分之五"
    buf = io.BytesIO()
    doc.save(buf)

    text = extract_text("x.docx", buf.getvalue())
    assert "甲乙双方权利义务" in text
    assert "付款节点" in text
    assert "违约责任" in text


# ---------- 2. 正向 PDF：仓库真实夹具（最大 PDF，637,105 字节）正常解析 ----------

def test_pdf_real_fixture_still_extracts() -> None:
    raw = _FIXTURE_PDF.read_bytes()
    assert len(raw) > 0  # 夹具必须在库（路径取自本任务书事实 4）
    text = extract_text("x.pdf", raw)
    assert isinstance(text, str)
    assert text.strip()


# ---------- 3. DOCX 解压炸弹：声明值即超限，解析器不得被调用 ----------

def test_docx_bomb_declared_size_rejected(monkeypatch) -> None:
    calls = _forbid_parser(monkeypatch)
    raw = _bomb_bytes(_oversize_document_xml())

    with pytest.raises(ExtractionError) as excinfo:
        extract_text("x.docx", raw)
    assert "超过上限" in str(excinfo.value)
    assert calls == []  # 声明值核验阶段就拒绝，python-docx 不许碰包


# ---------- 4. DOCX 谎报大小：声明值改小过检，实测解压超限拒绝 ----------

def test_docx_bomb_lying_size_rejected(monkeypatch) -> None:
    calls = _forbid_parser(monkeypatch)
    data = bytearray(_bomb_bytes(_oversize_document_xml()))

    # 把中央目录里 word/document.xml 那条记录的「未压缩大小」
    # （PK\x01\x02 头起点偏移 24，4 字节小端）改成 1000——
    # 使声明值通过、实测超限。
    patched = False
    pos = 0
    while True:
        idx = data.find(b"PK\x01\x02", pos)
        if idx == -1:
            break
        pos = idx + 1
        name_len = len(b"word/document.xml")
        if bytes(data[idx + 46 : idx + 46 + name_len]) == b"word/document.xml":
            data[idx + 24 : idx + 28] = struct.pack("<I", 1000)
            patched = True
            break
    assert patched, "没找到 word/document.xml 的中央目录记录，改写落空"

    with pytest.raises(ExtractionError) as excinfo:
        extract_text("x.docx", bytes(data))
    assert "超过上限" in str(excinfo.value)
    assert calls == []  # 实测封顶解压阶段拒绝，同样不许进 python-docx


# ---------- 5. DOCX 条目数超限 ----------

def test_docx_entry_count_rejected(monkeypatch) -> None:
    calls = _forbid_parser(monkeypatch)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
        for i in range(extract._DOCX_MAX_ENTRIES + 1):
            zf.writestr(f"part{i}.bin", b"x")
    raw = buf.getvalue()

    with pytest.raises(ExtractionError) as excinfo:
        extract_text("x.docx", raw)
    assert "文件数" in str(excinfo.value)
    assert calls == []


# ---------- 6. PDF 页数超限 ----------

def test_pdf_page_limit_rejected() -> None:
    from pypdf import PdfWriter

    writer = PdfWriter()
    for _ in range(extract._PDF_MAX_PAGES + 1):
        writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)

    with pytest.raises(ExtractionError) as excinfo:
        extract_text("x.pdf", buf.getvalue())
    assert "页数" in str(excinfo.value)


# ---------- 7. 文本量超限 + 边界（恰好在上限上=放行） ----------

def test_text_char_limit_rejected_and_boundary_passes() -> None:
    with pytest.raises(ExtractionError) as excinfo:
        extract_text("x.txt", ("合" * (extract._MAX_TEXT_CHARS + 1)).encode("utf-8"))
    assert "字符" in str(excinfo.value)

    text = extract_text("x.txt", ("合" * extract._MAX_TEXT_CHARS).encode("utf-8"))
    assert len(text) == extract._MAX_TEXT_CHARS


# ---------- 8. 损坏包不误伤：仍走既有通用文案，不是别的异常 ----------

def test_corrupt_docx_keeps_existing_message() -> None:
    raw = b"PK\x03\x04" + b"garbage"
    with pytest.raises(ExtractionError) as excinfo:
        extract_text("x.docx", raw)
    assert "无法从 .docx 文件中提取文本" in str(excinfo.value)


# ---------- 9. 实测必须量得准：高压缩比条目的实测值 = 声明值 ----------
# 回归守护：初版实测循环把「回炉重喂」的旧数据重复计入已读字节数，25MB 的
# 空格只量出 10.5MB——量少了就会放水。上限以下的高压缩比条目必须量得分毫不差。

def test_measured_inflate_is_accurate_for_compressible_entry() -> None:
    payload = b" " * (5 * 1024 * 1024)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", payload)
    data = buf.getvalue()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        info = zf.getinfo("word/document.xml")
        assert extract._measured_inflate(io.BytesIO(data), info) == len(payload)
