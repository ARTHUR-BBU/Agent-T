"""Document text extraction.

Prefer Docling for PDF/Word when installed; always support plain text / .txt
so the demo works without heavy deps.

Fail-closed 原则（2026-09-07 外部审计 P0）：解析不出可用文本时**报错**，
绝不把二进制乱码当文本送去审查——假成功会产出「看似正式、实际全错」的
审查结果，比直接失败危害大得多。
"""
from __future__ import annotations

import io
import logging
import struct
import zipfile
import zlib
from pathlib import Path

logger = logging.getLogger(__name__)

TEXT_SUFFIXES = {".txt", ".md", ".text"}
DOC_SUFFIXES = {".pdf", ".docx", ".doc"}

# ── 解析资源上限（审计阻断项 2026-11-26）────────────────────────
# 上传入口只限「压缩前」字节（10MB）与粘贴字符数，小体积高压缩比的
# DOCX/PDF 仍可能在解析阶段耗尽小内存服务器。这里限两类规模：
# 「解析前可见的解压规模」（DOCX 包内条目数、单条目/合计解压后字节）
# 与「解析产出规模」（PDF 页数、最终文本字符数）。数值依据 = 仓库
# 真实夹具最大规模（最大 PDF 637,105 字节、最大 DOCX 349,961 字节、
# 最大文本 52,267 字符），均留 1–2 个数量级余量。
_DOCX_MAX_ENTRIES = 2000
_DOCX_MAX_ENTRY_BYTES = 24 * 1024 * 1024
_DOCX_MAX_TOTAL_BYTES = 32 * 1024 * 1024
_PDF_MAX_PAGES = 600
_MAX_TEXT_CHARS = 400_000

_DOCX_TOO_LARGE_MESSAGE = (
    f"文档解压后超过上限（单个部件 {_DOCX_MAX_ENTRY_BYTES // (1024 * 1024)}MB、"
    f"合计 {_DOCX_MAX_TOTAL_BYTES // (1024 * 1024)}MB）。请精简图片或拆分文档后重新上传。"
)
_TEXT_TOO_LARGE_MESSAGE = f"文档文本量超过 {_MAX_TEXT_CHARS:,} 字符上限，请拆分后重新上传。"

# OLE2 复合文档魔数（旧版 .doc / xls / ppt 等）
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

# 乱码判定阈值：控制字符（除 \t\n\r）+ NUL 占比超过 3% 即视为二进制/损坏。
# 正常中英文合同控制字符占比≈0；ZIP/PDF 二进制通常 >10%
_GARBAGE_RATIO = 0.03


class ExtractionError(ValueError):
    """解析失败（用户可见的错误消息）。"""


def extract_text(filename: str, raw: bytes) -> str:
    """Extract plain text from uploaded bytes. Raises ExtractionError on failure."""
    suffix = Path(filename).suffix.lower()

    if suffix in DOC_SUFFIXES:
        # DOCX 包规模核验必须在 docling 之前——docling 装了的环境也要受保护。
        if suffix == ".docx":
            _check_docx_package(raw)

        text = _try_docling(filename, raw)
        if text is not None and not _looks_like_garbage(text):
            return _ensure_text_limit(text)

        # 旧版 .doc：容器级二进制格式，python-docx/pypdf 都读不了。
        # 优先 catdoc（用户需求 2026-09-15：支持 .doc 结尾；服务器镜像已装，
        # 本地/CI 未装时 shutil.which 守卫快速跳过），不可用再友好指路
        if suffix == ".doc" and raw[:8] == _OLE_MAGIC:
            text = _try_catdoc(raw)
            if text is not None and not _looks_like_garbage(text):
                return _ensure_text_limit(text)
            raise ExtractionError(
                "检测到旧版 .doc 格式，当前环境无法解析。请将文件另存为 .docx 或 "
                ".txt 后重新上传。"
            )

        # Fallbacks
        if suffix == ".docx":
            text = _try_python_docx(raw)
            if text is not None and not _looks_like_garbage(text):
                return _ensure_text_limit(text)
        if suffix == ".pdf":
            text = _try_pypdf(raw)
            if text is not None and not _looks_like_garbage(text):
                return _ensure_text_limit(text)

        raise ExtractionError(
            f"无法从 {suffix} 文件中提取文本：文件可能已损坏、为扫描件（无文字层）"
            "或为加密文件。请确认文件可正常打开后重新上传，或改传 .txt 文本。"
        )

    text = _decode_bytes(raw)
    if _looks_like_garbage(text):
        raise ExtractionError(
            "文件内容不是可读文本（疑似二进制或损坏文件），已停止审查。"
            "请上传文本版合同（.txt / .md / .docx / .pdf）。"
        )
    return _ensure_text_limit(text)


def _looks_like_garbage(text: str) -> bool:
    """控制字符/NUL 占比超阈值 → 二进制或损坏文件的解码产物。"""
    if not text or not text.strip():
        return True
    bad = sum(
        1 for ch in text if (ord(ch) < 32 and ch not in "\t\n\r") or ord(ch) == 0x7F
    )
    return bad / len(text) > _GARBAGE_RATIO


def _decode_bytes(raw: bytes) -> str:
    for enc in ("utf-8", "utf-8-sig", "gb18030", "gbk", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _try_docling(filename: str, raw: bytes) -> str | None:
    try:
        from docling.document_converter import DocumentConverter  # type: ignore
        import tempfile
        import os

        suffix = Path(filename).suffix or ".bin"
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
            tmp.write(raw)
            tmp_path = tmp.name
        try:
            converter = DocumentConverter()
            result = converter.convert(tmp_path)
            text = result.document.export_to_markdown()
            return text or None
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    except Exception as exc:  # noqa: BLE001
        logger.info("Docling unavailable or failed: %s", exc)
        return None


def _iter_docx_blocks(doc):
    """按 document body 文档顺序产出段落与表格（交错），避免「先全部段落再全部表格」。"""
    from docx.oxml.ns import qn  # type: ignore
    from docx.table import Table  # type: ignore
    from docx.text.paragraph import Paragraph  # type: ignore

    body = doc.element.body
    for child in body.iterchildren():
        if child.tag == qn("w:p"):
            yield Paragraph(child, doc)
        elif child.tag == qn("w:tbl"):
            yield Table(child, doc)


def _table_text_parts(table) -> list[str]:
    parts: list[str] = []
    for row in table.rows:
        cells = [c.text.strip() for c in row.cells]
        if any(cells):
            # 同行单元格用制表符连接，保留表内列关系；空白格保留空占位
            # （A2 外审 P1-2：丢弃空白格会把「保密要求｜空白｜验收标准」
            #  连成「保密要求\t验收标准」，跨列内容被误当作紧邻格内容）
            parts.append("\t".join(cells))
    return parts


def _ensure_text_limit(text: str) -> str:
    """解析产出规模兜底：所有成功返回路径都必须经过这一道。"""
    if len(text) > _MAX_TEXT_CHARS:
        raise ExtractionError(_TEXT_TOO_LARGE_MESSAGE)
    return text


def _measured_inflate(buf: io.BytesIO, info: zipfile.ZipInfo) -> int:
    """实测单个 DEFLATED 条目的解压输出字节数（防谎报，封顶读取）。

    不能用 zf.open(info) 实测：声明值造假时其单次解压输出可大到约
    1GB（流结束 flush 不封顶）。必须自己用 zlib.decompressobj(-15)
    分块喂（每块 ≤4096 字节压缩数据）、每次 decompress 封顶输出
    （1MB）、全程不调用 flush()。corrupt 流抛 zlib.error 由调用方处理。
    """
    buf.seek(info.header_offset)
    header = buf.read(30)
    if len(header) < 30:
        raise zipfile.BadZipFile("truncated local header")
    fields = struct.unpack_from("<4s5H3I2H", header, 0)
    name_len, extra_len = fields[9], fields[10]
    buf.seek(info.header_offset + 30 + name_len + extra_len)

    d = zlib.decompressobj(-15)
    out = 0
    # remaining = 尚未从文件新读入的压缩字节数。unconsumed_tail 是上一次因
    # 输出封顶而没喂完的旧数据，回炉时不能再计入（否则高压缩比数据会
    # 「以为喂完了」提前收工、量少几倍——2026-11-26 复核时被测试抓到）。
    remaining = info.compress_size
    while not d.eof and (d.unconsumed_tail or remaining > 0):
        if d.unconsumed_tail:
            data = d.unconsumed_tail
        else:
            data = buf.read(min(4096, remaining))
            if not data:
                break
            remaining -= len(data)
        out += len(d.decompress(data, 1 << 20))
        if out > _DOCX_MAX_ENTRY_BYTES:
            break
    return out


def _check_docx_package(raw: bytes) -> None:
    """解析前核验 DOCX 包规模（超限抛 ExtractionError，fail-closed）。

    先核声明值（中央目录 file_size），再对 DEFLATED 条目实测解压输出
    防谎报。包打不开/结构读不懂时静默返回——下游 python-docx 按既有
    路径给出既有错误，不改既有行为。
    """
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except (zipfile.BadZipFile, OSError, ValueError):
        return
    try:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if len(infos) > _DOCX_MAX_ENTRIES:
            raise ExtractionError(
                f"文档内部文件数超过上限（{_DOCX_MAX_ENTRIES} 个）。请用 Word 重新另存后上传。"
            )
        declared_total = sum(i.file_size for i in infos)
        if any(i.file_size > _DOCX_MAX_ENTRY_BYTES for i in infos) or declared_total > _DOCX_MAX_TOTAL_BYTES:
            raise ExtractionError(_DOCX_TOO_LARGE_MESSAGE)

        # 实测（防谎报）：ZIP_STORED 按声明值计入合计；DEFLATED 逐条实测；
        # 其他压缩方式（bzip2/lzma 等）跳过不核。
        buf = io.BytesIO(raw)
        total = sum(i.file_size for i in infos if i.compress_type != zipfile.ZIP_DEFLATED)
        for info in infos:
            if info.compress_type != zipfile.ZIP_DEFLATED:
                continue
            measured = _measured_inflate(buf, info)
            # 实测单条目超限同样拒绝——声明值造假时上面的声明值核验拦不住它。
            if measured > _DOCX_MAX_ENTRY_BYTES:
                raise ExtractionError(_DOCX_TOO_LARGE_MESSAGE)
            total += measured
            if total > _DOCX_MAX_TOTAL_BYTES:
                raise ExtractionError(_DOCX_TOO_LARGE_MESSAGE)
    except ExtractionError:
        raise
    except (zipfile.BadZipFile, struct.error, zlib.error, OSError, ValueError):
        # 同「打不开直接 return」的理由：包结构异常交给下游既有错误路径。
        return
    finally:
        zf.close()


def _try_python_docx(raw: bytes) -> str | None:
    """docx 文本提取：按文档顺序交错段落与表格（可信度 P1 F05）。

    旧实现先扫完全部段落再扫全部表格，会把夹在条款中间的付款表甩到文末，
    导致条款归属错位。
    """
    try:
        import io
        from docx import Document  # type: ignore
        from docx.table import Table  # type: ignore
        from docx.text.paragraph import Paragraph  # type: ignore

        doc = Document(io.BytesIO(raw))
        parts: list[str] = []
        for block in _iter_docx_blocks(doc):
            if isinstance(block, Paragraph):
                t = block.text.strip()
                if t:
                    parts.append(t)
            elif isinstance(block, Table):
                parts.extend(_table_text_parts(block))
        return "\n".join(parts) if parts else None
    except Exception as exc:  # noqa: BLE001
        logger.info("python-docx unavailable or failed: %s", exc)
        return None


def _try_catdoc(raw: bytes) -> str | None:
    """旧版 .doc（OLE2）文本提取：catdoc -d utf-8（外部命令，服务器镜像安装）。

    catdoc 对中文 .doc 的支持优于 antiword；不可用（未安装/解析失败/超时）
    返回 None，调用方回退友好指路。fail-closed：任何异常都不产出半吊子文本。
    """
    import shutil
    import subprocess
    import tempfile
    import os

    if shutil.which("catdoc") is None:
        logger.info("catdoc not installed; .doc fallback unavailable")
        return None
    try:
        with tempfile.NamedTemporaryFile(suffix=".doc", delete=False) as tmp:
            tmp.write(raw)
            tmp_path = tmp.name
        try:
            proc = subprocess.run(
                ["catdoc", "-d", "utf-8", tmp_path],
                capture_output=True,
                timeout=30,
            )
            if proc.returncode != 0:
                logger.info("catdoc failed (rc=%s): %s", proc.returncode, proc.stderr[:200])
                return None
            return proc.stdout.decode("utf-8", errors="replace") or None
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    except Exception as exc:  # noqa: BLE001
        logger.info("catdoc unavailable or failed: %s", exc)
        return None


def _try_pypdf(raw: bytes) -> str | None:
    try:
        import io
        from pypdf import PdfReader  # type: ignore

        reader = PdfReader(io.BytesIO(raw))
        # 页数核在提取任何文字之前：超限直接拒绝，不先烧资源。
        if len(reader.pages) > _PDF_MAX_PAGES:
            raise ExtractionError(
                f"PDF 页数超过 {_PDF_MAX_PAGES} 页上限，请拆分后重新上传。"
            )
        parts = []
        total_chars = 0
        for page in reader.pages:
            t = page.extract_text() or ""
            total_chars += len(t)
            if total_chars > _MAX_TEXT_CHARS:
                raise ExtractionError(_TEXT_TOO_LARGE_MESSAGE)
            if t.strip():
                parts.append(t)
        return "\n".join(parts) if parts else None
    except ExtractionError:
        # 「超限」必须抛给用户；其余异常仍吞成 None（既有语义不变）。
        raise
    except Exception as exc:  # noqa: BLE001
        logger.info("pypdf unavailable or failed: %s", exc)
        return None
